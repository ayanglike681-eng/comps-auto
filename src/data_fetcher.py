"""
Phase 1：数据抓取模块
================================================
职责：
    1. 按申万行业代码抓取成分股（companies）
    2. 抓取成分股的 financial_abstract（80 指标 × 多报告期）入 financials
    3. 抓取全 A 最新行情（sina 源）入 market_data
    4. 增量更新：financials 表按 code 判断是否当日已抓
    5. 错误隔离：单股失败不中断流程，记录到失败日志

数据源（akshare）
----------------
    - index_component_sw        申万行业成分股
    - stock_financial_abstract  80 指标 × 105 报告期，一次拿全
    - stock_zh_a_spot           sina 源全 A 最新价（无东财代理问题）
    - sw_index_second_info      行业层面 PE/PB 中位数（行业基准）

注：东财系 push2.eastmoney.com 接口在本机被代理挡死，
    全部走 sina / 同花顺 / 申万 源绕开。
"""
from __future__ import annotations

import logging
import sqlite3
import time
from datetime import datetime, date
from pathlib import Path
from typing import Optional

import akshare as ak
import pandas as pd

logger = logging.getLogger(__name__)

# 申万一级行业代码（部分常用）+ 常用二级行业
SW_INDUSTRY_CODES = {
    "医药生物": "801150",
    "银行":     "801780",
    "电力设备": "801730",   # 新能源相关
    "食品饮料": "801120",
    "电子":     "801080",
    # —— 二级行业（申万二级，更聚焦） ——
    "化学制药": "801151",   # 医药生物 下属二级（150 只样本）
    "生物制品": "801152",   # 医药生物 下属二级
    "医药商业": "801154",   # 医药生物 下属二级
    "化学原料": "801033",   # 基础化工 下属二级
    "化学制品": "801034",   # 基础化工 下属二级
}

# financial_abstract 指标 -> DB 列名
FINANCIAL_FIELD_MAP = {
    "营业总收入":               "revenue",
    "营业成本":                 "operating_cost",
    "归母净利润":               "net_profit",
    "扣非净利润":               "net_profit_deducted",
    "净利润":                   "net_profit_total",
    "股东权益合计(净资产)":     "total_equity",
    "商誉":                     "goodwill",
    "经营现金流量净额":         "operating_cash_flow",
    "总资产":                   "total_assets",          # 由 1-资产负债率 反算缺失则置 None
    # 每股指标直接存入 financials 备用
    "基本每股收益":             "eps",
    "每股净资产":               "bvps",
}
# 由指标反算得到的字段（不在 abstract 直出，但 audit/metrics 需要）
DERIVED_FIELDS = ["revenue_yoy", "net_profit_yoy"]   # abstract 已给增长率，直接映射
ABSTRACT_GROWTH_MAP = {
    "营业总收入增长率":         "revenue_yoy",
    "归属母公司净利润增长率":   "net_profit_yoy",
}
# 直接输出给 metrics_engine 的指标（不入 financials，但需要时可缓存）
ABSTRACT_RATIO_MAP = {
    "净资产收益率(ROE)":       "roe",
    "总资产报酬率(ROA)":      "roa",
    "毛利率":                 "gross_margin",
    "销售净利率":             "net_margin",
}


class DataFetcher:
    """数据抓取与增量更新管道。"""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        ds = cfg.get("data_source", {})
        self.cache_dir = Path(ds.get("cache_dir", "./cache"))
        self.interval = float(ds.get("request_interval", 0.3))
        self.retry = int(ds.get("retry", 3))
        self.timeout = int(ds.get("timeout", 15))
        self.cache_dir.mkdir(parents=True, exist_ok=True)

        self.fail_log = self.cache_dir / "fetch_failures.log"

        db_path = cfg.get("database", {}).get("path", "./data/comps.db")
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    # ----------------- DB -----------------
    def _init_db(self) -> None:
        """读取项目根 schema.sql 执行建表。"""
        schema_path = Path(__file__).resolve().parent.parent / "schema.sql"
        if not schema_path.exists():
            raise FileNotFoundError(f"schema.sql 不存在: {schema_path}")
        with open(schema_path, "r", encoding="utf-8") as f:
            sql = f.read()
        with self._connect() as conn:
            conn.executescript(sql)
        logger.info("数据库初始化完成 -> %s", self.db_path)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _throttle(self) -> None:
        time.sleep(self.interval)

    def _log_failure(self, code: str, stage: str, err: str) -> None:
        with open(self.fail_log, "a", encoding="utf-8") as f:
            f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S}\t{stage}\t{code}\t{err}\n")

    # ----------------- 主入口 -----------------
    def run(self, industry: Optional[str] = None,
            codes: Optional[list[str]] = None,
            limit: Optional[int] = None) -> None:
        """主入口：抓成分股 -> 财务 -> 行情。"""
        if not industry and not codes:
            raise ValueError("industry 与 codes 至少传一个")

        # 1. 股票池
        target_codes = self._resolve_target_codes(industry, codes, limit=limit)
        logger.info("目标股票 %d 只 | industry=%s", len(target_codes), industry)

        # 2. companies 表 upsert
        self._upsert_companies(target_codes, industry_name=industry)

        # 3. 财务数据（增量：跳过当日已抓的）
        self._fetch_financials(target_codes)

        # 4. 行情数据（全市场一次拉，按 code 过滤）
        self._fetch_market_data(target_codes)

    # ----------------- 股票池 -----------------
    def _resolve_target_codes(self, industry: Optional[str],
                              codes: Optional[list[str]],
                              limit: Optional[int] = None) -> list[str]:
        """行业名 -> 成分股代码，或直接使用传入 codes。"""
        if codes:
            return [c.zfill(6) for c in codes]

        sw_code = SW_INDUSTRY_CODES.get(industry or "")
        if not sw_code:
            # 直接当作申万代码传入
            sw_code = industry
        df = ak.index_component_sw(symbol=sw_code)
        if limit:
            df = df.head(limit).copy()
        codes_out = df["证券代码"].astype(str).str.zfill(6).tolist()
        # 缓存成分股清单，供 upsert_companies 使用
        self._last_components = df
        return codes_out

    # ----------------- companies -----------------
    def _upsert_companies(self, codes: list[str], industry_name: Optional[str]) -> None:
        rows = []
        components = getattr(self, "_last_components", None)
        if components is not None:
            # 来自申万成分股接口：含证券代码/证券名称
            for _, r in components.iterrows():
                rows.append({
                    "code": str(r["证券代码"]).zfill(6),
                    "name": r["证券名称"],
                    "industry_name": industry_name,
                })
        else:
            # codes 直传，名称留空
            for c in codes:
                rows.append({"code": c, "name": None, "industry_name": None})

        sql = """
        INSERT INTO companies (code, name, industry_name, source, updated_at)
        VALUES (:code, :name, :industry_name, 'akshare', datetime('now','localtime'))
        ON CONFLICT(code) DO UPDATE SET
            name=excluded.name, industry_name=excluded.industry_name,
            updated_at=datetime('now','localtime')
        """
        with self._connect() as conn:
            conn.executemany(sql, rows)
        logger.info("companies upsert %d 行", len(rows))

    # ----------------- financials -----------------
    def _fetch_financials(self, codes: list[str]) -> None:
        """抓 financial_abstract 并入 financials 表（增量）。"""
        # 增量判定：当日已抓的代码跳过
        with self._connect() as conn:
            cur = conn.execute(
                "SELECT DISTINCT code FROM financials "
                "WHERE date(fetched_at) = date('now','localtime')"
            )
            done_today = {row["code"] for row in cur.fetchall()}
        logger.info("今日已抓财务代码 %d 个，将跳过", len(done_today))

        success, failed = 0, 0
        for i, code in enumerate(codes, 1):
            if code in done_today:
                continue
            try:
                rows = self._fetch_one_financial(code)
                if rows:
                    self._upsert_financials(rows)
                    success += 1
                else:
                    failed += 1
                    self._log_failure(code, "financials_empty", "abstract 返回空")
            except Exception as e:  # noqa: BLE001
                failed += 1
                self._log_failure(code, "financials", f"{type(e).__name__}: {e}"[:200])
                logger.warning("[%d/%d] %s 抓取失败：%s", i, len(codes), code, e)
            self._throttle()
            if i % 20 == 0:
                logger.info("[%d/%d] 累计 success=%d failed=%d", i, len(codes), success, failed)
        logger.info("financials 抓取完成 success=%d failed=%d", success, failed)

    def _fetch_one_financial(self, code: str) -> list[dict]:
        """抓单股 financial_abstract，pivot 为宽表，返回 financials 行列表。

        数据源策略：
        1. 优先 ak.stock_financial_abstract（sina，字段最全 105 期）
        2. sina 失败（科创板/创业板新股 sina 不返回）则降级到
           ak.stock_financial_abstract_ths（同花顺，33 期，单位是中文）

        abstract 同一指标名可能跨"选项"分类重复出现（如"总资产报酬率"
        在盈利能力 + 营运能力下都有），melt+pivot 会触发
        "Index contains duplicate entries" —— 这里去重取首行。
        """
        # 尝试 1: sina
        try:
            df = ak.stock_financial_abstract(symbol=code)
            if df is not None and not df.empty:
                return self._parse_sina_abstract(df, code)
        except Exception as e:  # noqa: BLE001
            logger.debug("sina abstract 失败 code=%s: %s", code, type(e).__name__)

        # 尝试 2: 同花顺
        try:
            df_ths = ak.stock_financial_abstract_ths(symbol=code)
            if df_ths is not None and not df_ths.empty:
                return self._parse_ths_abstract(df_ths, code)
        except Exception as e:  # noqa: BLE001
            logger.debug("ths abstract 失败 code=%s: %s", code, type(e).__name__)
            return []
        return []

    def _parse_sina_abstract(self, df, code: str) -> list[dict]:
        """sina 源：行=指标、列=报告期 YYYYMMDD，需要 melt+pivot。"""
        # 去重：同一指标名只保留第一行（含完整报告期）
        df = df.drop_duplicates(subset=["指标"], keep="first")
        # pivot: index=报告期, columns=指标
        periods = [c for c in df.columns if c not in ("选项", "指标")]
        long_df = df.melt(id_vars=["指标"], value_vars=periods,
                          var_name="report_date", value_name="value")
        wide = long_df.pivot(index="report_date", columns="指标", values="value")

        # 重命名 + 选字段
        rename_map = {**FINANCIAL_FIELD_MAP, **ABSTRACT_GROWTH_MAP, **ABSTRACT_RATIO_MAP}
        wide = wide.rename(columns={k: v for k, v in rename_map.items() if k in wide.columns})

        rows = []
        for report_period, row in wide.iterrows():
            # report_period = 'YYYYMMDD' -> 'YYYY-MM-DD'
            rp = str(report_period)
            rd = f"{rp[:4]}-{rp[4:6]}-{rp[6:8]}" if len(rp) == 8 else rp
            report_type = self._report_type(rd)
            try:
                rows.append(self._build_financial_row(
                    code, rd, report_type, row, value_parser="raw"
                ))
            except Exception:  # noqa: BLE001
                continue
        return rows

    def _parse_ths_abstract(self, df, code: str) -> list[dict]:
        """同花顺源：行=报告期，列=指标，单位是中文（"1.39亿"/"17.30%"）。

        字段映射到统一 schema。ths 不返回 total_equity/total_assets/roa，
        这些在 metrics_engine 里通过 bvps 反算兜底。
        """
        ths_field_map = {
            "报告期":              "report_date",
            "净利润":              "net_profit",
            "净利润同比增长率":     "net_profit_yoy",
            "扣非净利润":          "net_profit_deducted",
            "扣非净利润同比增长率": "net_profit_deducted_yoy",
            "营业总收入":          "revenue",
            "营业总收入同比增长率": "revenue_yoy",
            "基本每股收益":        "eps",
            "每股净资产":          "bvps",
            "净资产收益率":        "roe",
            "销售毛利率":          "gross_margin",
            "销售净利率":          "net_margin",
        }
        df = df.rename(columns=ths_field_map)
        rows = []
        for _, row in df.iterrows():
            rd = str(row.get("report_date", ""))
            if not rd:
                continue
            report_type = self._report_type(rd)
            try:
                rows.append(self._build_financial_row(
                    code, rd, report_type, row, value_parser="cn_unit"
                ))
            except Exception:  # noqa: BLE001
                continue
        return rows

    def _build_financial_row(self, code: str, rd: str,
                             report_type: str, row,
                             value_parser: str = "raw") -> dict:
        """根据 value_parser 选择数值解析方式。"""
        parse = self._parse_cn_value if value_parser == "cn_unit" else self._to_float
        return {
            "code": code,
            "report_date": rd,
            "report_type": report_type,
            "revenue":             parse(row.get("revenue")),
            "revenue_yoy":         parse(row.get("revenue_yoy")),
            "net_profit":          parse(row.get("net_profit")),
            "net_profit_deducted": parse(row.get("net_profit_deducted")),
            "net_profit_yoy":      parse(row.get("net_profit_yoy")),
            "gross_profit":        None,  # 由后续公式反算
            "total_equity":        parse(row.get("total_equity")),
            "total_assets":        parse(row.get("total_assets")),
            "operating_cash_flow": parse(row.get("operating_cash_flow")),
            "eps":                 parse(row.get("eps")),
            "bvps":                parse(row.get("bvps")),
            "roe":                 parse(row.get("roe")),
            "roa":                 parse(row.get("roa")),
            "gross_margin":        parse(row.get("gross_margin")),
            "net_margin":          parse(row.get("net_margin")),
        }

    @staticmethod
    def _to_float(v) -> Optional[float]:
        if v is None or v == "" or (isinstance(v, float) and pd.isna(v)):
            return None
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _parse_cn_value(v) -> Optional[float]:
        """解析同花顺中文数值：'1.39亿' -> 1.39e8, '17.30%' -> 17.30,
        'False'/'--' -> None, '7528.65万' -> 75286500

        注意：百分比值保留数值（如 17.30），单位仍是 %，与 config.yaml 的量纲一致。
        """
        if v is None or v == "" or (isinstance(v, float) and pd.isna(v)):
            return None
        if isinstance(v, (int, float)):
            return float(v)
        s = str(v).strip()
        if not s or s in ("False", "--", "nan", "None", "null"):
            return None
        # 去百分号（量纲仍为 %）
        if s.endswith("%"):
            s = s[:-1]
        # 中文单位映射
        cn_unit_map = {"亿": 1e8, "万": 1e4, "千": 1e3, "百": 1e2}
        multiplier = 1.0
        for unit in ("亿", "万", "千", "百"):
            if s.endswith(unit):
                multiplier = cn_unit_map[unit]
                s = s[:-len(unit)]
                break
        try:
            val = float(s) * multiplier
            return round(val, 4)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _gross_profit(row) -> Optional[float]:
        rev = DataFetcher._to_float(row.get("revenue"))
        cost = DataFetcher._to_float(row.get("operating_cost"))
        if rev is None or cost is None:
            return None
        return rev - cost

    @staticmethod
    def _report_type(rd: str) -> str:
        m = rd[5:7] if len(rd) >= 7 else ""
        if m == "12": return "annual"
        if m == "06": return "interim"
        return "quarter"

    def _upsert_financials(self, rows: list[dict]) -> None:
        cols = list(rows[0].keys())
        placeholders = ",".join(f":{c}" for c in cols)
        col_list = ",".join(cols)
        update_cols = [c for c in cols if c not in ("code", "report_date", "report_type")]
        update_clause = ",".join(f"{c}=excluded.{c}" for c in update_cols)
        sql = f"""
        INSERT INTO financials ({col_list})
        VALUES ({placeholders})
        ON CONFLICT(code, report_date, report_type) DO UPDATE SET {update_clause}
        """
        with self._connect() as conn:
            conn.executemany(sql, rows)

    # ----------------- market_data -----------------
    def _fetch_market_data(self, codes: list[str]) -> None:
        """抓全 A sina spot，按 code 过滤入库。

        sina spot 字段：代码(sh600519)、名称、最新价、涨跌幅...
        注意：sina 不提供 PE/PB/总市值，这些由 metrics_engine 反算
        """
        today = date.today().isoformat()
        target_set = set(codes)

        try:
            df = ak.stock_zh_a_spot()
        except Exception as e:  # noqa: BLE001
            self._log_failure("_ALL_", "market_data", str(e)[:200])
            logger.error("sina spot 抓取失败：%s", e)
            return

        # 规范代码（去 sh/sz/bj 前缀）
        df["code"] = df["代码"].astype(str).str.replace(r"^(sh|sz|bj)", "", regex=True).str.zfill(6)
        df = df[df["code"].isin(target_set)].copy()
        if df.empty:
            logger.warning("spot 过滤后为空，target_set=%d", len(target_set))
            return

        rows = []
        for _, r in df.iterrows():
            close = self._to_float(r.get("最新价"))
            if close is None or close <= 0:
                continue
            rows.append({
                "code": r["code"],
                "trade_date": today,
                "close": close,
                "source": "sina",
            })
        if not rows:
            return
        sql = """
        INSERT INTO market_data (code, trade_date, close, source, fetched_at)
        VALUES (:code, :trade_date, :close, :source, datetime('now','localtime'))
        ON CONFLICT(code, trade_date) DO UPDATE SET
            close=excluded.close, source=excluded.source,
            fetched_at=datetime('now','localtime')
        """
        with self._connect() as conn:
            conn.executemany(sql, rows)
        logger.info("market_data upsert %d 行 (target=%d)", len(rows), len(target_set))
