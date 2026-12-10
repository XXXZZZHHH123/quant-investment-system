# QIS 项目进度清单（PROGRESS）

> 本文档为 QIS 仓库唯一日常进度数据源（All-in-GitHub）。每次完成任务或提交 PR 前，请勾选已完成项 `[x]` 并在「迭代流水」顶部追加一行。

## 当前状态
`最后更新：2026-12-10` | `当前阶段：Stage 4 MVP（共享数据与回测最小实现）` | `月度数据预算：$0/月` | `实盘准入策略：0/8`

## Stage 4 任务清单
- [x] `T4-01` (@xzh) GitHub 私有仓库骨架、跨平台规范与 `ubuntu-latest` 单环境 CI
- [x] `T4-04` (@xzh) §6.12 黄金回归夹具（AAPL & MRO→COP）与验收测试骨架
- [x] `T4-04b` (@xzh) L02 7 张核心表 DuckDB DDL（`schema.sql`）、Pydantic 模型与 L03/L06 Protocol 接口契约
- [x] `T4-05` (@xzh) 免费前瞻自动采集器 MVP 与 `ingest_manifest.parquet`
- [x] `T4-02` (@xzh) L01 美股交易日历与 T+1 交收日历模块（`src/qis/calendar/`）
- [x] `T4-03` (@xzh) L02 DuckDB + Parquet 物理存储与严格 PIT 查询层（`src/qis/data/`）
- [x] `T4-06` (@xzh) L03 S01 E/P 因子 + L06 V00/V01 账本回测引擎（全部 5 条 §6.12 黄金回归测试打绿）
- [x] `T4-07` (@xzh) 端到端实验 CLI、多月调仓与 80 股 3 个月受限样本压测套件（待完成前瞻采集器 5 日运行验收与阶段 4 结项评审）

## 待确认 / 外部事项
- 正式 V00 待核验历史母池、股份类别与企业行动覆盖、同截面价格和代表股的 20 日同口径成交额。L02 支持同份申报内多类别留存，`scripts/check_v00_inputs.py` 可逐类查缺并输出可见类别的样本市值。
- 累计连续 5 个纽约交易日的前瞻采集证据。逐源核对采集窗口、迟到原件和次日复核，同一交易日的多次触发合并核对，超窗跳过与手动补抓单列。
- `lqy` 加入仓库并跑通 WSL 原生目录 `uv sync && uv run pytest`；
- 两人各自本地 `.env` 配置合规 `SEC_USER_AGENT`；
- 确认阶段 4 采集器长期归档存储（先用 GitHub Actions Artifacts 90 天验收，后续按需接对象存储）与阶段 4 结项评审（决定是否解锁阶段 5 Sharadar 采购）。

## 迭代流水
- `2026-12-10` | `@lqy` | 补抓 Moog 月末窗口缺的 5 份免费 CTA 整档，20/20 原件 SHA-256 校验通过。MOG.A 的 NYSE 汇总成交额研究代理完整，日均约 857 万美元。MOG.B 有 5 日完整、14 日沿用前收、1 日缺 NYSE 汇总。取得目标日公开名录转存并与 CTA 对账，仍待取得正式历史主表与常规时段逐笔证据。
- `2026-12-10` | `@lqy` | V00 月末预检新增拆股换算与发行人市值汇总，任一可见类别缺少有效输入时保留空值。按历史报文时间代理，XOM 和 CVX 可计算受限样本市值。核实 Moog B 的 CTA 报价沿用 10 月 25 日前收并修正两个导入口，Moog 样本市值继续保留缺口。
- `2026-12-10` | `@lqy` | 对齐 S01 预检分支与主干。L02 按类别保留同一 SEC 申报股数，兼容旧 DuckDB 和 Parquet。用 Moog 原件确认 MOG.A 与 MOG.B 两类股数在历史可用时点由 0 条变为 2 条。隔离库的 2024-10-31 覆盖报告有 4 个可见类别，XOM/CVX 的输入齐备。Moog 两类 CTA 原件晚于纽约 20:00 封存，保留价格缺口。
- `2026-12-10` | `@lqy` | 12 月 8 日晚档定时延迟到次日美东 11:46，旧逻辑选错业务日期并在请求前退出。定时晚档以最后一个已到点的时隙定位日期，显式日期补抓单列。SEC 官方目录自 12 月 7 日发布 JSON 日索引，采集按业务日期切换格式，旧原件仍可读取。
- `2026-12-09` | `@lqy` | 12 月 8 日前瞻任务延迟至次日美东 02:33 启动，超窗后在发出请求前退出，当日前瞻记录保留缺口。GitHub Actions 增加美东窗口内的备用触发，超窗定时尝试明确标记为跳过。Windows 试跑和 Actions 手动补抓均取得 CTA 晚档，SEC 日索引均返回 403，Windows 试验任务已停用。Stage 4 连续五日验收待累计。
- `2026-12-08` | `@lqy` | 将 S01 四组对照、受限真实数据、实验凭证和正 E/P 排序接入采集上线后的主干基线。新增 V00 月末覆盖检查。XOM/CVX 样本的 2024-10-31 截面有 2 个可见类别通过收盘价和股数核查，正式 V00 因母池和股份类别完整性等证据缺失仍被阻断。全量 84 项测试通过。
- `2026-12-08` | `@lqy` | 拆分前瞻采集与 SEC/CTA 晚档补抓，加入纽约交易日和触发窗口检查。前瞻入库按原件散列核对实际接收记录，以接收与发布时间较晚者限制可用时点。12 月 4 日真实晚档导入后，美东 20:00 可见 0 条行情，23:30 可见 7,201 条。Stage 4 连续五日验收继续按实际证据累计。
- `2026-12-03` | `@lqy` | 接入 SEC 财报与 CTA 历史场所行情的小样本取数、覆盖表和 DuckDB 事务入库。XOM/CVX 的 44 条日线及 6 项月末财报输入齐备，已完成真实数据的四组冒烟回测。企业行动仍由表单人工维护。
- `2026-12-03` | `@lqy` | 新增 S01 质量与技术过滤四组对照。用合成的现金流和行情前导窗口验证 PIT、拆股归一、否决留现金，以及同成本账本和审计输出。完整历史评估仍需补齐 PIT 基本面和行情覆盖。
- `2026-12-03` | `@lqy` | 补齐 `T4-02` 公共纯函数接口与 T+1 切换、跨年及 2027 年观察日测试。
- `2026-12-02` | `@xzh` | 新增免费采集器原始文件 → L02 DuckDB 入库适配器（`src/qis/data/adapters/us_free_raw.py`、`scripts/ingest_raw_to_l02.py` 与 `tests/test_us_free_adapter.py`），支持 SEC CIK 双类别股归并、真实 CTA EODSUM 横幅/空白价诚实解析与 `ingest_manifest.parquet` 时间戳对齐（55 passed）
- `2026-12-02` | `@xzh` | 修复 `cta_eodsum` 解析器兼容 NYSE CTA 真实文件首行单列时间戳横幅（`Tue Dec 01 ... prod`），并在 `tests/test_daily_collector.py` 补充回归测试
- `2026-12-02` | `@xzh` | 完成 `T4-07` 端到端实验管道与压测：`UnadjustedLedgerEngine.run_multi_period`、`src/qis/backtest/runner.py`、`scripts/run_experiment.py` 跨平台 CLI 与 `tests/test_stress_e2e.py`（80 发行人 3 个月 V00/V01 4 档成本压测 + Parquet 逐位一致重放，49 passed）
- `2026-12-02` | `@xzh` | 完成 `T4-06` L03 三层去重股票池 + S01 E/P 因子 + V00/V01 目标生成 + L06 未复权账本回测引擎，**全部 5 条 §6.12 黄金回归测试打绿**（46 passed, 0 xfailed，10 bp 期末净值 `1.00230860`，差额 `0`）
- `2026-12-02` | `@xzh` | 完成 `T4-03` L02 DuckDB + Parquet 物理存储与严格 PIT 查询层（`store.py`、`snapshot.py`、`golden_fixture.py` 与 `tests/test_pit_store.py`），并打绿黄金回归测试首条用例 `test_t1_non_settlement_day_ex_dividend`
- `2026-12-02` | `@xzh` | 完成 `T4-02` L01 美股交易日历与 T+1 交收日历模块（`src/qis/calendar/us_calendar.py`、`populate_calendar_table`、接入黄金测试日历依赖与 `tests/test_calendar.py`），本地三项校验全绿
- `2026-12-02` | `@xzh` | 更新 `AGENTS.md` 默认提交流程为「推送特性分支 → `gh pr create` → `gh pr checks --watch` → `gh pr merge`」
- `2026-12-02` | `@xzh` | 完成 `T4-05` 免费前瞻自动采集器 MVP（`src/qis/data/collector/`、`scripts/collect_daily.py`、`ingest_manifest.parquet` 与定时采集工作流）并通过全量校验
- `2026-12-02` | `@xzh` | 切至 All-in-GitHub 文档与进度管理，建立 `docs/PROGRESS.md` 与 `docs/COLLAB_GUIDE.md`
- `2026-12-02` | `@xzh` | 合入 `T4-04b`（L02 7 张表 DDL + L03/L06 Protocol 契约冻结），启动 `T4-05` 免费前瞻采集器
- `2026-12-01` | `@xzh` | 合入 `T4-04`（§6.12 黄金夹具、YAML 配置与回归断言骨架）
- `2026-12-01` | `@xzh` | 完成 `T4-01` 初始化建仓并将 CI 收敛为 `ubuntu-latest`
