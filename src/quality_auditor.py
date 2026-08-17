"""
Phase 3：异常检测与数据质量验证  ⭐ 项目核心差异化
================================================
职责：对 Phase 2 输出的指标表，逐公司/逐指标打质量分（A/B/C/D）
      并附异常原因。这是本工具区别于普通爬虫项目的关键模块。

检测维度（迁移自 GENESIS 多方法验证思维）
----------------------------------------
    1. 单指标异常        Z-score > |3|          ← zscore_90d
    2. 跨指标矛盾        PE 高 PB 低等规则      ← 状态矛盾检测
    3. 时间序列跳变      单季营收突增 500%      ← centroid_jump 熔断
    4. 行业偏离度        偏离行业均值 2σ         ← CSAD 横截面离散度
    5. 数据完整性        缺失率 >20% 降级        ← 证据评级 A/B/C/D

输出结构
--------
    audit: DataFrame
        列 = code, name, metric, value, grade, reason
    评级汇总：每家公司一个综合 grade（取最差指标级别）
"""
from __future__ import annotations

import logging
from typing import Optional

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

# 待审计的指标列表（缺值/极端值都会影响评级）
METRIC_COLUMNS = [
    "pe_ttm", "pe_lyr", "pb", "ps_ttm", "ev_ebitda",
    "revenue_yoy", "revenue_cagr3", "net_profit_yoy",
    "roe", "roa", "gross_margin", "net_margin",
]


class QualityAuditor:
    """指标表 -> 质量评分 + 异常标记。"""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        ad = cfg.get("anomaly_detection", {})
        self.z_threshold = float(ad.get("z_score_threshold", 3.0))
        self.ind_sigma = float(ad.get("industry_deviation_sigma", 2.0))
        self.ts_jump_ratio = float(ad.get("ts_jump_ratio", 5.0))
        self.missing_downgrade = float(ad.get("missing_ratio_downgrade", 0.20))
        self.cross_rules = ad.get("cross_metric_rules", [])

    def run(self, metrics: pd.DataFrame) -> pd.DataFrame:
        """主入口：返回长表 audit（code, metric, value, grade, reason）。"""
        logger.info("QualityAuditor.run | rows=%d", len(metrics))

        reasons: list[dict] = []

        # 1. 数据完整性评级
        reasons.extend(self._check_completeness(metrics))

        # 2. 单指标 Z-score 异常
        reasons.extend(self._check_zscore(metrics))

        # 3. 行业偏离度
        reasons.extend(self._check_industry_deviation(metrics))

        # 4. 跨指标矛盾
        reasons.extend(self._check_cross_metric(metrics))

        # 5. 时间序列跳变（需要历史数据，Phase 3 后期接入）
        # reasons.extend(self._check_timeseries_jump(metrics))

        audit = pd.DataFrame(reasons)
        # 综合评级：每家公司取最差指标级别
        self._summarize_grade(metrics, audit)
        return audit

    # ---------- 检测实现 ----------
    def _check_completeness(self, metrics: pd.DataFrame) -> list[dict]:
        """缺失比例评级。"""
        out = []
        grade_map = self.cfg.get("quality_grading", {}).get("missing_ratio_weights", {})
        for _, row in metrics.iterrows():
            missing_ratio = row[METRIC_COLUMNS].isna().mean()
            grade = self._grade_by_missing(missing_ratio, grade_map)
            if grade != "A":
                out.append({
                    "code": row["code"], "metric": "_completeness",
                    "value": missing_ratio, "grade": grade,
                    "reason": f"缺失比例 {missing_ratio:.0%}",
                })
        return out

    def _check_zscore(self, metrics: pd.DataFrame) -> list[dict]:
        out = []
        for col in METRIC_COLUMNS:
            if col not in metrics.columns:
                continue
            series = metrics[col].dropna()
            if len(series) < 3:
                continue
            mean, std = series.mean(), series.std(ddof=0)
            if std == 0 or np.isnan(std):
                continue
            z = (series - mean) / std
            for idx, zv in z.items():
                if abs(zv) > self.z_threshold:
                    code_val = metrics.loc[idx, "code"]
                    out.append({
                        "code": code_val, "metric": col,
                        "value": float(metrics.loc[idx, col]),
                        "grade": "B",
                        "reason": f"{col} Z-score={zv:.2f} 超阈值 {self.z_threshold}",
                    })
        return out

    def _check_industry_deviation(self, metrics: pd.DataFrame) -> list[dict]:
        out = []
        for col in METRIC_COLUMNS:
            if col not in metrics.columns:
                continue
            grouped = metrics.groupby("industry_name")[col]
            for ind, series in grouped:
                if len(series) < 3:
                    continue
                mean, std = series.mean(), series.std(ddof=0)
                if std == 0 or np.isnan(std):
                    continue
                for idx, v in series.items():
                    sigma_dev = abs((v - mean) / std) if std else 0
                    if sigma_dev > self.ind_sigma:
                        code_val = metrics.loc[idx, "code"]
                        out.append({
                            "code": code_val, "metric": col,
                            "value": float(v), "grade": "B",
                            "reason": f"{col}={v:.2f} 偏离行业 {sigma_dev:.1f}σ（行业均值 {mean:.2f}）",
                        })
        return out

    def _check_cross_metric(self, metrics: pd.DataFrame) -> list[dict]:
        """按 config 中的 cross_metric_rules 检测跨指标矛盾。"""
        out = []
        for rule in self.cross_rules:
            cond = rule.get("condition", "")
            if not cond:
                continue
            try:
                mask = metrics.eval(cond)
            except Exception as e:  # noqa: BLE001
                logger.warning("跨指标规则 %s 解析失败：%s", rule.get("name"), e)
                continue
            for _, row in metrics[mask].iterrows():
                out.append({
                    "code": row["code"], "metric": rule["name"],
                    "value": None, "grade": "C",
                    "reason": rule.get("reason", "跨指标矛盾"),
                })
        return out

    # ---------- 辅助 ----------
    def _grade_by_missing(self, ratio: float, grade_map: dict) -> str:
        for grade, thr in grade_map.items():
            if ratio <= thr:
                return grade
        return "D"

    def _summarize_grade(self, metrics: pd.DataFrame, audit: pd.DataFrame) -> None:
        """给 metrics 增加 overall_grade 列（取该公司最差指标级别）。"""
        order = {"A": 0, "B": 1, "C": 2, "D": 3}
        if audit.empty:
            metrics["overall_grade"] = "A"
            return
        worst = audit.groupby("code")["grade"].apply(
            lambda g: max(g, key=lambda x: order.get(x, 0))
        )
        metrics["overall_grade"] = metrics["code"].map(worst).fillna("A")
