# QIS 项目进度清单（PROGRESS）

> 本文档为 QIS 仓库唯一日常进度数据源（All-in-GitHub）。每次完成任务或提交 PR 前，请勾选已完成项 `[x]` 并在「迭代流水」顶部追加一行。

## 当前状态
`最后更新：2026-12-02` | `当前阶段：Stage 4 MVP（共享数据与回测最小实现）` | `月度数据预算：$0/月` | `实盘准入策略：0/8`

## Stage 4 任务清单
- [x] `T4-01` (@xzh) GitHub 私有仓库骨架、跨平台规范与 `ubuntu-latest` 单环境 CI
- [x] `T4-04` (@xzh) §6.12 黄金回归夹具（AAPL & MRO→COP）与验收测试骨架
- [x] `T4-04b` (@xzh) L02 7 张核心表 DuckDB DDL（`schema.sql`）、Pydantic 模型与 L03/L06 Protocol 接口契约
- [x] `T4-05` (@xzh) 免费前瞻自动采集器 MVP 与 `ingest_manifest.parquet`
- [x] `T4-02` (@xzh) L01 美股交易日历与 T+1 交收日历模块（`src/qis/calendar/`）
- [x] `T4-03` (@xzh) L02 DuckDB + Parquet 物理存储与严格 PIT 查询层（`src/qis/data/`）
- [x] `T4-06` (@xzh) L03 S01 E/P 因子 + L06 V00/V01 账本回测引擎（全部 5 条 §6.12 黄金回归测试打绿）
- [ ] `T4-07` (@xzh & @lqy · 联合收口) 50–100 只受限样本端到端压测与阶段 4 结项评审（决定是否解锁阶段 5 Sharadar 采购）

## 待确认 / 外部事项
- `lqy` 加入仓库并跑通 WSL 原生目录 `uv sync && uv run pytest`；
- 两人各自本地 `.env` 配置合规 `SEC_USER_AGENT`；
- 确认阶段 4 采集器长期归档存储（先用 GitHub Actions Artifacts 90 天验收，后续按需接对象存储）。

## 迭代流水
- `2026-12-02` | `@xzh` | 完成 `T4-06` L03 三层去重股票池 + S01 E/P 因子 + V00/V01 目标生成 + L06 未复权账本回测引擎，**全部 5 条 §6.12 黄金回归测试打绿**（46 passed, 0 xfailed，10 bp 期末净值 `1.00230860`，差额 `0`）
- `2026-12-02` | `@xzh` | 完成 `T4-03` L02 DuckDB + Parquet 物理存储与严格 PIT 查询层（`store.py`、`snapshot.py`、`golden_fixture.py` 与 `tests/test_pit_store.py`），并打绿黄金回归测试首条用例 `test_t1_non_settlement_day_ex_dividend`
- `2026-12-02` | `@xzh` | 完成 `T4-02` L01 美股交易日历与 T+1 交收日历模块（`src/qis/calendar/us_calendar.py`、`populate_calendar_table`、接入黄金测试日历依赖与 `tests/test_calendar.py`），本地三项校验全绿
- `2026-12-02` | `@xzh` | 更新 `AGENTS.md` 默认提交流程为「推送特性分支 → `gh pr create` → `gh pr checks --watch` → `gh pr merge`」
- `2026-12-02` | `@xzh` | 完成 `T4-05` 免费前瞻自动采集器 MVP（`src/qis/data/collector/`、`scripts/collect_daily.py`、`ingest_manifest.parquet` 与定时采集工作流）并通过全量校验
- `2026-12-02` | `@xzh` | 切至 All-in-GitHub 文档与进度管理，建立 `docs/PROGRESS.md` 与 `docs/COLLAB_GUIDE.md`
- `2026-12-02` | `@xzh` | 合入 `T4-04b`（L02 7 张表 DDL + L03/L06 Protocol 契约冻结），启动 `T4-05` 免费前瞻采集器
- `2026-12-01` | `@xzh` | 合入 `T4-04`（§6.12 黄金夹具、YAML 配置与回归断言骨架）
- `2026-12-01` | `@xzh` | 完成 `T4-01` 初始化建仓并将 CI 收敛为 `ubuntu-latest`
