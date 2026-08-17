"""
把 report/html/*.html 截图为 PNG，用于 examples/ 展示。
依赖：playwright（已随项目安装 chromium）
"""
import sys
from pathlib import Path
from playwright.sync_api import sync_playwright


def shot(html_path: Path, out_path: Path, width: int = 1400, height: int = 700,
         full_page: bool = True, wait_ms: int = 2000) -> None:
    """截 HTML 为 PNG。"""
    url = f"file://{html_path.resolve()}"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": width, "height": height})
        page.goto(url)
        page.wait_for_timeout(wait_ms)   # 等 plotly.js CDN 加载完成
        page.screenshot(path=str(out_path), full_page=full_page)
        browser.close()
    print(f"OK {out_path}")


if __name__ == "__main__":
    base = Path("report/html")
    out_dir = Path("examples")
    targets = [
        ("scatter_pe_growth.html", "scatter_pe_growth.png", 1400, 700, False),
        ("quality_panel.html",    "quality_panel.png",    1400, 2500, False),
        ("quantile_table.html",    "quantile_table.png",   1400, 700, False),
        ("anomaly_list.html",      "anomaly_list.png",     1400, 1500, False),
    ]
    for src, dst, w, h, full in targets:
        src_path = base / src
        if not src_path.exists():
            print(f"SKIP {src} (not found)")
            continue
        shot(src_path, out_dir / dst, width=w, height=h, full_page=full)
