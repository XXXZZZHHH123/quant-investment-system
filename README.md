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
