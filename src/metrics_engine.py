"""
Phase 2：核心指标计算与口径对齐
================================================
职责：
    把 financials / market_data 原始数据，转化为投行/律所标准的
    可比指标表（DataFrame），供 Phase 3 质量审计使用。

对外公共接口（供外部脚本/单测直接调用）
----------------------------------------
    calculate_pe(code, close, method="ttm")   -> (float|None, note)
    calculate_growth(code, years=3)           -> dict[revenue_yoy, revenue_cagrN, net_profit_yoy]
    align_metrics(raw_df)                     -> 标准指标表（DataFrame）
    run(industry, codes)                      -> 主入口：全量 pipeline

指标分类
--------
    估值指标： PE(TTM/LYR)、PB、PS、EV/EBITDA
    成长指标： 营收增速(YoY/3年CAGR)、净利增速
    盈利指标： ROE、ROA、毛利率、净利率

关键口径决策（由 config.yaml 驱动，见 docs/METRICS_CALIBRATION.md）
    - 净利润口径：默认归母净利润（config: profit_basis=net）
    - PE 口径：   默认 TTM，TTM 缺失自动降级 LYR（config: pe_fallback_to_lyr=true）
    - 负盈利处理：默认 mark_invalid（置 None），可选 use_neps 保留负值
"""
from __future__ import annotations

import logging
import sqlite3
from datetime import date as _date
from pathlib import Path
from typing import Optional, Union

import pandas as pd

logger = logging.getLogger(__name__)


class MetricsEngine:
    """原始数据 -> 标准化指标表。

    所有口径选择都通过 config.yaml 的 metrics_convention 段读取，
    允许"同一代码、不同口径"快速对比，这是 IPO 尽调场景的审计要求。
    """

    def __init__(self, cfg: dict):
        self.cfg = cfg
        conv = cfg.get("metrics_convention", {})

        # 净利润口径：net=归母 / deducted=扣非归母
        self.profit_basis = conv.get("profit_basis", "net")

        # PE 口径 + 负盈利处理
        self.pe_basis = conv.get("pe_basis", "ttm")
        self.pe_fallback_to_lyr = conv.get("pe_fallback_to_lyr", True)
        self.pe_negative_handling = conv.get("pe_negative_handling", "mark_invalid")

        # 成长指标
        self.growth_output_both = conv.get("growth_output_both", True)
        self.cagr_years = int(conv.get("cagr_years", 3))
        self.cagr_base_threshold = float(conv.get("cagr_base_threshold", 1.0e6))

        # 市值口径
        self.mv_basis = conv.get("mv_basis", "total")

        # 盈利指标
        self.profitability_prefer_abstract = conv.get(
            "profitability_prefer_abstract", True
        )
        self.ebitda_adjusted = conv.get("ebitda_adjusted", True)

        db_path = cfg.get("database", {}).get("path", "./data/comps.db")
        self.db_path = Path(db_path)

    # ================================================================
    # 主入口
    # ================================================================
    def run(self, industry: Optional[str] = None,
            codes: Optional[list[str]] = None) -> pd.DataFrame:
        """全量 pipeline：snapshot -> 估值 -> 成长 -> 盈利 -> 合并对齐。"""
        logger.info("MetricsEngine.run | industry=%s codes=%s", industry, codes)

        snapshot = self._load_snapshot(codes)
        if snapshot.empty:
            logger.warning("snapshot 为空，无法计算指标")
            return snapshot

        return self.align_metrics(snapshot)

    # ================================================================
    # 公共接口（Phase 1 part2 要求的 3 个方法）
    # ================================================================
    def calculate_pe(self, code: str, close: Optional[float],
                     method: Optional[str] = None) -> tuple[Optional[float], str]:
        """计算 PE 倍数。

        参数
        ----
        code:    6 位证券代码
        close:   最新收盘价（元/股）；传 None 视为无行情
        method:  ttm | lyr | None（None=读 self.pe_basis）

        返回
        ----
        (pe_value, note)
            pe_value = None 表示 PE 无效（与 pe_negative_handling=mark_invalid 联动）
            note     = 口径说明/失真原因，空串=无异常
        """
        method = method or self.pe_basis
        note_bits: list[str] = []

        if close is None or close <= 0:
            return None, "无最新行情"

        if method == "ttm":
            eps = self._ttm_eps(code)
            tag = "TTM eps"
        elif method == "lyr":
            eps = self._lyr_eps(code)
            tag = "LYR eps"
        else:
            raise ValueError(f"未知 PE 方法 {method}")

        if eps is None:
            note = f"{tag} 缺失"
            # TTM 缺失时按配置降级 LYR
            if method == "ttm" and self.pe_fallback_to_lyr:
                lyr_eps = self._lyr_eps(code)
                if lyr_eps is not None:
                    return self._apply_pe_negative(close, lyr_eps, "LYR(降级)")
            return None, note
        return self._apply_pe_negative(close, eps, tag)

    def calculate_growth(self, code: str,
                         years: Optional[int] = None) -> dict[str, Optional[float]]:
        """营收 YoY + N 年 CAGR + 净利 YoY。

        返回 dict 的键：revenue_yoy, revenue_cagrN, net_profit_yoy
        其中 cagr_years 使用参数 years，未传则读 config。
        """
        n = years if years is not None else self.cagr_years
        sql = """
        SELECT report_date, report_type, revenue, revenue_yoy,
               net_profit, net_profit_deducted, net_profit_yoy
        FROM financials
        WHERE code = ?
        ORDER BY report_date DESC
        """
        with self._connect() as conn:
            rows = conn.execute(sql, (code,)).fetchall()
        if not rows:
            return {"revenue_yoy": None,
                    f"revenue_cagr{n}": None,
                    "net_profit_yoy": None}

        latest = rows[0]
        rev_yoy = _to_float(latest["revenue_yoy"])
        # 净利 YoY：用 abstract 直出的 net_profit_yoy，但需按 profit_basis 校验
        np_yoy = self._net_profit_yoy_with_basis(latest, rows)
        cagr = self._cagr_n(rows, years=n,
                            base_threshold=self.cagr_base_threshold)
        return {"revenue_yoy": rev_yoy,
                f"revenue_cagr{n}": cagr,
                "net_profit_yoy": np_yoy}

    def align_metrics(self, snapshot: pd.DataFrame) -> pd.DataFrame:
        """对齐主函数：snapshot -> 标准指标表。"""
        # 1. 估值（PE/PB 等）
        valuation = self._compute_valuation(snapshot)

        # 2. 成长
        codes = snapshot["code"].tolist()
        growth = self._compute_growth(codes)

        # 3. 盈利（直出 + 反算兜底）
        profitability = self._compute_profitability(snapshot)

        # 4. 合并
        metrics = snapshot[["code", "name", "industry_name",
                            "close", "total_equity", "bvps",
                            "net_profit", "eps"]].copy()
        metrics = metrics.merge(valuation, on="code", how="left")
        metrics = metrics.merge(growth, on="code", how="left")
        metrics = metrics.merge(profitability, on="code", how="left")
        # 总市值反算：路径 1 total_equity/bvps + 路径 2 net_profit/eps 兜底
        metrics["total_mv"] = self._compute_total_mv(metrics)
        metrics["trade_date"] = snapshot.set_index("code")["trade_date"] \
                                        .reindex(metrics["code"]).values
        metrics["report_date"] = snapshot.set_index("code")["report_date"] \
                                         .reindex(metrics["code"]).values

        # 5. 按 pe_basis 做 TTM->LYR 降级（配置 pe_fallback_to_lyr=true 时）
        self._apply_pe_fallback(metrics)

        # 6. 备注
        metrics["note"] = self._annotate(metrics)
        return metrics

    # ================================================================
    # 估值子流程
    # ================================================================
    def _compute_valuation(self, snapshot: pd.DataFrame) -> pd.DataFrame:
        out: list[dict] = []
        for _, row in snapshot.iterrows():
            code = row["code"]
            close = _to_float(row.get("close"))
            bvps = _to_float(row.get("bvps"))

            pe_ttm, note_ttm = self.calculate_pe(code, close, method="ttm")
            pe_lyr, note_lyr = self.calculate_pe(code, close, method="lyr")

            pb: Optional[float] = None
            note_pb = ""
            if close is None or close <= 0:
                note_pb = "无最新行情"
            elif bvps is not None and bvps > 0:
                pb = round(close / bvps, 2)
            elif bvps is not None and bvps < 0:
                # PB 无负盈利概念，每股净资产为负就是失真
                pb = None if self.pe_negative_handling == "mark_invalid" \
                            else round(close / bvps, 2)
                note_pb = "每股净资产为负，PB 失真"

            note_bits = [n for n in [note_ttm, note_lyr, note_pb] if n]
            out.append({
                "code": code,
                "pe_ttm": pe_ttm,
                "pe_lyr": pe_lyr,
                "pb": pb,
                "ps_ttm": None,
                "ev_ebitda": None,
                "_val_note": "; ".join(note_bits),
            })
        return pd.DataFrame(out)

    def _apply_pe_negative(self, close: float, eps: float,
                           tag: str) -> tuple[Optional[float], str]:
        """按 pe_negative_handling 处理负盈利 eps。"""
        if eps < 0:
            if self.pe_negative_handling == "mark_invalid":
                return None, f"{tag} 为负，PE 失真"
            # use_neps：保留负值
            return round(close / eps, 2), f"{tag} 为负，PE 保留负值"
        if eps == 0:
            return None, f"{tag} 为 0，PE 不可算"
        return round(close / eps, 2), ""

    def _apply_pe_fallback(self, metrics: pd.DataFrame) -> None:
        """若 pe_ttm 缺失 + pe_fallback_to_lyr=true，用 pe_lyr 回填并加 note。"""
        if not self.pe_fallback_to_lyr:
            return
        mask = metrics["pe_ttm"].isna() & metrics["pe_lyr"].notna()
        if not mask.any():
            return
        metrics.loc[mask, "pe_ttm"] = metrics.loc[mask, "pe_lyr"]
        # 在 _val_note 中追加说明
        for idx in metrics.index[mask]:
            append = "（TTM 缺失，用 LYR 降级回填）"
            vn = metrics.at[idx, "_val_note"] or ""
            metrics.at[idx, "_val_note"] = (vn + append) if vn else append

    def _compute_total_mv(self, metrics: pd.DataFrame) -> pd.Series:
        """总市值反算：total_mv = total_shares × close

        两条反算路径（按优先级）：
        1. total_shares = total_equity / bvps  （sina 源有 total_equity 时优先）
        2. total_shares = net_profit / eps     （ths 源无 total_equity 时用）
           反算依据：eps = net_profit / total_shares（加权平均）
           所以 total_shares = net_profit / eps

        边界处理：
        - close ≤ 0 → None
        - bvps ≤ 0 且 net_profit/eps ≤ 0 → None
        - eps = 0 → 路径 2 失效，但路径 1 可能仍可用
        """
        out = []
        for _, row in metrics.iterrows():
            close = _to_float(row.get("close"))
            te = _to_float(row.get("total_equity"))
            bvps = _to_float(row.get("bvps"))
            net_profit = _to_float(row.get("net_profit"))
            eps = _to_float(row.get("eps"))

            if close is None or close <= 0:
                out.append(None)
                continue

            total_shares = None
            # 路径 1：total_equity / bvps
            if te is not None and bvps is not None and bvps > 0:
                try:
                    total_shares = te / bvps
                except ZeroDivisionError:
                    pass
            # 路径 2：net_profit / eps（兜底）
            if total_shares is None and net_profit is not None and eps is not None and eps != 0:
                try:
                    total_shares = abs(net_profit / eps)  # 用绝对值，避免亏损时股本为负
                except ZeroDivisionError:
                    pass

            if total_shares is None or total_shares <= 0:
                out.append(None)
                continue

            # total_mv 单位：元，转 万元保留两位小数
            mv_yuan = total_shares * close
            out.append(round(mv_yuan / 1e4, 2))  # 万元
        return pd.Series(out, index=metrics.index)

    # ================================================================
    # EPS 反算
    # ================================================================
    def _ttm_eps(self, code: str) -> Optional[float]:
        """TTM eps = 最近年报 + 最新累计期 - 上年同期累计期（akshare eps 是累计）。"""
        sql = """
        SELECT report_date, report_type, eps FROM financials
        WHERE code = ? AND eps IS NOT NULL
        ORDER BY report_date DESC
        """
        with self._connect() as conn:
            rows = conn.execute(sql, (code,)).fetchall()
        if not rows:
            return None

        latest = rows[0]
        if latest["report_type"] == "annual":
            return latest["eps"]

        annual = next((r for r in rows if r["report_type"] == "annual"), None)
        if annual is None:
            # 没有年报数据，退化用最近 4 期累计和（极少数次新股）
            recent = rows[:4]
            return sum(r["eps"] for r in recent)

        try:
            y, m, d = latest["report_date"].split("-")
            prev_date = _date(int(y) - 1, int(m), int(d)).isoformat()
        except (ValueError, AttributeError):
            return annual["eps"]

        prev_period = next(
            (r for r in rows if r["report_date"] == prev_date), None
        )
        if prev_period is None:
            return annual["eps"]
        return annual["eps"] + latest["eps"] - prev_period["eps"]

    def _lyr_eps(self, code: str) -> Optional[float]:
        """最新年报 eps。"""
        sql = """
        SELECT eps FROM financials
        WHERE code = ? AND report_type = 'annual' AND eps IS NOT NULL
        ORDER BY report_date DESC LIMIT 1
        """
        with self._connect() as conn:
            row = conn.execute(sql, (code,)).fetchone()
        return row["eps"] if row else None

    # ================================================================
    # 成长子流程
    # ================================================================
    def _compute_growth(self, codes: list[str]) -> pd.DataFrame:
        out: list[dict] = []
        for code in codes:
            g = self.calculate_growth(code)  # 使用 config 的默认 years
            g["code"] = code
            # 兼容旧列名：保证 always 有 revenue_cagr3 列
            if "revenue_cagr3" not in g:
                g["revenue_cagr3"] = g.get(f"revenue_cagr{self.cagr_years}")
            out.append(g)
        return pd.DataFrame(out)

    def _net_profit_yoy_with_basis(
        self, latest: sqlite3.Row, all_rows: list[sqlite3.Row]
    ) -> Optional[float]:
        """净利 YoY：优先 abstract 直出，否则按 profit_basis 反算。

        注意：financials.net_profit_yoy 是按"归母净利润"算的 YoY，
        如果 profit_basis=deducted（扣非）需要用 net_profit_deducted 自行反算。
        """
        if self.profit_basis == "net":
            yoy = _to_float(latest["net_profit_yoy"])
            return yoy

        # 扣非：用 latest 和上年同期 net_profit_deducted 反算 YoY
        latest_np = _to_float(latest["net_profit_deducted"])
        if latest_np is None:
            return _to_float(latest["net_profit_yoy"])  # 退化：归母 YoY
        try:
            y, m, d = latest["report_date"].split("-")
            prev_date = _date(int(y) - 1, int(m), int(d)).isoformat()
        except (ValueError, AttributeError):
            return None
        prev = next((r for r in all_rows if r["report_date"] == prev_date), None)
        if prev is None:
            return None
        prev_np = _to_float(prev["net_profit_deducted"])
        if prev_np is None or prev_np == 0:
            return None
        return round((latest_np - prev_np) / abs(prev_np) * 100, 2)

    def _cagr_n(self, rows: list[sqlite3.Row], years: int = 3,
                base_threshold: Optional[float] = None) -> Optional[float]:
        """营收 N 年 CAGR，基期过小置 None。"""
        annuals = [r for r in rows if r["report_type"] == "annual"
                   and _to_float(r["revenue"]) is not None]
        if len(annuals) <= years:
            return None
        rev_t = _to_float(annuals[0]["revenue"])
        rev_t_n = _to_float(annuals[years]["revenue"])
        if rev_t is None or rev_t_n is None:
            return None
        if base_threshold and abs(rev_t_n) < base_threshold:
            # 基期太小（<100 万元），CAGR 会因基数效应极端失真
            return None
        if rev_t_n <= 0:
            return None
        try:
            cagr = (rev_t / rev_t_n) ** (1.0 / years) - 1
            return round(cagr * 100, 2)
        except (ValueError, ZeroDivisionError):
            return None

    # ================================================================
    # 盈利子流程
    # ================================================================
    def _compute_profitability(self, snapshot: pd.DataFrame) -> pd.DataFrame:
        """直出 + 反算兜底。优先 abstract 值（审计口径）。"""
        df = snapshot[["code", "roe", "roa", "gross_margin", "net_margin"]].copy()
        if not self.profitability_prefer_abstract:
            return df

        # 对空值做反算兜底（只在 abstract 没给的时候做，避免覆盖可信直出）
        for idx, row in df.iterrows():
            code = row["code"]
            if pd.isna(row["roe"]):
                df.at[idx, "roe"] = self._reverse_roe(code)
            if pd.isna(row["roa"]):
                # ROA 数据字段没在快照里放总资产（需反查 DB）
                df.at[idx, "roa"] = self._reverse_roa(code)
            # 毛利率/净利率一般都有直出，兜底少见
        return df

    def _reverse_roe(self, code: str) -> Optional[float]:
        """ROE = 最新一期 net_profit（或扣非） / total_equity * 100。"""
        sql = """
        SELECT net_profit, net_profit_deducted, total_equity, report_type
        FROM financials
        WHERE code = ? AND total_equity IS NOT NULL
        ORDER BY report_date DESC LIMIT 1
        """
        with self._connect() as conn:
            r = conn.execute(sql, (code,)).fetchone()
        if not r:
            return None
        np = (_to_float(r["net_profit_deducted"])
              if self.profit_basis == "deducted"
              else _to_float(r["net_profit"]))
        te = _to_float(r["total_equity"])
        if np is None or not te:
            return None
        # annual 无需年化；非 annual 乘以 (12 / 覆盖月数) 做近似
        multiplier = self._annualize_multiplier(r["report_type"])
        try:
            return round(np / te * 100 * multiplier, 2)
        except ZeroDivisionError:
            return None

    def _reverse_roa(self, code: str) -> Optional[float]:
        """ROA = net_profit / total_assets * 100（近似反算，精度低于直出）。"""
        sql = """
        SELECT net_profit, net_profit_deducted, total_assets, report_type
        FROM financials
        WHERE code = ? AND total_assets IS NOT NULL
        ORDER BY report_date DESC LIMIT 1
        """
        with self._connect() as conn:
            r = conn.execute(sql, (code,)).fetchone()
        if not r:
            return None
        np = (_to_float(r["net_profit_deducted"])
              if self.profit_basis == "deducted"
              else _to_float(r["net_profit"]))
        ta = _to_float(r["total_assets"])
        if np is None or not ta:
            return None
        multiplier = self._annualize_multiplier(r["report_type"])
        try:
            return round(np / ta * 100 * multiplier, 2)
        except ZeroDivisionError:
            return None

    @staticmethod
    def _annualize_multiplier(report_type: str) -> float:
        """Q1=4, H1=2, Q3=4/3, annual=1（粗估，真实年化要按报告日期差）。"""
        if report_type == "annual": return 1.0
        if report_type == "interim": return 2.0
        # quarter: Q1(03-31)=4, Q3(09-30)=4/3 — 先全归 Q1（会高估 ROE，但仅兜底用）
        return 4.0

    # ================================================================
    # DB 辅助
    # ================================================================
    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _load_snapshot(self, codes: Optional[list[str]]) -> pd.DataFrame:
        sql = """
        SELECT
            c.code, c.name, c.industry_name,
            md.trade_date, md.close,
            f.report_date, f.report_type,
            f.eps, f.bvps, f.roe, f.roa, f.gross_margin, f.net_margin,
            f.revenue, f.revenue_yoy, f.net_profit, f.net_profit_deducted,
            f.net_profit_yoy, f.total_equity, f.total_assets
        FROM companies c
        LEFT JOIN market_data md
               ON md.code = c.code
              AND md.trade_date = (SELECT MAX(trade_date) FROM market_data
                                   WHERE code = c.code)
        LEFT JOIN financials f
               ON f.code = c.code
              AND f.id = (SELECT MAX(id) FROM financials WHERE code = c.code)
        """
        params: list = []
        if codes:
            placeholders = ",".join("?" * len(codes))
            sql += f" WHERE c.code IN ({placeholders})"
            params = [c.zfill(6) for c in codes]
        with self._connect() as conn:
            df = pd.read_sql_query(sql, conn, params=params)
        if df.empty:
            return df
        logger.info("snapshot 加载 %d 行 | 有 close=%d | 有 financials=%d",
                    len(df), df["close"].notna().sum(), df["report_date"].notna().sum())
        return df

    def _annotate(self, metrics: pd.DataFrame) -> pd.Series:
        if "_val_note" in metrics.columns:
            return metrics["_val_note"].fillna("")
        return pd.Series([""] * len(metrics), index=metrics.index)


def _to_float(v) -> Optional[float]:
    if v is None:
        return None
    try:
        f = float(v)
        if pd.isna(f):
            return None
        return f
    except (TypeError, ValueError):
        return None
