# CompsAuto 架构说明

## 一、项目定位

**CompsAuto = Comparable Companies Analysis Automation**

面向 IPO 尽职调查场景的自动化工具，将数小时的手工 Excel 可比公司分析工作压缩至分钟级，
内置数据质量验证与异常值检测模块，体现"多方法验证 + 状态分类"的工程思维。

## 二、总体架构

```
┌─────────────────┐     ┌─────────────────┐     ┌─────────────────┐
│   输入层        │────▶│   处理引擎       │────▶│   输出层        │
│  (行业/股票池)   │     │  (清洗/计算/验证) │     │  (报告/可视化)   │
└─────────────────┘     └─────────────────┘     └─────────────────┘
        │                       │                       │
        ▼                       ▼                       ▼
   选择行业代码            数据质量评分           可比公司分析表
   或自定义股票池          异常值标记             行业分布雷达图
                          多口径指标对齐         异常值审计日志
                          统计显著性验证         PDF/Excel 导出
```

## 三、模块说明

| 模块 | 阶段 | 职责 | 关键文件 |
|------|------|------|----------|
| 数据抓取 | Phase 1 | 行业/股票池 -> SQLite | [src/data_fetcher.py](../src/data_fetcher.py) |
| 指标计算 | Phase 2 | 原始数据 -> 标准化指标表 | [src/metrics_engine.py](../src/metrics_engine.py) |
| 质量审计 | Phase 3 | 指标表 -> 评级 + 异常标记 ⭐ | [src/quality_auditor.py](../src/quality_auditor.py) |
| 可视化 | Phase 4 | 指标+审计 -> HTML 面板 | [src/visualizer.py](../src/visualizer.py) |
| 报告生成 | Phase 5 | 聚合 -> Excel/PDF/HTML | [src/report_generator.py](../src/report_generator.py) |
| 主编排 | — | CLI 入口，串联五阶段 | [comps_auto.py](../comps_auto.py) |

## 四、数据流

```
config.yaml
     │
     ▼
┌──────────┐  companies   ┌──────────────┐  metrics   ┌──────────────┐
│DataFetcher│─────────────▶│MetricsEngine │───────────▶│QualityAuditor │
└──────────┘  financials  └──────────────┘ DataFrame └──────────────┘
              market_data                                      │ audit
                                                                ▼
                                              ┌─────────────────────────┐
                                              │ Visualizer + ReportGen  │
                                              └───────────┬─────────────┘
                                                          ▼
                                          report/ (xlsx / pdf / html)
```

## 五、关键设计决策

### 5.1 数据库设计
- 三张核心表 + 一张视图：`companies` / `financials` / `market_data` / `v_latest_snapshot`
- 所有表均带 `source` 与 `fetched_at` 字段，**可溯源**（投行尽调硬要求）
- `INSERT OR REPLACE` 实现增量更新，避免全量重抓

### 5.2 口径对齐
见 [VALIDATION.md](./VALIDATION.md) §2。

### 5.3 错误隔离
- 数据抓取：单只股票失败记录到 `cache/fetch_failures.log`，不中断流程
- 指标计算：缺值返回 `NaN`，由审计层降级处理
- 渲染防护：所有外部依赖异常被捕获，输出红色错误到 `#root`（前端规则迁移）

### 5.4 增量更新
通过 `market_data.fetched_at` 与 `financials.report_date` 判断"上次抓到哪里"，
仅请求最新报告期/交易日，节省时间且降低风控触发概率。
