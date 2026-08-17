"""
Phase 5：报告生成与工程化
================================================
职责：把指标表、审计表、图表打包成最终交付物。

输出物
------
    1. Excel .xlsx —— 投行格式，多 sheet（概览/指标/审计/分位数/异常）
    2. HTML 聚合报告（嵌入 Phase 4 图表 + 关键数据表）
    3. CSV audit log（异常清单，便于导入工作底稿）

不实现 PDF（weasyprint 中文依赖复杂，留 Phase 6）。
"""
from __future__ import annotations

import base64
import logging
from datetime import datetime
from pathlib import Path
from typing import Optional

import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill, Border, Side
from openpyxl.utils import get_column_letter

logger = logging.getLogger(__name__)


# 评级 -> Excel 填充色
GRADE_FILL = {
    "A": PatternFill("solid", fgColor="C6EFCE"),   # 绿
    "B": PatternFill("solid", fgColor="FFEB9C"),   # 黄
    "C": PatternFill("solid", fgColor="FFD9B3"),   # 橙
    "D": PatternFill("solid", fgColor="FFC7CE"),   # 红
}


class ReportGenerator:
    """指标 + 审计 -> Excel/HTML/CSV 报告。"""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        rcfg = cfg.get("report", {})
        self.output_dir = Path(rcfg.get("output_dir", "./report"))
        self.pdf_enabled = bool(rcfg.get("pdf_enabled", False))
        self.excel_template = rcfg.get("excel_template")

    def run(self, metrics: pd.DataFrame, audit: pd.DataFrame,
            output_dir: str, industry: Optional[str] = None,
            visualizer_results: Optional[dict] = None) -> dict:
        """主入口：生成全部报告，返回 {name: path}。"""
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        industry = industry or "comps"
        date_tag = datetime.now().strftime("%Y%m%d")
        logger.info("ReportGenerator.run | industry=%s 输出=%s", industry, self.output_dir)

        results = {}
        # 1. Excel
        results["excel"] = self._export_excel(metrics, audit, industry, date_tag)
        # 2. HTML 聚合报告
        results["html"] = self._export_html(
            metrics, audit, industry, date_tag, visualizer_results
        )
        # 3. CSV audit log
        results["csv"] = self._export_csv(audit, industry, date_tag)
        # 4. PDF（可选，暂未实现）
        if self.pdf_enabled:
            try:
                results["pdf"] = self._export_pdf(metrics, audit, industry)
            except Exception as e:  # noqa: BLE001
                logger.warning("PDF 生成失败（缺 weasyprint？）: %s", e)
        return results

    # ================================================================
    # Excel 报告（投行格式，多 sheet）
    # ================================================================
    def _export_excel(self, metrics: pd.DataFrame, audit: pd.DataFrame,
                     industry: str, date_tag: str) -> Path:
        out = self.output_dir / f"comps_table_{industry}_{date_tag}.xlsx"

        wb = Workbook()
        wb.remove(wb.active)
        # Sheet1: 概览
        self._sheet_overview(wb, metrics, industry)
        # Sheet2: 指标（带颜色编码）
        self._sheet_metrics(wb, metrics)
        # Sheet3: 审计
        self._sheet_audit(wb, metrics, audit)
        # Sheet4: 分位数
        self._sheet_quantile(wb, metrics)
        # Sheet5: 异常
        self._sheet_anomaly(wb, audit)

        wb.save(out)
        logger.info("Excel 报告已输出 %s", out)
        return out

    def _sheet_overview(self, wb: Workbook, metrics: pd.DataFrame, industry: str) -> None:
        ws = wb.create_sheet("概览")
        ws["A1"] = "CompsAuto 可比公司分析报告"
        ws["A1"].font = Font(bold=True, size=16)
        ws["A2"] = f"行业：{industry}    生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}"
        ws["A3"] = f"样本数：{len(metrics)}    评级分布：{self._grade_summary(metrics)}"

        ws["A5"] = "关键指标中位数"
        ws["A5"].font = Font(bold=True)
        ws.append([])  # 空行
        ws["A6"] = "指标"
        ws["B6"] = "中位数"
        ws["C6"] = "样本数"
        for cell in (ws["A6"], ws["B6"], ws["C6"]):
            cell.font = Font(bold=True)
            cell.fill = PatternFill("solid", fgColor="34495E")
            cell.font = Font(bold=True, color="FFFFFF")

        key_metrics = [
            ("PE_TTM", "pe_ttm"), ("PE_LYR", "pe_lyr"), ("PB", "pb"),
            ("ROE(%)", "roe"), ("毛利率(%)", "gross_margin"),
            ("营收YoY(%)", "revenue_yoy"), ("3年CAGR(%)", "revenue_cagr3"),
            ("总市值(万元)", "total_mv"),
        ]
        for i, (label, col) in enumerate(key_metrics, start=7):
            if col not in metrics.columns:
                continue
            series = metrics[col].dropna()
            ws.cell(row=i, column=1, value=label)
            ws.cell(row=i, column=2,
                    value=round(float(series.median()), 2) if len(series) else None)
            ws.cell(row=i, column=3, value=len(series))

        # 列宽
        ws.column_dimensions["A"].width = 22
        ws.column_dimensions["B"].width = 14
        ws.column_dimensions["C"].width = 10

    def _sheet_metrics(self, wb: Workbook, metrics: pd.DataFrame) -> None:
        ws = wb.create_sheet("指标")
        # 选列与中文表头
        columns = [
            ("code", "代码"), ("name", "名称"), ("industry_name", "行业"),
            ("close", "收盘价"), ("total_mv", "总市值(万元)"),
            ("pe_ttm", "PE_TTM"), ("pe_lyr", "PE_LYR"), ("pb", "PB"),
            ("roe", "ROE(%)"), ("roa", "ROA(%)"),
            ("gross_margin", "毛利率(%)"), ("net_margin", "净利率(%)"),
            ("revenue_yoy", "营收YoY(%)"), ("revenue_cagr3", "3年CAGR(%)"),
            ("net_profit_yoy", "净利YoY(%)"), ("overall_grade", "评级"),
            ("note", "备注"),
        ]
        # 写表头
        for i, (_, label) in enumerate(columns, start=1):
            cell = ws.cell(row=1, column=i, value=label)
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="2C3E50")
            cell.alignment = Alignment(horizontal="center")
        # 写数据
        for r, row in enumerate(metrics.itertuples(index=False), start=2):
            grade = getattr(row, "overall_grade", "")
            for c, (key, _) in enumerate(columns, start=1):
                val = getattr(row, key, None)
                if pd.isna(val):
                    val = None
                cell = ws.cell(row=r, column=c, value=val)
                # 按评级着色
                if grade in GRADE_FILL:
                    cell.fill = GRADE_FILL[grade]
        # 冻结表头 + 列宽
        ws.freeze_panes = "C2"
        for i, (_, label) in enumerate(columns, start=1):
            ws.column_dimensions[get_column_letter(i)].width = max(10, len(label) * 2)

    def _sheet_audit(self, wb: Workbook, metrics: pd.DataFrame,
                     audit: pd.DataFrame) -> None:
        ws = wb.create_sheet("审计")
        if audit is None or audit.empty:
            ws["A1"] = "无异常"
            return
        cols = ["code", "metric", "value", "grade", "reason"]
        labels = ["代码", "异常指标", "数值", "评级", "异常原因"]
        for i, label in enumerate(labels, start=1):
            cell = ws.cell(row=1, column=i, value=label)
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="34495E")
        df = audit.sort_values(["grade", "code"], ascending=[False, True])
        for r, row in enumerate(df.itertuples(index=False), start=2):
            grade = getattr(row, "grade", "")
            for c, key in enumerate(cols, start=1):
                val = getattr(row, key, None)
                cell = ws.cell(row=r, column=c, value=val)
                if grade in GRADE_FILL:
                    cell.fill = GRADE_FILL[grade]
        ws.column_dimensions["E"].width = 60
        ws.freeze_panes = "A2"

    def _sheet_quantile(self, wb: Workbook, metrics: pd.DataFrame) -> None:
        ws = wb.create_sheet("分位数")
        headers = ["指标", "样本数", "P25", "P50 (中位数)", "P75", "均值", "最小", "最大"]
        for i, h in enumerate(headers, start=1):
            cell = ws.cell(row=1, column=i, value=h)
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="34495E")

        cols = ["pe_ttm", "pe_lyr", "pb", "roe", "roa",
                "gross_margin", "net_margin", "revenue_yoy",
                "revenue_cagr3", "net_profit_yoy", "total_mv"]
        for r, col in enumerate(cols, start=2):
            if col not in metrics.columns:
                continue
            series = metrics[col].dropna()
            if len(series) < 2:
                continue
            ws.cell(row=r, column=1, value=col)
            ws.cell(row=r, column=2, value=len(series))
            ws.cell(row=r, column=3, value=round(float(series.quantile(0.25)), 2))
            ws.cell(row=r, column=4, value=round(float(series.quantile(0.50)), 2))
            ws.cell(row=r, column=5, value=round(float(series.quantile(0.75)), 2))
            ws.cell(row=r, column=6, value=round(float(series.mean()), 2))
            ws.cell(row=r, column=7, value=round(float(series.min()), 2))
            ws.cell(row=r, column=8, value=round(float(series.max()), 2))
        ws.freeze_panes = "A2"
        ws.column_dimensions["A"].width = 18

    def _sheet_anomaly(self, wb: Workbook, audit: pd.DataFrame) -> None:
        ws = wb.create_sheet("异常")
        if audit is None or audit.empty:
            ws["A1"] = "无异常"
            return
        # 仅取 Z-score / 行业偏离 / 跨指标矛盾（不算 _completeness）
        anomaly = audit[audit["metric"] != "_completeness"].copy()
        if anomaly.empty:
            ws["A1"] = "无 Z-score/跨指标异常（仅有完整性降级）"
            return
        cols = ["code", "metric", "value", "grade", "reason"]
        for i, c in enumerate(cols, start=1):
            cell = ws.cell(row=1, column=i, value=c)
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="C0392B")
        for r, row in enumerate(anomaly.itertuples(index=False), start=2):
            grade = getattr(row, "grade", "")
            for c, key in enumerate(cols, start=1):
                cell = ws.cell(row=r, column=c, value=getattr(row, key, None))
                if grade in GRADE_FILL:
                    cell.fill = GRADE_FILL[grade]
        ws.column_dimensions["E"].width = 60
        ws.freeze_panes = "A2"

    @staticmethod
    def _grade_summary(metrics: pd.DataFrame) -> str:
        if "overall_grade" not in metrics.columns:
            return "无评级"
        vc = metrics["overall_grade"].value_counts().sort_index()
        return " / ".join(f"{k}={v}" for k, v in vc.items())

    # ================================================================
    # HTML 聚合报告（嵌入 Phase 4 图表）
    # ================================================================
    def _export_html(self, metrics: pd.DataFrame, audit: pd.DataFrame,
                     industry: str, date_tag: str,
                     visualizer_results: Optional[dict]) -> Path:
        out = self.output_dir / f"report_{industry}_{date_tag}.html"

        # 准备头部
        html_parts = [f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<title>CompsAuto 报告 - {industry} - {date_tag}</title>
<style>
body {{ font-family: -apple-system, 'Microsoft YaHei', sans-serif; margin: 20px; color: #2c3e50; }}
h1 {{ color: #2c3e50; border-bottom: 3px solid #3498db; padding-bottom: 10px; }}
h2 {{ color: #34495e; margin-top: 40px; }}
.summary {{ background: #ecf0f1; padding: 15px; border-radius: 5px; margin: 20px 0; }}
.summary table {{ border-collapse: collapse; }}
.summary td {{ padding: 4px 12px; }}
.metric-grade-A {{ background: #C6EFCE; }}
.metric-grade-B {{ background: #FFEB9C; }}
.metric-grade-C {{ background: #FFD9B3; }}
.metric-grade-D {{ background: #FFC7CE; }}
iframe {{ width: 100%; height: 650px; border: 1px solid #bdc3c7; border-radius: 4px; }}
table.data {{ border-collapse: collapse; width: 100%; margin: 10px 0; }}
table.data th {{ background: #34495e; color: white; padding: 8px; text-align: left; }}
table.data td {{ padding: 6px 8px; border-bottom: 1px solid #ecf0f1; }}
table.data tr:hover {{ background: #f8f9fa; }}
</style>
</head>
<body>
<h1>CompsAuto 可比公司分析报告</h1>
<div class="summary">
  <table>
    <tr><td><b>行业</b></td><td>{industry}</td>
        <td><b>生成时间</b></td><td>{datetime.now().strftime('%Y-%m-%d %H:%M')}</td></tr>
    <tr><td><b>样本数</b></td><td>{len(metrics)}</td>
        <td><b>评级分布</b></td><td>{self._grade_summary(metrics)}</td></tr>
  </table>
</div>
"""]

        # 嵌入 Phase 4 图表
        if visualizer_results:
            html_parts.append("<h2>1. 估值散点图（PE vs 营收增速）</h2>")
            html_parts.append(self._embed_html(visualizer_results.get("scatter")))
            html_parts.append("<h2>2. 指标分位数表</h2>")
            html_parts.append(self._embed_html(visualizer_results.get("quantile")))
            html_parts.append("<h2>3. 质量审计面板</h2>")
            html_parts.append(self._embed_html(visualizer_results.get("panel")))
            html_parts.append("<h2>4. 异常值明细清单</h2>")
            html_parts.append(self._embed_html(visualizer_results.get("anomaly")))

        # 数据表（前 20 家）
        html_parts.append("<h2>5. 可比公司指标表（前 20 家）</h2>")
        html_parts.append(self._metrics_table_html(metrics.head(20)))

        html_parts.append("""
<h2>6. 法律声明</h2>
<p>本报告由 CompsAuto 自动生成。所有指标口径依据 <code>docs/METRICS_CALIBRATION.md</code>，
异常检测依据 <code>docs/VALIDATION.md</code>。涉及口径争议以校准文档为准。</p>
</body>
</html>""")

        out.write_text("\n".join(html_parts), encoding="utf-8")
        logger.info("HTML 报告已输出 %s", out)
        return out

    @staticmethod
    def _embed_html(path) -> str:
        """把 plotly HTML 嵌入 iframe。"""
        if not path:
            return "<p>（图表未生成）</p>"
        path = Path(path)
        if not path.exists():
            return f"<p>（图表文件缺失：{path.name}）</p>"
        # 用 iframe 引用本地文件
        return f'<iframe src="{path.name}"></iframe>'

    @staticmethod
    def _metrics_table_html(metrics: pd.DataFrame) -> str:
        cols = [
            ("code", "代码"), ("name", "名称"),
            ("close", "收盘价"), ("total_mv", "市值(万元)"),
            ("pe_ttm", "PE_TTM"), ("pb", "PB"),
            ("roe", "ROE(%)"), ("revenue_yoy", "YoY(%)"),
            ("revenue_cagr3", "CAGR3(%)"), ("overall_grade", "评级"),
        ]
        html = ['<table class="data"><thead><tr>']
        for _, label in cols:
            html.append(f"<th>{label}</th>")
        html.append("</tr></thead><tbody>")
        for _, row in metrics.iterrows():
            grade = str(row.get("overall_grade", ""))
            cls = f"metric-grade-{grade}" if grade in ("A", "B", "C", "D") else ""
            html.append(f'<tr class="{cls}">')
            for key, _ in cols:
                val = row.get(key)
                if pd.isna(val):
                    val_str = "-"
                elif isinstance(val, float):
                    val_str = f"{val:.2f}"
                else:
                    val_str = str(val)
                html.append(f"<td>{val_str}</td>")
            html.append("</tr>")
        html.append("</tbody></table>")
        return "".join(html)

    # ================================================================
    # CSV audit log
    # ================================================================
    def _export_csv(self, audit: pd.DataFrame,
                    industry: str, date_tag: str) -> Path:
        out = self.output_dir / f"audit_log_{industry}_{date_tag}.csv"
        if audit is not None and not audit.empty:
            audit.to_csv(out, index=False, encoding="utf-8-sig")
        else:
            # 空 audit 也创建一个 CSV
            pd.DataFrame(columns=["code", "metric", "value", "grade", "reason"]) \
              .to_csv(out, index=False, encoding="utf-8-sig")
        logger.info("audit log 已输出 %s", out)
        return out

    # ================================================================
    # PDF（暂未实现）
    # ================================================================
    def _export_pdf(self, metrics: pd.DataFrame, audit: pd.DataFrame,
                    industry: str) -> Path:
        raise NotImplementedError("PDF 生成暂未实现（weasyprint 中文依赖复杂，留 Phase 6）")
