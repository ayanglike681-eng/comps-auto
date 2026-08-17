"""
把 Excel 指标 sheet 渲染为 PNG 表格图（matplotlib + pandas）。
这是绕开 LibreOffice 缺失的工程化方案。
"""
from pathlib import Path

import matplotlib.pyplot as plt
import pandas as pd
from openpyxl import load_workbook
from matplotlib import font_manager

# 中文字体：macOS 实测可用名（matplotlib font_manager 注册名）
plt.rcParams["font.family"] = ["Songti SC", "Heiti TC", "STHeiti", "sans-serif"]
plt.rcParams["axes.unicode_minus"] = False


def render_sheet(xlsx: Path, sheet_name: str, out_png: Path,
                 max_rows: int = 25, max_cols: int = 10) -> None:
    wb = load_workbook(xlsx, data_only=True)
    ws = wb[sheet_name]
    rows = list(ws.iter_rows(values_only=True, max_row=max_rows + 1,
                            max_col=max_cols))
    if not rows:
        print(f"SKIP {sheet_name} empty")
        return
    # 第一行作表头
    header = [str(c) if c is not None else "" for c in rows[0]]
    data = []
    for r in rows[1:]:
        data.append([c if c is not None else "" for c in r])
    df = pd.DataFrame(data, columns=header)

    # 渲染为表格图
    fig, ax = plt.subplots(figsize=(16, min(0.4 * len(df) + 1.5, 20)))
    ax.axis("off")
    table = ax.table(cellText=df.values, colLabels=df.columns,
                     cellLoc="center", loc="center")
    table.auto_set_font_size(False)
    table.set_fontsize(9)
    table.scale(1, 1.4)
    # 表头样式
    for j in range(len(header)):
        c = table[0, j]
        c.set_facecolor("#34495E")
        c.set_text_props(color="white", weight="bold")
    # 数据行交替色
    for i in range(len(df)):
        for j in range(len(header)):
            cell = table[i + 1, j]
            cell.set_facecolor("#f8f9fa" if i % 2 == 0 else "#ecf0f1")
    plt.title(f"Excel sheet: {sheet_name}", fontsize=14, pad=20)
    plt.tight_layout()
    out_png.parent.mkdir(parents=True, exist_ok=True)
    plt.savefig(out_png, dpi=140, bbox_inches="tight")
    plt.close()
    print(f"OK {out_png}")


if __name__ == "__main__":
    xlsx = Path("report/comps_table_化学制药_20260817.xlsx")
    out = Path("examples/excel_metrics_sheet.png")
    render_sheet(xlsx, "指标", out, max_rows=20, max_cols=10)
