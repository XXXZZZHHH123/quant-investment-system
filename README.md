# Quant Investment System (QIS) — Stage 4 MVP

Quant Investment System（QIS）第四阶段最小可验证工程（Stage 4 MVP）仓库。采用 100% 跨平台（macOS / Linux / Windows）、IDE 无关的纯 Python 工程结构，基于 DuckDB + Parquet 构建 Point-in-Time（PIT）数据层、未复权账本回测引擎与美股价值策略基线。

---

## 环境要求与安装（`uv`）

本项目使用 Python 3.12+ 与 [`uv`](https://docs.astral.sh/uv/) 进行包与环境管理。

### 1. 安装 `uv`

- **macOS / Linux**:
  ```bash
  curl -LsSf https://astral.sh/uv/install.sh | sh
  ```
  （macOS 也可通过 Homebrew 安装：`brew install uv`）

- **Windows (PowerShell)**:
  ```powershell
  powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
  ```

### 2. 初始化与运行

克隆仓库后，在项目根目录执行：

```bash
# 1. 复制环境变量模板并按需填写（切勿提交 .env）
cp .env.example .env

# 2. 同步虚拟环境与锁定依赖
uv sync

# 3. 运行代码规范、类型检查与测试
uv run ruff check .
uv run mypy src
uv run pytest
```

Windows PowerShell 下将 `cp` 替换为 `Copy-Item .env.example .env` 即可，其余 `uv` 命令完全一致。

### 前瞻采集与晚档复核

GitHub Actions 在纽约时间周一至周五 18:05、18:30 和 18:55 尝试启动前瞻采集，并于周二至周六 03:20 UTC 运行晚档。前瞻按 `America/New_York` 调度，随夏令时调整。Actions 可能排队延迟或遗漏触发，三个时隙用于提高覆盖机会。休市按纽约交易日历跳过。 [GitHub 定时任务说明](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)

定时前瞻在美东 18:00–19:30 的窗口内采集。实际启动超窗时，Actions 记录警告和运行摘要，该次没有采集数据。窗口内的采集错误仍会使任务失败，并保留已取得的制品供排查。晚档补抓按交易日寻址的 SEC 日索引和 CTA 文件，保留实际接收时间并标记次日复核。

定时晚档按实际启动时最近一次已到点的 03:20 UTC 时隙推算纽约业务日期。即使延迟到次日开盘后，该时隙仍指向前一交易日。更早的缺口可指定交易日手动补抓。SEC 日索引从 2026-12-07 起请求 `index.YYYYMMDD.json`，早期日期使用 `master.YYYYMMDD.idx`。 [SEC 官方目录](https://www.sec.gov/Archives/edgar/daily-index/2026/QTR4/)

手动触发仍可选择前瞻或晚档，手动前瞻继续执行窗口校验。补抓历史晚档时用 `--phase late --trade-date YYYY-MM-DD` 指明纽约交易日。每次采集的制品独立保存 90 天，同一交易日可能有多份原件和 manifest。

下载 Actions 制品时，把制品内的 `raw/` 和 `curated/` 放入各自 `--base-dir` 的 `data/` 下。先导入前瞻制品，再导入同日的晚档制品，两次使用同一个**绝对** `--db-path`。导入用原件 SHA-256 匹配真实抓取记录，并采用接收时间和源发布时间的较晚者作为可用时间。现有 L02 若遇到同键的不同版本，导入会报冲突并保留库内记录。无前瞻 manifest 的手工历史样本可显式用 `--historical` 导入单独的研究库。旧前瞻库需要用留存原件重建到新数据库才能应用新时点规则。

Stage 4 五日验收按纽约交易日逐源核对原件、实际接收时间和失败或复核状态。同日多个定时尝试可以补齐逐源证据，合计最多计一个交易日。当天没有窗口内的有效前瞻证据时记为缺口，手动补抓单列。

---

## 公开行情样本回测

[取数表单](configs/us_research_sample.yaml)维护范围、证券 CIK、上市场所、财务标签和经人工核验的企业行动。首次采集使用 `.env` 的合规 `SEC_USER_AGENT`。CTA 区间提取保留原始行及来源区间，标的无法完整括定时可将 `cta_read_mode` 改为 `full`，重试整档。

```bash
uv run python scripts/collect_research_sample.py
uv run python scripts/run_experiment.py --config configs/s01_v01_research_sample.yaml --source duckdb --data-path data/db/us_research_sample.duckdb --start-date 2024-11-01 --end-date 2024-11-04 --compare-filters configs/s01_filter_comparison.yaml --output-json data/curated/us_research_sample_comparison.json
```

采集保存压缩原件或取证片段与 SHA-256。用 `--offline` 可从同一缓存重建或复跑入库。用 `--refresh-sec` 更新申报并归档被替换的原件。覆盖表 `data/curated/us_research_sample_coverage.csv` 显示源文件、日线和指标缺口。采集不完整时返回非零退出码，已取得的记录仍能入库供核验，下一次采集仅补缺的源文件。切换样本版本或换掉股票时使用独立的 `--db-path`，防止旧证券混入对照。

样本使用 NYSE 场所汇总的未复权开收盘代理。财报在月末收盘截断，历史价格按归档内的报文发送时刻筛选 20:00 ET 封存前的版本，并单独记录原件实际接收时点。CTA 明示前收延用时，当日收盘价保留缺失。当前样本只覆盖 XOM、CVX 和指定研究窗口，企业行动由表单维护，完整历史股票池、退市与公司行动回填仍是后续工作。 [CTA 收盘字段说明](https://www.ctaplan.com/publicdocs/ctaplan/CTS_Pillar_Output_Specification.pdf#page=50)

### 记录与复核实验凭证

在回测命令上加 `--evidence-json` 可以同时生成实验凭证和报告。独立复核时，保留原来的数据快照、YAML 和报告，以相同参数改用 `--verify-evidence`。复核会核对输入与已保存报告，再重新计算并比对结果。凭证和样本输出放在 Git 忽略的 `data/curated/`。

```bash
uv run python scripts/run_experiment.py --config configs/s01_v01_research_sample.yaml --source duckdb --data-path data/db/us_research_sample.duckdb --start-date 2024-11-01 --end-date 2024-11-04 --compare-filters configs/s01_filter_comparison.yaml --output-json data/curated/us_research_sample_audit_report.json --evidence-json data/curated/us_research_sample_evidence.json
uv run python scripts/run_experiment.py --config configs/s01_v01_research_sample.yaml --source duckdb --data-path data/db/us_research_sample.duckdb --start-date 2024-11-01 --end-date 2024-11-04 --compare-filters configs/s01_filter_comparison.yaml --output-json data/curated/us_research_sample_audit_report.json --verify-evidence data/curated/us_research_sample_evidence.json
```

这份样本用于验收时点、过滤、留现金和费用行为。策略收益研究另按预登记的历史母池、匹配基准和隔离样本执行。

基线 V01 按正 E/P 排序，并列时按稳定发行人 ID 排序。`configs/s01_v00_benchmark.yaml` 对应现有等权工程对照。正式 V00 需要用经核验的历史母池及逐股份类别市值重建发行人总市值，再按总市值加权。

### 检查正式 V00 的月末数据覆盖

检查会读取月末时点下可见的普通股份类别，并分别核对封存前未复权收盘价和与该类别关联、到收盘时可用且未过期的股数。以已有 XOM/CVX 数据库为例。

```bash
uv run python scripts/check_v00_inputs.py --config configs/s01_v01_research_sample.yaml --data-path data/db/us_research_sample.duckdb --trade-date 2024-10-31 --output-json data/curated/v00_input_coverage_20241031.json
```

报告按股本观测日之后、月末收盘时已知且生效的拆并股换算股数。仅当发行人的每个可见美元普通股类别都有可用输入时，才加总这些类别的样本市值。同一生效日有多笔待核的拆股时保留缺口。正式 V00 仍需独立核验历史母池、全部股份类别、企业行动覆盖与代表股成交口径。

### 核查历史 CTA 的成交额窗口

离线核对指定窗口的完整 CTA 原件，校验解压后 SHA-256，并保留主上市地报文时间、同日价格、沿用前收日期和成交量。每个证券的完整窗口都需要当日价格和场所成交量。计算结果为历史 CTA 场所汇总代理。正式常规时段全市场成交额仍需保留逐笔时段、成交条件及更正证据。

```bash
uv run python scripts/check_cta_liquidity_window.py \
  --config configs/v00_moog_cta_window.yaml \
  --cache-dir data/raw/v00_moog_liquidity \
  --cache-dir data/raw/us_research_sample \
  --output-json data/curated/v00_moog_20241031_liquidity_window.json
```

仓库外的已有缓存可用其实际路径替换第二个 `--cache-dir`。按参数顺序查找 `cta/YYYY-MM-DD.gz` 和对应的 JSON 回执，其他标的的节选保留为归档缺口。

### 导入历史申报的逐类股数

维护经申报封面核对的类别映射，保存 SEC 提取的 XBRL 实例及包含 URL、HTTP 状态、SHA-256 和真实接收时点的收件记录。导入按 CIK、类别上下文和观测日提取股数，冲突时停止。同一份申报的不同类别分别留存。缺少历史到达日志时，按 §4.1 使用申报日后的首个常规交易日开盘作为研究可用时点。对已有 DuckDB 以写入模式打开时，旧主键在事务内升级。原 Parquet 字段与只读查询可继续使用。

```bash
uv run python scripts/import_sec_class_shares.py \
  --config configs/sec_class_shares_moog_2024q3.yaml \
  --instance data/raw/v00_moog_20241031/mog-20240629_htm.xml \
  --receipt data/raw/v00_moog_20241031/mog-20240629_htm.xml.json \
  --db-path data/db/us_v00_history_moog_20241031.duckdb
```

Moog 的同一份申报披露 2024-07-19 的 MOG.A 和 MOG.B 股数。对应 2024-10-31 的 CTA 原件晚于 20:00 ET 封存。MOG.A 的当日报价留作事后核对，MOG.B 的 NYSE 和综合汇总沿用 10 月 25 日的前次价格。该试验库有两类股数，暂缺两类合格收盘价及 20 日同口径成交额。 [SEC 申报索引](https://www.sec.gov/Archives/edgar/data/67887/000006788724000061/0000067887-24-000061-index.htm) · [NYSE CTA 归档](https://ftp.nyse.com/cts_summary_files/CTA.Summary.EODSUM.20241031.csv)

---

## 目录结构

```text
.
├── .github/workflows/ci.yml   # 跨平台 CI（Ubuntu / Windows / macOS）
├── configs/                   # 版本化策略与采集配置（YAML）
├── data/                      # 本地数据目录（仅保留 .gitkeep，数据文件不入库）
│   ├── raw/                   # 原始抓取快照
│   ├── curated/               # 清洗后 Parquet 数据
│   └── db/                    # 本地 DuckDB 数据库
├── docs/                      # 项目总纲、进度与协作规范（All-in-GitHub）
│   ├── MASTER_PLAN.md         # 项目总纲与实施规划（只读设计主本，按需检索）
│   ├── PROGRESS.md            # Stage 4 任务清单与迭代流水
│   └── COLLAB_GUIDE.md        # 双人协作规范（分支 / PR / 环境）
├── scripts/                   # 纯 Python 跨平台入口脚本
├── src/qis/                   # 核心源码（src layout）
│   ├── calendar/              # L01 美股交易与 T+1 交收日历
│   ├── data/                  # L02 DuckDB + Parquet PIT 数据层与适配器
│   ├── universe/              # 美股三层历史股票池资格判定
│   ├── factors/               # L03 因子计算与注册表
│   ├── strategies/            # L05 策略实现（含 s01_value）
│   └── backtest/              # L06 未复权账本回测引擎
├── tests/                     # 单元测试与黄金回归夹具
├── AGENTS.md                  # 所有 AI 代理与协作者的强制执行守则
├── DECISIONS.md               # 关键工程决策记录（ADR）
├── CHANGELOG.md               # 版本变更日志
└── pyproject.toml             # 依赖与 ruff / mypy / pytest 配置
```

---

## 协作与文档规范（All-in-GitHub）

本项目采用 **All-in-GitHub 单平台闭环**，项目总纲、日常进度、协作规范与工程文档全部统一维护在本仓库 `docs/` 与根目录中：

- **项目总纲与设计主本**：[`docs/MASTER_PLAN.md`](docs/MASTER_PLAN.md)（只读设计主本，按需检索章节，未经开发者指示日常编码 PR 不得修改）
- **日常任务进度**：[`docs/PROGRESS.md`](docs/PROGRESS.md)（每次完成任务或提 PR 时勾选并追加一行迭代流水）
- **双人协作规范**：[`docs/COLLAB_GUIDE.md`](docs/COLLAB_GUIDE.md)（环境、分支命名、PR 与 `.gitignore` 红线）
- **工程变更与决策**：[`CHANGELOG.md`](CHANGELOG.md) 与 [`DECISIONS.md`](DECISIONS.md)
- **AI 与人类执行守则**：[`AGENTS.md`](AGENTS.md)
