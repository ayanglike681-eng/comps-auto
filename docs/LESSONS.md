# CompsAuto 问题与解决记录

> 本文档记录项目推进过程中遇到的真实问题与解决路径。
> 随着各 Phase 推进持续更新。

## 记录模板

```
### [Phase X] 问题简述
- 现象：
- 根因：
- 解决：
- 复发风险 / 防御：
```

---

### [Phase 1] （待填充）
数据源选型对比结论将写入此处：akshare vs tushare vs yfinance 的 A 股覆盖度。
参见 `docs/data_source_comparison.md`（Phase 1 完成后生成）。

### [Phase 1 已落地] akshare 数据源故障与绕开

#### 问题1：东财 push2.eastmoney.com 接口被代理挡死
- 现象：调用 `ak.stock_zh_a_spot_em()` 直接报连接超时 / 503
- 根因：本机网络代理对 `push2.eastmoney.com` 域名有拦截
- 解决：全量切到 sina 源 `ak.stock_zh_a_spot()` 获取 A 股最新行情；行业成分股走申万 `ak.index_component_sw(symbol="801150")`
- 复发风险：sina 不提供 PE/PB/总市值字段，必须由 metrics_engine 用 `close / eps` 反算
- 折中：在 P1 阶段接受这种反算（因为每股指标同样准确），后续 Phase 2 接入东财或同花顺补全 total_mv

#### 问题2：sina spot 偶发"Can not decode value starting with character '<'"
- 现象：`ak.stock_zh_a_spot()` 抛 `Can not decode value starting with character '<'`
- 根因：sina 偶尔返回 HTML 错误页而非 CSV
- 解决：失败日志写入 `cache/fetch_failures.log` 并继续，不阻塞整体流程
- 复发风险：可能在交易日开盘瞬间触发风控；防御：增加重试 1-2 次 + 指数退避

#### 问题3：financial_abstract 同一指标名跨"选项"分类重复
- 现象：`ak.stock_financial_abstract(symbol="000078")` 抛 `ValueError: Index contains duplicate entries, cannot reshape`
- 根因：abstract 同一指标（如"总资产报酬率"）在"盈利能力"和"营运能力"分类下都出现，`melt + pivot` 触发重复 index
- 解决：在 pivot 前执行 `df.drop_duplicates(subset=["指标"], keep="first")`
- 复发风险：akshare 后续版本如果改了表结构，可能需要改为 `keep="last"` 或合并取均值；防御：单元测试覆盖

#### 问题4：limit 切片未作用到 _last_components
- 现象：`comps_auto.py --industry=医药生物 --limit=3` 跑完发现 companies 表被写入 478 行
- 根因：`_resolve_target_codes` 只切片了 `codes_out`，没切片 `self._last_components`，导致 `_upsert_companies` 遍历完整 DataFrame
- 解决：limit 切片时直接 `df = df.head(limit).copy()`，保证 codes 和 components 同步
- 复发风险：未来扩展 limit 行为（如按市值排序）时需要同步更新

### [Phase 2 已落地] PE/PB 口径与负盈利处理

#### 问题1：PE_TTM 用"最近 4 期 eps 求和"导致重复计算
- 现象：000153 丰原药业 PE_TTM=9.01 vs PE_LYR=28.38，差距过大
- 根因：akshare `financial_abstract` 的 eps 是"年初至今累计"（Q1=1-3月、H1=1-6月、Q3=1-9月、annual=1-12月）。简单求最近 4 期会把 annual + Q3 + H1 + Q1 累加，重复计算
- 解决：TTM = 最近年报 + 最新一期 - 上年同期。如 2026Q1 的 TTM = annual_2025 + eps_2026Q1 - eps_2025Q1
- 复发风险：上年同期数据缺失时退化用最近年报作为 TTM，可能高估 PE；防御：标注 note="退化 LYR" 以便审计识别

#### 问题2：PE_LYR 误用 snapshot 里的 eps_latest
- 现象：000078 ST海王 close=1.67 但 PE_LYR=303.64（明显失真）
- 根因：snapshot 的 eps 是最新一期（季报 0.0055），不是年报。直接 `close/eps_latest` 算出错误 PE
- 解决：PE_LYR 必须调用 `_lyr_eps(code)` 取最新年报 eps
- 复发风险：未来如果在 snapshot 加 `eps_annual` 字段可能再次踩坑；防御：明确口径文档

#### 问题3：负盈利公司 PE 应置 None 并加 note
- 现象：亏损公司 PE 为负值，污染 Z-score 统计
- 解决：TTM eps / 年报 eps / 每股净资产为负时，PE/PB 置 None，note 列加"TTM eps 为负，PE 失真"
- 复发风险：审计层会因为 None 触发 _completeness 缺失率降级，可能导致 C 级过多；后续可调高 missing_ratio_downgrade 阈值

### [Phase 3 已落地] Z-score 在小样本下的行为

#### 问题1：metrics.index 是 RangeIndex 不是 code 列
- 现象：`_check_zscore` 里 `for code, zv in z.items()` 的 `code` 实际是 0/1/2，导致 audit 的 code 列错位
- 根因：z = (series - mean) / std 的 index 沿用 metrics 默认 RangeIndex
- 解决：改用 `for idx, zv in z.items()` + `metrics.loc[idx, "code"]` 取真实 code
- 复发风险：如果未来 metrics 的 index 重排（如 groupby+reset_index），`metrics.loc[idx, "code"]` 可能 KeyError；防御：在 QualityAuditor.run() 开头断言 "code" in metrics.columns

#### 问题2：跨指标规则依赖未提供的字段
- 现象：config 里的 `roe_negative_equity` 规则 condition=`roe > 0.15 and total_equity < 0`，但 metrics DataFrame 没有 total_equity 列
- 根因：metrics_engine 最初合并时丢掉了 snapshot 的 total_equity
- 解决：在 metrics 输出里保留 total_equity 列
- 复发风险：未来加新规则时若引用 metrics 未含字段，会静默失败；防御：在 _check_cross_metric 加白名单校验

#### 问题3：3 个样本下 Z-score 永远不触发
- 现象：limit=3 时 audit 只有 _completeness，没有 Z-score 异常
- 根因：3 个样本下 |z| 最大约 1.41，永远不超阈值 3.0
- 解决：限制 Z-score 至少需要 ≥5 个样本（实际生产 ≥20 更稳）；P1 测试用 limit=30 即可触发
- 复发风险：行业子样本极少（如某一行业仅 5 家公司）时仍会触发但意义弱；防御：未来加 `min_sample_size` 配置项

### [Phase 1 Part2 已落地] 口径对齐 + 公共接口重构

#### 问题1：CAGR 基数效应（50 万 → 5000 万 = 3 年 CAGR 4573%）
- 现象：南华生物 revenue_cagr3=27.57% 看起来正常，但同类小基数公司会跑出 4000+% 的 CAGR，污染 Z-score
- 根因：基期营收过小（如刚借壳上市的小公司基期 50 万元），3 年后涨到 5000 万，CAGR 算法 `(5000/50)^(1/3)-1 = 357%`，按 % 量纲即 35700%
- 解决：config 加 `cagr_base_threshold=1e6`（100 万元），基期绝对值小于该阈值时 CAGR 置 None
- 复发风险：阈值 100 万是经验值，可能误杀真实小型成长公司；防御：在审计 note 标注"基期过小熔断"，由人工复核

#### 问题2：DataFrame.eval 不支持 `is not None` 语法
- 现象：新加的跨指标规则 `gross_margin < net_margin and gross_margin is not None and net_margin is not None` 抛 `'IsNot' nodes are not implemented`
- 根因：pandas `DataFrame.eval` 基于 numexpr 引擎，不支持 Python 的 `is not None` 表达式
- 解决：改写为 `gross_margin < net_margin - 20 and abs(gross_margin) >= 0 and abs(net_margin) >= 0`
  - 用 `abs(x) >= 0` 等价 isnan 判定（NaN != NaN → NaN 的 abs 仍是 NaN → 不满足条件被过滤）
  - 加 -20 缓冲：避免毛利率 50% vs 净利率 51% 的正常差异被误报
- 复发风险：未来跨指标规则若想用更复杂的 isnan 判定，需要用 `metrics.query()` 或 mask 显式构造，不能依赖 eval
- 防御：在 _check_cross_metric 增加规则语法校验（todo）

#### 问题3：扣非净利润口径切换时 net_profit_yoy 直出值不正确
- 现象：config `profit_basis=deducted` 时，`revenue_yoy` 来自 abstract 直出的归母 YoY，但用户期望是扣非 YoY
- 根因：akshare abstract 直出的 `归属母公司净利润增长率` 是按归母净利润算的；切扣非口径时这个直出值不适用
- 解决：在 `_net_profit_yoy_with_basis` 里按 profit_basis 分支处理：
  - `profit_basis=net`：直接用 abstract 直出的 net_profit_yoy
  - `profit_basis=deducted`：用 `(latest_np_deducted - prev_np_deducted) / |prev_np_deducted| * 100` 自行反算；扣非缺失则退化用归母 YoY
- 复发风险：扣非反算时 prev 期扣非缺失会返回 None，触发 _completeness 降级，导致切换口径后整体评级偏 C；防御：在审计 note 标注"扣非 YoY 退化"，由人工识别

#### 问题4：PE_TTM 缺失时的 LYR 降级回填会污染 pe_ttm 列
- 现象：用户看 pe_ttm 列时无法区分"真实 TTM"vs"降级回填的 LYR"
- 根因：`_apply_pe_fallback` 直接用 `metrics.loc[mask, "pe_ttm"] = metrics.loc[mask, "pe_lyr"]`，列名不变
- 解决：在 `_val_note` 列追加 "（TTM 缺失，用 LYR 降级回填）"，用户可从 note 识别
- 复发风险：如果下游脚本（如 visualizer）只读 pe_ttm 不读 note，会误以为 TTM 数据完整
- 防御：未来考虑加 `pe_ttm_source` 列（值 = "ttm" / "lyr_fallback"），显式区分

#### 问题5：ROE/ROA 反算兜底的年化乘数不准（Q3 应为 4/3 而非 4）
- 现象：兜底反算 ROE 时，Q3（09-30，9 个月数据）年化乘数被设为 4（按 Q1 算），高估 ROE
- 根因：`_annualize_multiplier` 简化实现，所有 quarter 都按 4x 处理
- 解决：暂时保留该简化（仅兜底用，且 note 会通过"反算"标签让审计识别），后续 Phase 2 改为按报告期天数精确年化
- 复发风险：极少数 abstract 缺失 ROE 的公司会拿到高估的 ROE 反算值；防御：兜底反算的 ROE 与直出 ROE 用不同列名（todo：加 `roe_reverse` 列）

### [Phase 4 已落地] 数据源规模化 + 总市值反算 + 报告一键化

#### 问题1：科创板/创业板新股 sina financial_abstract 不返回数据
- 现象：149 家化学制药中，66 家（全是 688/301/300 开头的次新股）抛 `JSONDecodeError: Expecting value: line 1 column 1 (char 0)`，financials 表里 0 行
- 根因：sina `openapi.php` API 对 688 开头的科创板、301/300 开边的创业板新股不返回数据（可能是数据源覆盖周期问题）
- 解决：增加同花顺源兜底，`_fetch_one_financial` 改为两步：
  1. 先试 sina `stock_financial_abstract`（105 期，字段全，sina 原值是 float）
  2. sina 失败/为空则降级到 ths `stock_financial_abstract_ths`（33 期，字段够用，但数值是中文 "1.39亿"/"17.30%"）
- 副作用：ths 不返回 total_equity、total_assets、roa 三个字段，必须在 metrics_engine 反算兜底
- 复发风险：若 ths 也挂掉（罕见），则该股票 financials 为空 → D 级；防御：在 fetch_failures.log 监控 ths 失败率

#### 问题2：同花顺中文数值解析（"1.39亿"/"17.30%"/"False"）
- 现象：ths 源数值带中文单位（"1.39亿"/"7528.65万"）或百分比（"17.30%"）或无效值（"False"/"--"）
- 根因：ths 直接返回 HTML 表格的字符串，未做单位转换
- 解决：新增 `_parse_cn_value` 解析器：
  - "1.39亿" → 1.39e8
  - "7528.65万" → 75286500.0
  - "17.30%" → 17.30（保留 % 量纲，与 config.yaml 一致）
  - "False"/"--"/"nan"/"None"/"null" → None
- 复发风险：未来 akshare 升级 ths 接口可能改字段名或单位；防御：在 `_parse_ths_abstract` 加字段白名单校验

#### 问题3：total_mv 反算（东财源被代理挡死 + sina spot 无字段 + ths 无 total_equity）
- 现象：149 家公司 total_mv 全为 None
- 根因：三层数据源都不直接提供总市值：
  - 东财 `stock_zh_a_spot_em` 含 total_mv 字段，但被代理挡死
  - sina `stock_zh_a_spot` 只返回价格/成交量，不含市值
  - ths `stock_financial_abstract_ths` 不返回 total_equity 字段
- 解决：在 `_compute_total_mv` 实现两条反算路径（按优先级）：
  1. **路径 1**（首选，sina 源有 total_equity 时）：`total_shares = total_equity / bvps`
  2. **路径 2**（兜底，ths 源无 total_equity 时）：`total_shares = |net_profit / eps|`
     依据：eps = net_profit / total_shares（加权平均基本每股收益）
     所以反推 total_shares = net_profit / eps
  最终：`total_mv = total_shares × close`（万元）
- 边界处理：close ≤ 0 → None；bvps ≤ 0 且 net_profit/eps 不可用 → None
- 复发风险：
  - 路径 2 当 eps 接近 0 时（如 0.0073）反算的 total_shares 严重失真，PE 也会被放大
  - 防御：在 note 列标注"反算路径 2"，便于审计识别；后续 Phase 5 接入 total_mv 直出源

#### 问题4：ths eps 精度只有 4 位小数，对净利 < 1000 万的小公司失真
- 现象：301263 泰恩康 net_profit=372万 / eps=0.0073 → 反算 total_mv=20.24×372万/0.0073=10.3 亿
  → PE = 20.24 / 0.0073 = 2772 倍（实际该公司正常 PE 应在 30-50 倍）
- 根因：ths 只保留 4 位小数 eps（0.0073 是 0.0073 元/股），对净利几百万的小公司，eps 精度不足
- 解决（不修，作为已知限制）：
  - 不修：ths 是兜底源，原始数据就是 4 位精度，无法提升
  - 在审计层标 Z-score 异常（PE > 行业中位数 3σ），让用户复核
  - 在文档 METRICS_CALIBRATION.md 标注"ths 源 eps 精度限制"
- 复发风险：用户看到 PE > 1000 时应直接判断为反算误差，参考 PE_LYR 或 PB
- 防御：todo 在 note 显式标注"eps 精度受限，PE 反算可能失真"

#### 问题5：metrics DataFrame 选列时丢掉了 net_profit/eps
- 现象：加完 `_compute_total_mv` 后跑出来 total_mv 全是 None，但单测路径 2 算法 OK
- 根因：`align_metrics` 中 `metrics = snapshot[["code", "name", "close", "total_equity", "bvps"]].copy()` 只选了 5 列，net_profit 和 eps 没选 → _compute_total_mv 拿不到 → 路径 2 失效 → 全 None
- 解决：选列时加上 `net_profit, eps`
- 复发风险：未来加新反算字段时容易再次踩坑；防御：snapshot 与 metrics 之间选列时建立"白名单 + 自动校验"

### [Phase 4] （待填充）
气泡图市值量级差异过大（如银行 vs 创业板）的对数缩放选择。

### [Phase 5] （待填充）
openpyxl 多 sheet 格式化的坑、PDF 中文字体处理。

---
