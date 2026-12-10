# CHANGELOG.md

All notable changes to this project will be documented in this file.

## [Unreleased]
### Fixed
- CTA 汇总若明示沿用前次合格价格，历史和免费原件导入将当日收盘保留为空。
- L02 保留同一 SEC 申报的多类别股数，旧 DuckDB 事务升级，沿用原 Parquet 字段。
- **对齐 S01 V01 选股口径**。只选正 E/P，分数相同时按稳定发行人 ID 排序。
- 定时晚档按最近已到点的 UTC 时隙定位业务日期，避免 Actions 迟到至纽约开盘后误选新交易日。
- SEC 日索引从 2026-12-07 起请求 JSON 日档，历史日期继续使用原 `.idx`。两种格式均按原始字节留痕。
- GitHub Actions 在纽约前瞻窗口内安排多次定时尝试。定时任务超窗时记录跳过并停止发起请求，手动采集超窗和真实采集失败继续报错。
- **修复采集重跑与入库时点**。解析失败的缓存触发重新抓取。前瞻入库按同源同日的原件 SHA-256 绑定实际接收记录，采用接收与源发布时间较晚者，并拒绝覆盖同键异版本。
- **修复 CTA EODSUM 真实文件首行时间戳横幅解析失败**：`src/qis/data/collector/parsers.py` 的 `_parse_cta_csv` 现支持跳过 NYSE CTA EODSUM 文件首行单列时间戳横幅（并将其记入 `notes` 审计字段），同步在 `tests/test_daily_collector.py` 增加回归测试。

### Added
- 新增历史 CTA 场所成交额窗口核查，校验完整归档哈希并输出逐股逐日价格、沿用前收日期和输入缺口。
- V00 预检按可见有效拆股换算逐类股数，逐源输入齐备时汇总发行人样本市值，有缺类时输出缺项。
- 支持从原始 SEC XBRL 类别上下文导入已核验的封面股数，并用 Moog 历史文件核查时点与 V00 覆盖。
- **V00 月末输入覆盖检查**。只读核对当前 L02 库可见的股份类别、封存前收盘价和收盘时已知的逐类股本，单独报告正式基准仍需的证据。
- **S01 实验凭证与复跑校验**。`--evidence-json` 绑定输入和报告的 SHA-256，`--verify-evidence` 独立重算并验证原件。
- **前瞻与晚档两阶段采集**。`--phase forward` 验证纽约交易日与盘后窗口，`--phase late` 补抓带明确日期的 SEC 日索引和 CTA。定时工作流单独归档各阶段的原件与 manifest。
- **SEC / CTA 公开数据样本链路**：版本化取数表单、原始缓存与来源校验、SEC PIT 财报归一、CTA 封存前场所价、覆盖 CSV 和 DuckDB 单事务入库。策略财报截点与行情封存时间独立配置。
- **S01 质量与技术过滤对照实验**：
  - `scripts/run_experiment.py --compare-filters configs/s01_filter_comparison.yaml` 复用 PIT 与未复权账本，在同一批正 E/P 候选和成本档比较纯价值、质量过滤、技术过滤、两项均启用四组。被否决的席位保留现金。
  - 质量过滤需要与净利润同期、以美元计量的发行人级 `operating_cash_flow_ttm`。技术过滤需要完整的 20 个交易日收盘，按截点已知拆股换算后与均线比较。缺数单独标记。
  - `--output-json` 记录每次调仓的候选、分项依据、各组入选名单及各成本档的净值、区间收益、最大回撤和累计双边换手。
- **T4-02 日历公共接口补齐**：导出 `MarketDayInfo` 与交易日、交收日、收盘时间及除息日纯函数，补充 T+1 切换、跨年、DST 与 2027 年观察日测试。
- **免费前瞻采集器 → L02 DuckDB 入库适配器**：
  - 新增 `src/qis/data/adapters/us_free_raw.py`（`IngestSummary`、`ingest_free_raw_day`）：解析 `sec_company_tickers_exchange`、`nasdaq_listed`、`nasdaq_otherlisted`（含 ISO MIC 映射与 `Test Issue`/`ETF`/`NextShares` 识别）及真实 NYSE `cta_eodsum`（兼容首行时间戳横幅、优先 Consolidated、空白价严格保留 `None` 不填 0），按 SEC CIK 自动建立三层身份并从 `ingest_manifest.parquet` 精确提取 `available_at`/`ingested_at`。
  - 新增跨平台入库 CLI `scripts/ingest_raw_to_l02.py`（支持 `--trade-date`、`--db-path` 与可选 `--export-parquet-dir`）。
  - 新增 `tests/test_us_free_adapter.py` 5 组离线联调测试（覆盖 `GOOG`/`GOOGL` 双类别股三层去重联调、ETF/测试股处理、CTA 横幅与空白价校验、幂等重入库与 CLI 端到端测试，全量 `55 passed`）。
- **T4-07 端到端实验编排器、跨平台 CLI 与 80 股受限样本压测**：
  - 在 `src/qis/backtest/engine.py` 新增 `UnadjustedLedgerEngine.run_multi_period(...)`，与 `run(...)` 共享同一套账本推进与恒等式校验循环，支持跨月 `T -> T+1` 调仓。
  - 新增 `src/qis/backtest/runner.py`（`ExperimentReport`、`run_s01_experiment`），自动编排 L01/L02/L03/L06 全链路并批量跑完 `0/10/25/50 bps` 敏感性档位。
  - 完善跨平台 CLI `scripts/run_experiment.py`（支持 `--source golden|parquet|duckdb` 与 `--output-json` 确定性摘要导出）。
  - 新增 `tests/test_stress_e2e.py`：80 发行人 / 88 证券 / 95 上市记录 3 个月跨月调仓压测（覆盖双类别股、盘后前瞻陷阱、跨月未到账分红、拆股、零佣金并购与停牌）、Parquet 逐位一致重放及 CLI 端到端测试（全量 `49 passed, 0 xfailed`）。
- **T4-06 L03 S01 E/P 因子与 L06 V00/V01 未复权账本回测引擎**：
  - 新增 `src/qis/universe/builder.py`（`ThreeTierUniverseBuilder`）：实现 `listing_id` → `security_id` → `issuer_id` 三层身份去重、普通股过滤与确定性审计输出。
  - 新增 `src/qis/factors/s01_ep.py`（`S01EpFactorEngine`）：严格 PIT 计算 `TTM Net Income / (Shares * Close_raw)`，缺失字段或非正市值诚实标记 `missing_data` / `unratable`。
  - 新增 `src/qis/strategies/s01_value/targets.py`（`S01TargetGenerator`）：同时支持 `v01_ep` 选股与 `v00_equal_weight` 基准，按 `1 / top_n` 权重与 `T` 收盘价冻结目标股数。
  - 新增 `src/qis/backtest/engine.py`（`UnadjustedLedgerEngine`）：完整实现开盘前强制换股并购/拆股、分红支付日结算、除息日应收确认、开盘先卖后买与可用现金隔离缩减、以及逐日高精度 `Decimal` 恒等式对账校验（`reconciliation_diff <= 1e-8`）。
  - 全面接入 `tests/test_golden_ledger.py` 并移除全部 `xfail` 标记，**§6.12 黄金回归测试 5/5 全部通过**（`0/10/25/50 bps` 净值与 10 bp 期末净值 `1.00230860` 零误差）；新增 `tests/test_backtest_engine.py` 单元测试（全量 `46 passed, 0 xfailed`）。
- **T4-03 L02 DuckDB + Parquet 物理存储与严格 PIT 查询层**：
  - 新增 `src/qis/data/store.py`（`DuckDBPitStore`）：支持 `:memory:` 与文件持久化建库、7 张核心表类型化幂等 upsert、日历表填充，以及按主键确定性排序的 Parquet 快照导出/导入（`export_parquet` / `import_parquet`）。
  - 新增 `src/qis/data/snapshot.py`（`DuckDBDataSnapshot`）：完整实现 `DataSnapshot` Protocol，强制拒绝 naive datetime、严格执行 `available_at <= min(as_of_et, sealed_at_et)` 双时钟截点、仅返回 `unadjusted` 日线并保留高精 `Decimal`，同时支持 SCD2 + `revision_id` 修订版本裁决。
  - 新增 `src/qis/data/adapters/golden_fixture.py`（`load_golden_fixture_into_store`）加载 §6.12 黄金夹具，并接入 `tests/test_golden_ledger.py`（移除 `test_t1_non_settlement_day_ex_dividend` 的 `xfail`，正式打绿首条黄金验收用例）。
  - 新增 `tests/test_pit_store.py` 覆盖 PIT 前瞻陷阱拦截、`sealed_at_et` 封存截点、MRO 退市生效期边界、修订覆盖与 Parquet 往返确定性测试。
- **T4-02 L01 美股交易日历与 T+1 交收日历模块**：
  - 新增 `src/qis/calendar/us_calendar.py`（纯 Python 实现，零新增重依赖）：提供冻结 Pydantic v2 模型 `CalendarDayRecord`、`USMarketCalendar`（完整满足 `MarketCalendarProtocol`，覆盖 NYSE/Nasdaq 法定休市日、历史临时休市、哥伦布日/退伍军人节银行非交收日、13:00 ET 提前收市、`ex_dividend_date`、`month_end_trading_day` 等）及 DuckDB `calendar_market_settlement` 幂等写入函数 `populate_calendar_table`。
  - 更新 `src/qis/calendar/__init__.py` 导出 L01 公共接口，并将 `tests/test_golden_ledger.py` 中的 `_require_l01_calendar()` 接入 `USMarketCalendar`。
  - 新增 `tests/test_calendar.py` 全面验证 §6.12 黄金日历断言、DST 切换、跨年/历史休市边界与 DuckDB 幂等落库。
- **T4-05 免费前瞻自动采集器 MVP（`feat/xzh-daily-collector`）**：
  - 新增 `src/qis/data/collector/`（`config.py`、`manifest.py`、`parsers.py`、`runner.py`）：支持 Nasdaq Trader（`nasdaqlisted.txt`、`otherlisted.txt`）、SEC EDGAR（`master.idx` 与 `company_tickers_exchange.json`，强制校验合规 `SEC_USER_AGENT` 并按源限速）、FINRA CNMS（`CNMSshvol`）与 CTA EODSUM 四类免费数据源。
  - 原样原子落盘至 `data/raw/source=<name>/date=<YYYY-MM-DD>/`，并不可变追加写入 `data/curated/ingest_manifest.parquet`（完整包含 11 项审计字段，支持 20:00 ET 截点判定与幂等重跑）。
  - 完善 `configs/collector_us_free.yaml`（`collector_us_free_v0.2`）与跨平台 CLI `scripts/collect_daily.py`（支持 `--trade-date`、`--sources`、`--force`、`--dry-run`、`--env-file`）。
  - 新增 `.github/workflows/collect_daily.yml`（美东交易日 18:15 EST / 19:15 EDT 自动采集并保留 90 天 Artifacts）与确定性离线测试套件 `tests/test_daily_collector.py`。
- **All-in-GitHub 文档与进度管理迁移（`docs/xzh-all-in-github-progress`）**：
  - 新增 [`docs/PROGRESS.md`](docs/PROGRESS.md)（Stage 4 任务清单、当前状态、待确认事项与倒序迭代流水）与 [`docs/COLLAB_GUIDE.md`](docs/COLLAB_GUIDE.md)（双人协作分支/PR/环境规范与单平台文档铁律）。
  - 在 `DECISIONS.md` 新增 `ADR-004` 记录 All-in-GitHub 单平台文档闭环决策。

### Changed
- 更新 `AGENTS.md` 第 8 节：将默认提交流程切换为「推送特性分支 → `gh pr create` 提交 PR → `gh pr checks --watch` 等待 CI 全绿 → `gh pr merge` 合并」。
- 更新 `AGENTS.md` 与 `README.md`：移除日常同步更新 Google Drive《QIS项目进度日志》的要求，改为在 PR 内原子更新 `docs/PROGRESS.md` 与 `CHANGELOG.md`。

### Historical (Pre-All-in-GitHub)
- **T4-04b L02 DuckDB DDL 与核心工程契约冻结（`feat/xzh-contracts-ddl`）**：
  - 新增 `src/qis/data/schema.sql`（L02 7 张核心表幂等 DDL：`dim_issuer`、`dim_security`、`dim_listing`、`calendar_market_settlement`、`fact_daily_bar_raw`、`fact_fundamental_pit`、`fact_corporate_action`，统一使用 `TIMESTAMPTZ` 与高精 `DECIMAL`）及 `src/qis/data/schema.py`（`apply_schema()`），并更新 `scripts/init_db.py` 调用 `apply_schema()`。
  - 新增冻结 Pydantic v2 数据模型与 `Protocol` 契约：`src/qis/data/contracts.py`（含 `MarketCalendarProtocol` 与 `DataSnapshot`）、`src/qis/universe/contracts.py`（`UniverseAuditRecord` / `UniverseBuilder`）、`src/qis/factors/contracts.py`（`FactorScoreRecord` / `FactorEngine`）、`src/qis/strategies/s01_value/contracts.py`（`TargetPosition` / `TargetGenerator`）、`src/qis/backtest/contracts.py`（`BacktestConfig` / `DailyLedgerSnapshot` / `LedgerBacktestEngine` 等）。
  - 新增 `tests/test_schema_and_contracts.py` 验证 DuckDB 建表幂等性、7 表主键/列完整性、黄金夹具与契约模型对齐以及 YAML 配置反序列化；同步将 `tests/test_golden_ledger.py` 绑定至真实契约类型签名（保持 `xfail`）。
- **T4-04 黄金回归测试夹具与验收契约（`test/xzh-golden-fixtures`）**：
  - 在 `tests/fixtures/golden_2024_10_11/` 新增 `entities.json`、`fundamentals_pit.json`、`daily_bars_raw.json`、`corporate_actions.json`、`expected_outputs.json`（覆盖 2024-10-31 至 2024-11-29 `AAPL & MRO -> COP` 样例）。
  - 完善 `configs/s01_v01_baseline.yaml` 与 `configs/s01_v00_benchmark.yaml` 冻结实验参数（`top_n: 30`、`cost_bps: 10`、`sensitivity_bps: [0, 10, 25, 50]` 等）。
  - 新增 `tests/test_golden_fixtures.py`（夹具结构、PIT 截点与高精度 `Decimal` 独立复算验证）及 `tests/test_golden_ledger.py`（端到端 5 项验收契约骨架，暂标 `xfail`）。

### Changed
- 精简 `.github/workflows/ci.yml`：移除 `macos-latest` 与 `windows-latest` 矩阵，CI 统一收敛为单环境 `ubuntu-latest`（协作者环境均为 macOS / Windows WSL Linux 类 Unix 环境），同时保留 `tzdata` 与 `.gitattributes` LF 规范。

## [v0.1.0-init] - 2026-12-01
### Added
- **T4-01 仓库骨架搭建**：
  - 初始化 `pyproject.toml`（Python `>=3.12`，`src/` 布局，核心依赖 `duckdb`、`pyarrow`、`polars`、`pydantic>=2`、`pyyaml`、`httpx`、`tzdata`，开发依赖 `pytest`、`ruff`、`mypy`、`pre-commit`）。
  - 创建 `src/qis/` 分层包骨架：`calendar`、`data`（含 `adapters`）、`universe`、`factors`、`strategies`（含 `s01_value`）、`backtest`。
  - 创建占位配置文件 `configs/s01_v00_benchmark.yaml`、`configs/s01_v01_baseline.yaml`、`configs/collector_us_free.yaml`。
  - 创建纯 Python 跨平台占位入口脚本 `scripts/init_db.py`、`scripts/collect_daily.py`、`scripts/run_experiment.py`。
  - 创建 `tests/test_smoke.py`（包导入与 `ZoneInfo("America/New_York")` 跨平台时区冒烟测试）及黄金夹具占位目录 `tests/fixtures/golden_2024_10_11/.gitkeep`。
  - 创建跨平台 Git 规范文件 `.gitattributes`（强制 LF）、`.gitignore` 与 `.env.example`。
  - 创建治理与协作文档 `AGENTS.md`、`README.md`、`DECISIONS.md`、`CHANGELOG.md`。
  - 配置跨平台 GitHub Actions CI（`.github/workflows/ci.yml`），覆盖 `ubuntu-latest`、`windows-latest`、`macos-latest`。
