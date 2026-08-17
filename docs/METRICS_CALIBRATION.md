# CompsAuto 指标口径校准说明
> 版本：v1.0 | 生效日期：2026-08-17 | 文档代码：MC-2026-0817

## 0. 文档目的

本文件是 CompsAuto 可比公司分析引擎的**法律性文件**，规定了指标计算的唯一口径、
降级策略、与异常处理办法。任何代码实现、最终报告、审计留痕都必须与本文件一致。
修改本文件必须同步修改 `config.yaml` 的 `metrics_convention` 段，反之亦然。

本文件对应的技术实现：

- 配置：[config.yaml](file:///Users/Zhuanz/Desktop/CompsAuto/config.yaml)
- 计算代码：[metrics_engine.py](file:///Users/Zhuanz/Desktop/CompsAuto/src/metrics_engine.py)
- 异常检测：[quality_auditor.py](file:///Users/Zhuanz/Desktop/CompsAuto/src/quality_auditor.py)

---

## 1. 净利润口径（profit_basis）

### 1.1 选择结果

| 项目 | 当前选择 |
|---|---|
| 配置项 | `metrics_convention.profit_basis = "net"` |
| 选择含义 | 使用**归母净利润**（financials 表 `net_profit` 列） |
| 替代选项 | `"deducted"`：扣非归母净利润（`net_profit_deducted` 列） |

### 1.2 选择理由（法律思维）

1. **监管口径对齐**：IPO 招股书"最近三年及一期主要财务指标"章节中，
   主板/创业板/科创板均优先披露"归属于母公司所有者的净利润"，
   扣非净利润只作为辅助指标出现。若本工具默认采用扣非，会与尽调底稿直接对比时产生口径差。

2. **新股与资产重组期稳定性**：扣非净利润的"非经常性损益"判定具有主观性
   （同行业不同公司对政府补助、金融资产公允价值变动的分类可能不同）。
   在可比公司样本中同时包含 *上市超 10 年老股* 与 *上市 <1 年新股* 时，
   扣非口径漂移可能产生系统性偏差，而先统一归母再视情况切扣非，更有利于审计复核。

3. **字段完备性**：akshare `stock_financial_abstract` 同时返回 `归母净利润` 与
   `扣非净利润`，两列完备率均接近 100%，切换无数据断层风险。

### 1.3 切换方法

用户仅需修改 `config.yaml`：

```yaml
metrics_convention:
  profit_basis: deducted   # 切换后自动影响：
                           #   - net_profit_yoy（YoY 反算基期切换）
                           #   - ROE/ROA 反算兜底（分母用扣非）
```

**注意**：切换后必须重新跑 `metrics_engine.align_metrics()`，不得跨口径混用审计结果。

---

## 2. PE 倍数口径（pe_basis / pe_fallback / pe_negative_handling）

### 2.1 选择结果

| 项目 | 当前选择 |
|---|---|
| 主口径 | `pe_basis = "ttm"` |
| 空窗期降级 | `pe_fallback_to_lyr = true` |
| 负盈利处理 | `pe_negative_handling = "mark_invalid"` |

### 2.2 主口径：TTM（Trailing Twelve Months）

**算法**（akshare `financial_abstract` 的 eps 是**年初至今累计值**）：

```
TTM_eps = 最近一个完整年度 eps + 最新累计期 eps - 上年同期累计期 eps
PE_TTM  = close / TTM_eps
```

边界处理：

1. 最新一期 = annual（即 12-31 报告期）：TTM_eps = 年报 eps
2. 找不到上年同期：TTM_eps 退化 = 最近年报 eps，并在 `note` 列标注
   "（TTM 缺失，用 LYR 降级回填）"
3. 无年报（次新股）：TTM_eps 退化 = 最近 4 期累计之和（**会高估**，仅兜底）

### 2.3 空窗期降级 LYR

当 `pe_fallback_to_lyr=true` 且 PE_TTM 缺失时，自动用 PE_LYR 回填：

```
LYR_eps = 最近一个完整年度 eps
PE_LYR  = close / LYR_eps
```

回填后 `note` 列追加 "（TTM 缺失，用 LYR 降级回填）"，便于审计回溯。

### 2.4 负盈利处理

| 处理方式 | 配置值 | 效果 | 适用场景 |
|---|---|---|---|
| 置空失效（默认） | `mark_invalid` | eps ≤ 0 时 PE = None | 估值中位数/行业均值计算 |
| 保留负值 | `use_neps` | eps < 0 时保留 close/eps（负值） | 极端值散点图 / 资不抵债排查 |

**理由**：负 PE 会破坏行业估值中位数（-300 的 PE 把均值拉成负数）。
可比公司分析的**标准做法**是：负盈利公司的 PE 标记为 N/A，
改用 PB / PS / EV-EBITDA 做估值交叉验证。本工具默认采用行业做法。

### 2.5 量纲校验

- 输入 `close` 单位：人民币 **元/股**（sina spot 直出）
- 输入 `eps` 单位：人民币 **元/股**（financial_abstract 直出，已经是每股指标）
- 输出 PE：**倍**，无量纲。正常 A 股公司区间 10-100，<0 视为无效

---

## 3. 营收增速口径（revenue_yoy / revenue_cagrN）

### 3.1 选择结果

| 项目 | 当前选择 |
|---|---|
| 同时输出 YoY 与 CAGR | `growth_output_both = true` |
| CAGR 回溯年数 | `cagr_years = 3` |
| CAGR 基期过小阈值 | `cagr_base_threshold = 1e6`（100 万元） |

### 3.2 营收同比（YoY）

- 数据来源：`financial_abstract` 直出 `营业总收入增长率` 列
- 单位：**%**（如 -11.14 表示同比 -11.14%）
- 口径：akshare 直出，与巨潮资讯一致。新股或资产重组期可能缺失。

### 3.3 N 年复合增长率（CAGR）

算法：

```
CAGR_N = (Revenue_t / Revenue_t-N) ** (1/N) - 1   (乘以 100 转 %)
```

触发为 None 的情形（**必须为 None，不得硬输出 0**）：

1. 年报样本数 ≤ N（连 N+1 个完整财年都拿不到）
2. 基期 Revenue_t-N ≤ 0（从 0 起步、或当年亏损）
3. **基数效应熔断**：基期 Revenue_t-N 绝对值 < 100 万元
   - 例：A 公司 2020 年营收 50 万元，2023 年营收 5000 万元
     → 3 年 CAGR ≈ 4573%，会严重偏离行业分布。此时输出 None 并让审计层
     走 _completeness 降级，避免 Z-score 误报。

### 3.4 净利同比（net_profit_yoy）

- 当 `profit_basis = "net"`：直接用 abstract 直出 `归属母公司净利润增长率`
- 当 `profit_basis = "deducted"`：不用 abstract 直出（直出是归母），
  而按 `(扣非最新期 - 扣非上年同期) / |扣非上年同期| * 100` 自行反算。
  若扣非缺失则退化用归母 YoY，并在审计层走 note 备注（todo 注：当前未备注）。

---

## 4. 市值口径（mv_basis）

| 项目 | 当前选择 |
|---|---|
| 主口径 | `mv_basis = "total"`（总市值） |

### 4.1 说明

- **总市值** = 总股本 × 最新收盘价。用于：
  - IPO 可比估值法（P/E × 净利润 vs 总市值核对）
  - 并购交易对价评估（控股权溢价基于总市值谈判）
- **流通市值**用于流动性冲击测算，本工具 P1 不作为主口径，留位 P2 启。

### 4.2 P1 临时限制

sina spot（`ak.stock_zh_a_spot()`）不返回总股本 / 总市值字段，
因此 `total_mv` 列在 P1 全为 None。P2 阶段将接入：

- 同花顺 `ak.stock_individual_info_em(symbol=code)`（可拿到总股本）
- 或东财 `stock_a_indicator_em`（可直出总市值）

对 Phase 1 "端到端跑通质量检测引擎"目标不构成阻塞——
估值倍数只用到 close / (eps 或 bvps)，不依赖 total_mv。

---

## 5. 盈利指标（ROE / ROA / 毛利率 / 净利率）

| 项目 | 选择 |
|---|---|
| 首选来源 | `profitability_prefer_abstract = true`（financial_abstract 直出） |
| 缺失兜底 | 用 net_profit/total_equity（或 total_assets）× 100 反算 |

### 5.1 直出优先理由

abstract 直出的 ROE/ROA 来自巨潮年报原文，是监管审计口径；
自行反算时会遇到：净利润/净资产该取期末还是期初期末均值、
是否扣非、是否年化等多种主观选择。**宁可少算，不可错算**——
因此默认用直出，只在 abstract 为空时做近似兜底。

### 5.2 兜底年化近似（仅 ROE / ROA 兜底时启用）

| report_type | 含义 | 年化乘数 |
|---|---|---|
| annual | 年报（1-12 月） | 1x |
| interim | 中报（1-6 月） | 2x |
| quarter | Q1/Q3（粗估 Q1） | 4x |

注意：真实年化应按报告天数/365 计算，Q3 实际应为 4/3。
本工具兜底实现全按 4x 处理，**仅用于填补空值做审计层缺失率降级**，
用户可从 note 识别并在最终报告中自行剔除/替换。

### 5.3 量纲

- ROE / ROA / 毛利率 / 净利率：单位 **%**
- 例：roe = 15.0 表示 15%（而不是 0.15）
- **重要**：`config.yaml` 中 `cross_metric_rules` 写规则时需用该量纲
  （如 `roe > 15` 表示 ROE 高于 15%，而不是 `roe > 0.15`）

---

## 6. PB 口径

算法：`PB = close / 每股净资产(bvps)`，bvps 用最新一期 financials 值。

负每股净资产的处理：

- 默认（mark_invalid）：PB = None，note = "每股净资产为负，PB 失真"
- use_neps：保留负值（PB < 0），用于排查资不抵债

---

## 7. 标准指标表字段列表（QualityAuditor 输入格式）

| 列名 | 来源 | 说明 |
|---|---|---|
| code | companies.code | 6 位证券代码，字符串 |
| name | companies.name | 证券简称（含 ST） |
| industry_name | companies.industry_name | 行业名（如"医药生物"） |
| close | market_data.close | 最新收盘价，元/股 |
| total_equity | financials.total_equity | 归母净资产，元（cross_rule 用） |
| pe_ttm | calculate_pe(ttm) | 见 §2 |
| pe_lyr | calculate_pe(lyr) | 见 §2 |
| pb | close/bvps | 见 §6 |
| ps_ttm | P1=None | P2 接入 revenue_TTM / total_mv 反算 |
| ev_ebitda | P1=None | P2 接入 |
| revenue_yoy | abstract 直出 | 单位 % |
| revenue_cagr3 | CAGR 反算 | 单位 %；含基期过小熔断 |
| net_profit_yoy | 直出 or 反算 | 单位 %；profit_basis=deducted 时反算 |
| roe | abstract 或兜底 | 单位 % |
| roa | abstract 或兜底 | 单位 % |
| gross_margin | abstract 直出 | 单位 %，毛利率 |
| net_margin | abstract 直出 | 单位 %，净利率 |
| total_mv | P1=None | 单位：元；P2 启 |
| trade_date | market_data.trade_date | 最新交易日 YYYY-MM-DD |
| report_date | financials.report_date | 最新财务报告期 |
| overall_grade | QualityAuditor | A/B/C/D，综合评级（Phase 3 后加入） |
| note | 本模块拼接 | 口径说明/失真原因，分号分隔 |

---

## 8. 兼容性 / 变更追踪

### 8.1 配置变更的向后兼容

- 新增配置项**必须**有默认值（代码侧 `dict.get(key, default)`）。
- 移除旧配置项：在代码开头打印 WARN 日志并告知用户迁移步骤，
  **不得**因配置缺失直接 Crash（除 DB 路径等硬依赖外）。

### 8.2 文档版本追踪

| 版本 | 日期 | 变更说明 |
|---|---|---|
| v1.0 | 2026-08-17 | 初始版，4 大口径确定（归母 / TTM / YoY+CAGR3 / 总市值） |

---

## 9. 法律声明

本校准说明作为 CompsAuto 输出可比公司分析数据的**唯一可审计依据**。
任何使用 CompsAuto 输出结果撰写的招股书/尽调报告/投资分析中，
若涉及口径纠纷，均以本文件 §1-§6 的描述为准。
若客户要求修改口径（如"一律用扣非"），应**首先修改本文件并同步更新 config**，
然后再改代码，禁止"先改代码再说、后补文档"的行为。
