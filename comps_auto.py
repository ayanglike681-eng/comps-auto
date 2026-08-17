"""
CompsAuto —— 可比公司分析自动化引擎
================================================
IPO 尽职调查中的 Comparable Companies Analysis 自动化工具。

主入口 CLI：编排 data_fetcher -> metrics_engine ->
quality_auditor -> visualizer -> report_generator 五阶段流水线。

用法示例
--------
    # 按行业抓取并生成完整报告
    python comps_auto.py --industry=医药生物 --output=./report/

    # 仅对指定股票池计算指标
    python comps_auto.py --codes 600519,000858,300750 --output=./report/

    # 只刷新数据（不生成报告）
    python comps_auto.py --industry=新能源 --fetch-only

    # 指定配置文件
    python comps_auto.py --industry=银行 --config=./config.yaml
"""
from __future__ import annotations

import sys
import logging
from pathlib import Path

import click
import yaml

from src.data_fetcher import DataFetcher
from src.metrics_engine import MetricsEngine
from src.quality_auditor import QualityAuditor
from src.visualizer import Visualizer
from src.report_generator import ReportGenerator

logger = logging.getLogger("comps_auto")
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)


def load_config(config_path: str) -> dict:
    """加载 config.yaml，缺失字段使用默认值。"""
    path = Path(config_path)
    if not path.exists():
        logger.warning("配置文件 %s 不存在，使用内置默认配置。", config_path)
        return {}
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


@click.command()
@click.option("--industry", "industry", default=None, help="行业名称（如 医药生物），与 --codes 二选一")
@click.option("--codes", "codes", default=None, help="自定义股票池，逗号分隔（如 600519,000858）")
@click.option("--config", "config_path", default="./config.yaml", help="配置文件路径")
@click.option("--output", "output_dir", default="./report", help="报告输出目录")
@click.option("--fetch-only", is_flag=True, default=False, help="仅抓取/更新数据，不生成报告")
@click.option("--skip-fetch", is_flag=True, default=False, help="跳过抓取，仅基于已有数据生成报告")
@click.option("--limit", "limit", default=None, type=int, help="限制抓取股票数量（测试用）")
def main(industry, codes, config_path, output_dir, fetch_only, skip_fetch, limit):
    """CompsAuto 主流程编排。"""
    cfg = load_config(config_path)

    # 1. 输入校验
    if not industry and not codes:
        click.echo(click.style("错误：必须指定 --industry 或 --codes", fg="red"))
        sys.exit(2)
    if industry and codes:
        click.echo(click.style("错误：--industry 与 --codes 互斥", fg="red"))
        sys.exit(2)

    target_codes = [c.strip() for c in codes.split(",")] if codes else None
    logger.info("启动 CompsAuto | industry=%s codes=%s fetch_only=%s", industry, target_codes, fetch_only)

    # 2. Phase 1：数据抓取
    fetcher = DataFetcher(cfg)
    if not skip_fetch:
        fetcher.run(industry=industry, codes=target_codes, limit=limit)
    if fetch_only:
        logger.info("仅抓取模式，退出。")
        return

    # 3. Phase 2：指标计算
    metrics = MetricsEngine(cfg).run(industry=industry, codes=target_codes)

    # 4. Phase 3：质量审计
    audit = QualityAuditor(cfg).run(metrics)

    # 5. Phase 4：可视化
    viz = Visualizer(cfg)
    viz_results = viz.run(metrics, audit, output_dir=output_dir)

    # 6. Phase 5：报告生成（聚合 Phase 4 图表）
    ReportGenerator(cfg).run(
        metrics, audit,
        output_dir=output_dir, industry=industry,
        visualizer_results=viz_results,
    )
    logger.info("全部完成。报告输出至 %s", output_dir)


if __name__ == "__main__":
    main()
