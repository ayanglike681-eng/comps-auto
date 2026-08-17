"""
Phase 3 质量审计器测试
================================================
覆盖 QualityAuditor 的核心检测维度：
    1. 单指标 Z-score 异常
    2. 行业偏离度
    3. 跨指标矛盾
    4. 数据完整性评级
    5. 综合评级（取最差）

运行：
    pytest tests/test_quality_auditor.py -v
"""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
import pytest

# 让 pytest 能找到 src/
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.quality_auditor import QualityAuditor, METRIC_COLUMNS  # noqa: E402


@pytest.fixture
def cfg() -> dict:
    """最小可用配置。"""
    return {
        "anomaly_detection": {
            "z_score_threshold": 3.0,
            "industry_deviation_sigma": 2.0,
            "ts_jump_ratio": 5.0,
            "missing_ratio_downgrade": 0.20,
            "cross_metric_rules": [
                {
                    "name": "pe_pb_contradiction",
                    "condition": "pe_ttm > 200 and pb < 0.8",
                    "reason": "PE 极高但 PB 极低",
                }
            ],
        },
        "quality_grading": {
            "missing_ratio_weights": {"A": 0.0, "B": 0.20, "C": 0.40, "D": 0.60}
        },
    }


@pytest.fixture
def sample_metrics() -> pd.DataFrame:
    """构造 6 家公司指标表，含正常/异常/缺失样本。"""
    rows = [
        # 正常公司
        {"code": "C001", "name": "正常", "industry_name": "医药", "pe_ttm": 28.5, "pb": 4.0, "roe": 0.18, "revenue_yoy": 0.15},
        {"code": "C002", "name": "正常", "industry_name": "医药", "pe_ttm": 30.0, "pb": 4.2, "roe": 0.16, "revenue_yoy": 0.12},
        {"code": "C003", "name": "正常", "industry_name": "医药", "pe_ttm": 32.0, "pb": 4.1, "roe": 0.17, "revenue_yoy": 0.13},
        # Z-score 异常（PE 极高）
        {"code": "C004", "name": "高估值", "industry_name": "医药", "pe_ttm": 120.0, "pb": 4.3, "roe": 0.15, "revenue_yoy": 0.14},
        # 跨指标矛盾（PE 高 PB 低）
        {"code": "C005", "name": "矛盾", "industry_name": "医药", "pe_ttm": 250.0, "pb": 0.5, "roe": -0.05, "revenue_yoy": -0.30},
        # 数据严重缺失
        {"code": "C006", "name": "缺数据", "industry_name": "银行", "pe_ttm": None, "pb": None, "roe": None, "revenue_yoy": None},
    ]
    df = pd.DataFrame(rows)
    # 补齐其他 METRIC_COLUMNS
    for col in METRIC_COLUMNS:
        if col not in df.columns:
            df[col] = None
    return df


# ---------- 用例 ----------

def test_zscore_flags_outlier(cfg, sample_metrics):
    audit = QualityAuditor(cfg).run(sample_metrics.copy())
    pe_flags = audit[(audit["code"] == "C004") & (audit["metric"] == "pe_ttm")]
    assert not pe_flags.empty, "PE 极高的 C004 应被 Z-score 标记"


def test_cross_metric_contradiction_detected(cfg, sample_metrics):
    audit = QualityAuditor(cfg).run(sample_metrics.copy())
    contra = audit[(audit["code"] == "C005") & (audit["metric"] == "pe_pb_contradiction")]
    assert not contra.empty, "C005 应触发 PE/PB 矛盾规则"
    assert (contra["grade"] == "C").all()


def test_completeness_downgrade(cfg, sample_metrics):
    audit = QualityAuditor(cfg).run(sample_metrics.copy())
    comp = audit[audit["metric"] == "_completeness"]
    c006 = comp[comp["code"] == "C006"]
    assert not c006.empty, "全缺失的 C006 应有完整性异常记录"


def test_overall_grade_is_worst(cfg, sample_metrics):
    m = sample_metrics.copy()
    QualityAuditor(cfg).run(m)
    # C006 数据全缺 -> 最差
    assert m.loc[m["code"] == "C006", "overall_grade"].iloc[0] in {"C", "D"}
    # C001 完全正常 -> A
    assert m.loc[m["code"] == "C001", "overall_grade"].iloc[0] in {"A", "B"}


def test_industry_deviation(cfg, sample_metrics):
    audit = QualityAuditor(cfg).run(sample_metrics.copy())
    # C004 PE=120 偏离医药均值较大
    pe_dev = audit[(audit["code"] == "C004") & (audit["metric"] == "pe_ttm")]
    assert not pe_dev.empty
