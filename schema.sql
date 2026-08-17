-- ============================================================
-- CompsAuto 数据库 Schema —— SQLite
-- 三张核心表：companies / financials / market_data
-- 设计原则：增量可更新、字段对齐投行口径、可溯源
-- ============================================================

PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;        -- 提升并发写入性能
PRAGMA synchronous = NORMAL;

-- ------------------------------------------------------------
-- 表1：companies —— 公司主数据
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS companies (
    code            TEXT PRIMARY KEY,            -- 证券代码（如 600519）
    name            TEXT NOT NULL,
    short_name      TEXT,
    industry_code   TEXT,                        -- 行业代码（申万/中信）
    industry_name   TEXT,
    list_date       TEXT,                        -- 上市日期 YYYY-MM-DD
    list_board      TEXT,                        -- 板块：主板/创业板/科创板/北交所
    is_delisted     INTEGER DEFAULT 0,           -- 是否退市 0/1
    total_shares    REAL,                        -- 总股本（万股）
    source          TEXT DEFAULT 'akshare',      -- 数据来源（溯源）
    created_at      TEXT DEFAULT (datetime('now','localtime')),
    updated_at      TEXT DEFAULT (datetime('now','localtime'))
);

CREATE INDEX IF NOT EXISTS idx_companies_industry ON companies(industry_code);


-- ------------------------------------------------------------
-- 表2：financials —— 财务数据（多期）
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS financials (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    code            TEXT NOT NULL,
    report_date     TEXT NOT NULL,               -- 报告期 YYYY-MM-DD（如 2025-09-30）
    report_type     TEXT NOT NULL,               -- annual/quarter/interim
    -- 利润表
    revenue                     REAL,            -- 营业收入
    revenue_yoy                REAL,            -- 营收同比
    net_profit                  REAL,            -- 归母净利润
    net_profit_deducted        REAL,            -- 扣非净利润
    net_profit_yoy             REAL,            -- 净利同比
    gross_profit               REAL,            -- 毛利
    ebit                        REAL,
    ebitda                      REAL,
    -- 资产负债表
    total_assets                REAL,
    total_liabilities           REAL,
    total_equity                REAL,            -- 归母股东权益
    operating_cost             REAL,            -- 营业成本（反算毛利用）
    goodwill                   REAL,
    -- 现金流
    operating_cash_flow         REAL,
    -- 每股指标（供 metrics 反算 PE/PB）
    eps                         REAL,            -- 基本每股收益
    bvps                        REAL,            -- 每股净资产
    -- 财务比率（直出指标，供 metrics 直接用）
    roe                         REAL,            -- 净资产收益率（%）
    roa                         REAL,            -- 总资产报酬率（%）
    gross_margin               REAL,            -- 毛利率（%）
    net_margin                 REAL,            -- 销售净利率（%）
    -- 元信息
    source      TEXT DEFAULT 'akshare',
    fetched_at  TEXT DEFAULT (datetime('now','localtime')),
    UNIQUE(code, report_date, report_type),
    FOREIGN KEY (code) REFERENCES companies(code)
);

CREATE INDEX IF NOT EXISTS idx_fin_code_date ON financials(code, report_date);
CREATE INDEX IF NOT EXISTS idx_fin_report_type ON financials(report_type);


-- ------------------------------------------------------------
-- 表3：market_data —— 市值/股价（时序）
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS market_data (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    code            TEXT NOT NULL,
    trade_date      TEXT NOT NULL,                -- 交易日 YYYY-MM-DD
    close           REAL,                         -- 收盘价
    total_mv        REAL,                         -- 总市值（万元）
    circ_mv         REAL,                         -- 流通市值（万元）
    pe_ttm         REAL,                          -- PE(TTM)
    pe_lyr         REAL,                          -- PE(LYR)
    pb             REAL,                          -- PB
    ps_ttm         REAL,                          -- PS(TTM)
    turnover       REAL,                          -- 换手率
    source         TEXT DEFAULT 'akshare',
    fetched_at     TEXT DEFAULT (datetime('now','localtime')),
    UNIQUE(code, trade_date),
    FOREIGN KEY (code) REFERENCES companies(code)
);

CREATE INDEX IF NOT EXISTS idx_md_code_date ON market_data(code, trade_date);
CREATE INDEX IF NOT EXISTS idx_md_trade_date ON market_data(trade_date);


-- ------------------------------------------------------------
-- 视图：可比公司最新快照（投行常用查询）
-- ------------------------------------------------------------
CREATE VIEW IF NOT EXISTS v_latest_snapshot AS
SELECT
    c.code, c.name, c.industry_name, c.list_board,
    md.trade_date, md.close, md.total_mv, md.pe_ttm, md.pe_lyr, md.pb, md.ps_ttm,
    f.revenue, f.revenue_yoy, f.net_profit, f.net_profit_deducted, f.total_equity, f.report_date
FROM companies c
LEFT JOIN market_data md
       ON md.code = c.code
      AND md.trade_date = (SELECT MAX(trade_date) FROM market_data WHERE code = c.code)
LEFT JOIN financials f
       ON f.code = c.code
      AND f.id = (SELECT MAX(id) FROM financials WHERE code = c.code);
