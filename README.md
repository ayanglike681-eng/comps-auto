# CompsAuto — 可比公司分析自动化引擎

## 背景

> 作者：法学本科 + 法律职业资格（A证），自学 Python 与数据科学。
> 在准备资本市场（IPO/PE/VC）方向求职时，发现可比公司分析（Comps）是律师与分析师的共同基础工作，
> 但大量时间消耗在重复性数据整理与格式调整上。
> 本项目尝试用工程化方法提升这一环节的效率，同时保证数据质量——因为法律意见书对数据准确性要求极高。

> **一句话**：为 IPO 尽职调查中的可比公司分析（Comps）构建的自动化工具，将传统数小时的 Excel 手工工作压缩至分钟级，内置多层数据质量验证与异常审计模块。

---

## 核心能力

- **一键生成投行标准格式的可比公司表**（Excel 多 sheet：概览 / 指标 / 审计 / 分位数 / 异常）
- **交互式可视化报告**（Plotly HTML，鼠标悬停查看详情，可直接嵌入浏览器）
- **多层数据质量验证**（Z-score / 行业偏离度 / 跨指标矛盾 / 缺失率分级，A/B/C/D 四级评级）
- **多数据源容错与兜底**（akshare sina 主源 → 同花顺 ths 兜底，66 家科创板新股自动补全）
- **口径可配置化**（净利润 / PE(TTM/LYR) / 增速 / 市值 四大口径在 `config.yaml` 声明，配法律性文档 `METRICS_CALIBRATION.md`）

---

## 快速开始

```bash
# 1. 安装依赖
pip install -r requirements.txt

# 2. 抓取全行业 + 生成完整报告（HTML + Excel + CSV）
python comps_auto.py --industry=化学制药 --output=./report/

# 3. 自定义股票池
python comps_auto.py --codes 600519,000858,300750 --output=./report/

# 4. 限制抓取数量（测试用）
python comps_auto.py --industry=医药生物 --limit=10 --fetch-only

# 5. 跳过抓取，基于已有数据生成报告
python comps_auto.py --industry=化学制药 --skip-fetch
```

**输出文件**（在 `./report/`）：
- `report_<industry>_<date>.html` — 聚合 HTML 报告（含 4 张交互式图表 + 数据表 + 法律声明）
- `comps_table_<industry>_<date>.xlsx` — 投行格式 Excel（5 个 sheet）
- `audit_log_<industry>_<date>.csv` — 异常审计日志（可直接复制进律师工作底稿）
- `quality_report_<industry>_<date>.csv` — 全量指标表
- `html/` — 4 张独立 Plotly HTML 图表

---

## 技术亮点

### 1. 口径配置化（投行尽调要求）
所有财务指标口径在 [config.yaml](./config.yaml) 中声明，对应法律性文档 [docs/METRICS_CALIBRATION.md](./docs/METRICS_CALIBRATION.md)：

| 口径 | 选择 | 实现细节 |
|---|---|---|
| 净利润 | 归母净利润（可切扣非） | `profit_basis: net` |
| PE | TTM 主口径，缺失自动降级 LYR | TTM = 年报 + 最新期 - 上年同期 |
| 负盈利处理 | 置 None 避免污染中位数 | `pe_negative_handling: mark_invalid` |
| 营收增速 | YoY + 3 年 CAGR 同时输出 | 基期 < 100 万熔断 None |
| 市值 | 总市值 | 反算兜底：`net_profit / eps` |

### 2. 质量验证框架
借鉴计量经济学"多方法验证"思路，异常值需经多重确认才标记：

| 维度 | 方法 | 触发阈值 | 评级影响 |
|---|---|---|---|
| 单指标异常 | Z-score | \|z\| > 3.0 | B（需复核） |
| 行业偏离度 | CSAD 横截面离散度 | 偏离 > 2σ | B（高成长 / 需复核） |
| 跨指标矛盾 | 规则引擎 | PE 极高 + PB 极低 等 | C（仅作参考） |
| 数据完整性 | 缺失率分级 | > 20% / 40% / 60% | B / C / D |

### 3. 数据源韧性（三层数据源自动兜底）

化学制药行业 149 家公司在抓取阶段的真实分布：

| 数据源 | 公司数 | 字段完整度 | 触发原因 |
|---|---|---|---|
| sina financial_abstract | 83 | 105 期 + 全字段 | 主源，老股首选 |
| ths financial_abstract | 66 | 33 期 + 部分字段 | 科创板/创业板新股 sina 不返回 |
| 失败 | 0 | — | 三层兜底保证零失败 |

**市值反算的两条路径**（东财源被代理挡死时的工程化方案）：
- 路径 1（首选）：`total_shares = total_equity / bvps`
- 路径 2（兜底）：`total_shares = |net_profit / eps|`（依据：eps = net_profit / total_shares）

---

## 项目结构

```
comps-auto/
├── README.md                        ← 你正在看的文件
├── LICENSE                          ← MIT
├── requirements.txt                 ← 依赖清单
├── config.yaml                      ← 口径 / 异常阈值 / 评级权重 全部配置化
├── schema.sql                       ← SQLite 数据库设计（3 表 + 1 视图）
├── comps_auto.py                    ← 主入口 CLI（click），编排五阶段流水线
├── src/
│   ├── data_fetcher.py              ← Phase 1：数据抓取与增量更新
│   ├── metrics_engine.py            ← Phase 2：估值/成长/盈利指标计算与对齐
│   ├── quality_auditor.py           ← Phase 3：异常检测与质量评级
│   ├── visualizer.py                ← Phase 4：交互式 Plotly HTML 可视化
│   └── report_generator.py          ← Phase 5：Excel / HTML / CSV 报告导出
├── docs/
│   ├── ARCHITECTURE.md              ← 架构图、模块说明、数据流
│   ├── VALIDATION.md                ← 质量验证方法论
│   ├── METRICS_CALIBRATION.md       ← 口径选择说明（法律性文档）
│   └── LESSONS.md                   ← 问题与解决记录（Phase 1-5 全过程）
├── examples/
│   ├── scatter_pe_growth.png        ← 估值散点图截图
│   ├── quality_panel.png            ← 质量审计面板截图
│   └── excel_metrics_sheet.png      ← Excel 指标 sheet 截图
├── tests/
│   └── test_quality_auditor.py      ← Phase 3 核心模块测试
├── report/                          ← 输出目录（gitignore，不入库）
├── data/                            ← SQLite 数据库（gitignore）
└── cache/                           ← 抓取失败日志（gitignore）
```

---

## 示例输出

化学制药行业 149 家公司的完整跑通结果（2026-08-17）：

| 评级 | 含义 | 投行操作 | 数量 | 本次样本降级原因* |
|---|---|---|---|---|
| A | 数据完整，指标正常 | 直接纳入可比公司集 | 0 | — |
| B | 个别指标偏离，可解释 | 纳入，备注异常原因 | 0 | ths 源样本字段缺失率已到 25%+，直接跳 C 级 |
| C | 多项异常或数据缺失较多 | 谨慎纳入，需人工复核 | 107 | 缺失率 25%–33%（ths 源无 total_assets/roa 等字段） |
| D | 严重异常（亏损/资不抵债/数据大面积缺失） | 排除或单独列示 | 42 | 缺失率 42%–50%（ths 源科创板次新股字段进一步缺失） |

\* 本次样本的特殊性：化学制药 149 家中 **66 家是科创板/创业板次新股**，sina 主源不返回财务数据，
只能走同花顺兜底源；而 ths 源不返回 total_assets、roa、operating_cash_flow 等字段，
所以整体缺失率被系统性拉高 25%+。这是**数据源限制**，不是公司本身异常——实际可通过
`config.yaml → quality_grading.missing_ratio_weights` 调整阈值，让 25% 缺失率
样本定为 B 级（纳入但备注）。详细评级逻辑见 [docs/VALIDATION.md](./docs/VALIDATION.md)。

**关键指标分位数**（149 家化学制药）：

| 指标 | P25 | P50 (中位数) | P75 | 最大 |
|---|---|---|---|---|
| PE_TTM | 22.6 | 35.5 | 56.7 | 4306* |
| PB | 1.8 | 3.1 | 5.4 | 88.6 |
| ROE(%) | 4.1 | 9.2 | 14.0 | 32.1 |
| 营收 YoY(%) | -4.2 | 6.5 | 18.4 | 419.5 |
| 3 年 CAGR(%) | 4.3 | 12.0 | 22.5 | 188.1 |
| 总市值(万元) | 35,800 | 510,000 | 1,980,000 | 41,990,000 |

*PE > 1000 的样本源于 ths 数据源 eps 精度只有 4 位小数，对小净利公司反算失真，已通过 Z-score 标记人工复核。

**截图**：
- 估值散点图：[examples/scatter_pe_growth.png](./examples/scatter_pe_growth.png)
- 质量审计面板：[examples/quality_panel.png](./examples/quality_panel.png)
- Excel 指标 sheet：[examples/excel_metrics_sheet.png](./examples/excel_metrics_sheet.png)

---

## 技术栈

| 层 | 技术 | 选择理由 |
|---|---|---|
| 数据抓取 | akshare | 免费、A 股覆盖全、无需注册 |
| 数据存储 | SQLite (WAL) | 单文件可移植，零运维 |
| 数据处理 | pandas / numpy | 行业标准 |
| 可视化 | plotly | 交互式 HTML，鼠标悬停查看详情 |
| 报告导出 | openpyxl | 投行标准 Excel 多 sheet |
| CLI | click + yaml | 工程化 CLI 入口 |
| 测试 | pytest | 标准选型 |

---

## 配置示例

`config.yaml` 关键字段：

```yaml
metrics_convention:
  profit_basis: net              # 归母净利润（可切 deducted=扣非）
  pe_basis: ttm                  # PE 主口径
  pe_fallback_to_lyr: true       # TTM 缺失自动降级 LYR
  pe_negative_handling: mark_invalid  # 负盈利置 None
  cagr_years: 3
  cagr_base_threshold: 1.0e6     # 基期 < 100 万熔断 None
  mv_basis: total                # 总市值口径

anomaly_detection:
  z_score_threshold: 3.0
  industry_deviation_sigma: 2.0
  cross_metric_rules:
    - name: pe_pb_contradiction
      condition: "pe_ttm > 200 and pb < 0.8"
      reason: "PE 极高但 PB 极低，疑似数据错误或特殊估值"
    - name: roe_negative_equity
      condition: "roe > 0 and total_equity < 0"
      reason: "净资产为负却报正 ROE，会计逻辑矛盾"
```

---

## 文档导航

- [架构说明](./docs/ARCHITECTURE.md) — 五阶段流水线、模块边界、数据流
- [质量验证方法论](./docs/VALIDATION.md) — 多方法验证思路与异常检测算法
- [口径选择说明](./docs/METRICS_CALIBRATION.md) — 法律性文档，四大口径选择理由
- [问题与解决记录](./docs/LESSONS.md) — Phase 1-5 真实问题与防御措施

---

## 路线图

- [x] **Phase 1** — 数据基础设施（akshare 抓取 + SQLite 入库 + 增量更新）
- [x] **Phase 2** — 核心指标计算与口径对齐（PE/PB/ROE/增速 + 法律性校准文档）
- [x] **Phase 3** — 异常检测与质量评级（Z-score + 行业偏离 + 跨指标矛盾）
- [x] **Phase 4** — 可视化（Plotly 交互式 HTML，4 张图）
- [x] **Phase 5** — 报告生成（Excel 多 sheet + HTML 聚合 + CSV 日志）
- [ ] **Phase 6** — 文档与包装（README / examples / LICENSE，进行中）
- [ ] **Phase 7** — 工程化增强（PDF 报告 / 时序跳变检测 / 流通市值口径）

---

## License

[MIT](./LICENSE)
