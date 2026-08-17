"""
Phase 4：可视化与交互
================================================
职责：让非技术用户（律师/投行同事）一眼看懂结果。

输出物（plotly 交互式 HTML）
------
    1. PE vs 营收增速散点图（气泡大小=市值，颜色=质量评级）
    2. 分位数表 P25/P50/P75/均值（投行标准估值区间）
    3. 质量审计面板（异常清单表格，可复制进工作底稿）
    4. 综合报告 report.html（包含上述三图 + 数据表）
"""
from __future__ import annotations

import logging
from pathlib import Path

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
from plotly.subplots import make_subplots

logger = logging.getLogger(__name__)


# 评级 -> 颜色（与 config.yaml 保持一致）
GRADE_COLOR = {
    "A": "#2ecc71",   # 绿
    "B": "#f1c40f",   # 黄
    "C": "#e67e22",   # 橙
    "D": "#e74c3c",   # 红
}


class Visualizer:
    """指标表 + 审计表 -> HTML 可视化面板。"""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        vcfg = cfg.get("visualization", {})
        self.output_dir = Path(vcfg.get("output_dir", "./report/html"))
        self.colors = vcfg.get("color_scheme", GRADE_COLOR)
        self.bubble_scale = float(vcfg.get("bubble_size_scale", 1.5))

    def run(self, metrics: pd.DataFrame, audit: pd.DataFrame,
            output_dir: str | None = None) -> dict:
        """主入口：生成全部图表。返回 {name: html_path}。"""
        if output_dir:
            self.output_dir = Path(output_dir) / "html"
        self.output_dir.mkdir(parents=True, exist_ok=True)
        logger.info("Visualizer.run | 输出目录=%s", self.output_dir)

        results = {}
        # 1. PE vs 营收增速散点
        results["scatter"] = self._scatter_pe_growth(metrics)
        # 2. 分位数表
        results["quantile"] = self._quantile_table(metrics)
        # 3. 质量审计面板
        results["panel"] = self._quality_panel(metrics, audit)
        # 4. 异常值明细列表
        results["anomaly"] = self._anomaly_list(audit)
        return results

    # ================================================================
    # 图 1：PE vs 营收增速散点图
    # ================================================================
    def _scatter_pe_growth(self, metrics: pd.DataFrame) -> Path:
        """气泡散点：x=PE(TTM), y=营收增速, size=市值, color=overall_grade。

        显示策略（可审计 + 可读）：
            主图只展示主体分布：pe_ttm ∈ (0, 1000] 且 |revenue_yoy| ∈ [0, 500]
            极端值（PE > 1000 或 |YoY| > 500）不入主图，
            但会在标题下的脚注中列出公司名单，保证数据完整性。
            这样既不会出现"X 轴 10^45"的可视化 bug，又保持法律尽调的可审计性。
        """
        df = metrics.copy()
        # 基础非空过滤
        df = df.dropna(subset=["pe_ttm", "revenue_yoy", "total_mv"])

        # 主体分布区间（投行常用）：
        #   PE ∈ (0, 1000] （排除 EPS≈0 的反算失真样本与负盈利已置空的样本）
        #   YoY ∈ [-500, 500]% （排除低基数反转导致的极端增速）
        PE_MAX = 1000.0
        YOY_MAX = 500.0
        mask_plot = (
            (df["pe_ttm"] > 0) &
            (df["pe_ttm"] <= PE_MAX) &
            (df["revenue_yoy"].abs() <= YOY_MAX)
        )
        df_plot = df[mask_plot].copy()
        df_excl = df[~mask_plot].copy()  # 被排除的极端值，留作脚注

        df_plot["size"] = (df_plot["total_mv"] * self.bubble_scale).clip(lower=20)
        df_plot["label"] = df_plot.apply(
            lambda r: f"{r['name']}({r['code']})<br>PE={r['pe_ttm']:.1f} "
                      f"YoY={r['revenue_yoy']:.1f}%<br>"
                      f"市值={r['total_mv']:.0f}万<br>评级={r['overall_grade']}<br>"
                      f"{r.get('note','')}",
            axis=1
        )
        # 行业中位数参考线（基于主体样本，避免极端值拉偏）
        med_pe = df_plot["pe_ttm"].median()
        med_yoy = df_plot["revenue_yoy"].median()

        title = "可比公司估值散点：PE vs 营收增速（气泡=总市值，颜色=质量评级）"
        if len(df_excl) > 0:
            excl_items = [f"{r['name']}({r['code']}) PE={r['pe_ttm']:.0f} YoY={r['revenue_yoy']:.1f}%"
                          for _, r in df_excl.iterrows()]
            caption = (
                f"<span style='color:#95a5a6;font-size:11px;'>"
                f"注：主图显示 PE ∈ (0, 1000] 且 |YoY| ∈ [0, 500]% 的样本；"
                f"被排除的 {len(df_excl)} 家极端值：{'; '.join(excl_items)}"
                f"</span>"
            )
        else:
            caption = ""

        fig = px.scatter(
            df_plot, x="pe_ttm", y="revenue_yoy",
            size="size", color="overall_grade",
            color_discrete_map=self.colors,
            hover_name="name", hover_data={"label": True, "size": False},
            labels={"pe_ttm": "PE (TTM, 倍)", "revenue_yoy": "营收同比 YoY (%)"},
            title=title + ("<br>" + caption if caption else ""),
            template="plotly_white",
        )
        # 参考线：行业中位数 PE / 中位数 YoY
        fig.add_hline(y=med_yoy, line_dash="dash", line_color="#95a5a6",
                      annotation_text=f"行业中位数 YoY={med_yoy:.1f}%")
        fig.add_vline(x=med_pe, line_dash="dash", line_color="#95a5a6",
                      annotation_text=f"行业中位数 PE={med_pe:.1f}")
        # 对数轴，但在 (0, 1000] 区间下对数轴不会出现 10^45 问题
        fig.update_xaxes(type="log", range=[0.2, 3.1])  # ~PE 1.6 ~ 1250
        fig.update_layout(height=650, margin=dict(t=110))  # 留标题脚注空间

        out = self.output_dir / "scatter_pe_growth.html"
        fig.write_html(out, include_plotlyjs="cdn")
        logger.info("散点图已输出 %s（主图 %d 点，排除 %d 极端点）",
                    out, len(df_plot), len(df_excl))
        return out

    # ================================================================
    # 图 2：分位数表（投行标准格式）
    # ================================================================
    def _quantile_table(self, metrics: pd.DataFrame) -> Path:
        """计算各指标 P25/P50/P75/均值，渲染成 HTML 表格。"""
        cols = [
            "pe_ttm", "pe_lyr", "pb", "roe", "roa",
            "gross_margin", "net_margin", "revenue_yoy",
            "revenue_cagr3", "net_profit_yoy", "total_mv",
        ]
        rows = []
        for col in cols:
            if col not in metrics.columns:
                continue
            series = metrics[col].dropna()
            if len(series) < 2:
                continue
            rows.append({
                "指标": col,
                "样本数": len(series),
                "P25": round(series.quantile(0.25), 2),
                "P50 (中位数)": round(series.quantile(0.50), 2),
                "P75": round(series.quantile(0.75), 2),
                "均值": round(series.mean(), 2),
                "最小": round(series.min(), 2),
                "最大": round(series.max(), 2),
            })
        df = pd.DataFrame(rows)

        fig = go.Figure(data=[go.Table(
            header=dict(
                values=["<b>指标</b>", "<b>样本数</b>",
                        "<b>P25</b>", "<b>P50 (中位数)</b>",
                        "<b>P75</b>", "<b>均值</b>",
                        "<b>最小</b>", "<b>最大</b>"],
                fill_color="#34495e", font=dict(color="white", size=12),
                align="center"
            ),
            cells=dict(
                values=[df[c] for c in df.columns],
                fill_color=[["#f8f9fa", "#ecf0f1"] * (len(df) // 2 + 1)],
                align="center", font=dict(size=11),
                format=[None, None, ".2f", ".2f", ".2f", ".2f", ".2f", ".2f"],
            )
        )])
        fig.update_layout(
            title="可比公司指标分位数表（投行标准估值区间）",
            height=400 + 25 * len(df),
        )

        out = self.output_dir / "quantile_table.html"
        fig.write_html(out, include_plotlyjs="cdn")
        logger.info("分位数表已输出 %s", out)
        return out

    # ================================================================
    # 图 3：质量审计面板（异常清单表格）
    # ================================================================
    def _quality_panel(self, metrics: pd.DataFrame,
                       audit: pd.DataFrame) -> Path:
        """质量评级矩阵：行=公司，列=关键指标，颜色按 grade 映射。"""
        if audit is None or audit.empty:
            # 生成空表
            fig = go.Figure(data=[go.Table(
                header=dict(values=["<b>无异常</b>"], align="center"),
                cells=dict(values=[["所有公司均通过质量检测"]], align="center"),
            )])
            out = self.output_dir / "quality_panel.html"
            fig.write_html(out, include_plotlyjs="cdn")
            return out

        # 取每家公司的最差评级
        overall = metrics[["code", "name", "overall_grade", "pe_ttm",
                           "pb", "roe", "revenue_yoy", "revenue_cagr3",
                           "note"]].copy()
        # 排序：按评级降序（最差在前）
        order = {"A": 0, "B": 1, "C": 2, "D": 3}
        overall["sort_key"] = overall["overall_grade"].map(order)
        overall = overall.sort_values(["sort_key", "code"]).drop("sort_key", axis=1)

        # 统计各评级的异常数
        anomaly_count = audit.groupby("code").size().to_dict()
        overall["异常数"] = overall["code"].map(anomaly_count).fillna(0).astype(int)

        # 拼接所有异常原因（按 code 聚合）
        if not audit.empty:
            reason_concat = audit.groupby("code")["reason"].apply(
                lambda xs: "<br>".join(f"• {x}" for x in xs)
            ).to_dict()
        else:
            reason_concat = {}
        overall["异常明细"] = overall["code"].map(reason_concat).fillna("")

        # 表格渲染
        def color_row(grade: str) -> str:
            return self.colors.get(grade, "#ffffff")

        header_vals = ["<b>代码</b>", "<b>名称</b>", "<b>评级</b>",
                      "<b>PE_TTM</b>", "<b>PB</b>", "<b>ROE(%)</b>",
                      "<b>营收YoY(%)</b>", "<b>CAGR3(%)</b>",
                      "<b>异常数</b>", "<b>异常明细</b>"]
        cell_vals = [
            overall["code"], overall["name"], overall["overall_grade"],
            overall["pe_ttm"].apply(lambda v: "-" if pd.isna(v) else f"{v:.1f}"),
            overall["pb"].apply(lambda v: "-" if pd.isna(v) else f"{v:.2f}"),
            overall["roe"].apply(lambda v: "-" if pd.isna(v) else f"{v:.2f}"),
            overall["revenue_yoy"].apply(lambda v: "-" if pd.isna(v) else f"{v:.2f}"),
            overall["revenue_cagr3"].apply(lambda v: "-" if pd.isna(v) else f"{v:.2f}"),
            overall["异常数"],
            overall["异常明细"],
        ]
        # 按评级着色每行
        row_colors = [color_row(g) for g in overall["overall_grade"]]

        fig = go.Figure(data=[go.Table(
            header=dict(values=header_vals, fill_color="#2c3e50",
                        font=dict(color="white", size=12), align="center"),
            cells=dict(
                values=cell_vals,
                fill_color=[row_colors] * len(header_vals),
                align="center", font=dict(size=11),
            )
        )])
        fig.update_layout(
            title="质量审计面板（颜色: 绿=A 黄=B 橙=C 红=D）",
            height=400 + 30 * len(overall),
        )
        out = self.output_dir / "quality_panel.html"
        fig.write_html(out, include_plotlyjs="cdn")
        logger.info("质量面板已输出 %s", out)
        return out

    # ================================================================
    # 图 4：异常值明细列表（可复制进工作底稿）
    # ================================================================
    def _anomaly_list(self, audit: pd.DataFrame) -> Path:
        """异常值明细列表，按 grade 降序。"""
        if audit is None or audit.empty:
            fig = go.Figure(data=[go.Table(
                header=dict(values=["<b>无异常</b>"]),
                cells=dict(values=[["所有指标均通过"]]),
            )])
            out = self.output_dir / "anomaly_list.html"
            fig.write_html(out, include_plotlyjs="cdn")
            return out

        df = audit.sort_values(["grade", "code"], ascending=[False, True])

        header_vals = ["<b>代码</b>", "<b>异常指标</b>", "<b>数值</b>",
                       "<b>评级</b>", "<b>异常原因</b>"]
        cell_vals = [
            df["code"], df["metric"],
            df["value"].apply(lambda v: "-" if pd.isna(v) else f"{v:.2f}"),
            df["grade"], df["reason"],
        ]
        # 按评级着色
        row_colors = [GRADE_COLOR.get(g, "#fff") for g in df["grade"]]

        fig = go.Figure(data=[go.Table(
            header=dict(values=header_vals, fill_color="#34495e",
                        font=dict(color="white", size=12), align="center"),
            cells=dict(
                values=cell_vals,
                fill_color=[row_colors] * len(header_vals),
                align="left", font=dict(size=11),
            )
        )])
        fig.update_layout(
            title=f"异常值明细日志（共 {len(df)} 条，可直接复制进律师工作底稿）",
            height=400 + 30 * len(df),
        )
        out = self.output_dir / "anomaly_list.html"
        fig.write_html(out, include_plotlyjs="cdn")
        logger.info("异常清单已输出 %s", out)
        return out
