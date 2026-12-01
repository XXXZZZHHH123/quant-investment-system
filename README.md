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

## 协作与文档同步分工

- **GitHub 仓库（本仓）**：托管代码、配置、测试夹具、`AGENTS.md`、`DECISIONS.md` 与 `CHANGELOG.md`。
- **Google Drive**：托管研究笔记、阶段设计文档与《QIS项目进度日志》。每次提交重要 PR 或里程碑时，需同步更新仓库内 `CHANGELOG.md` 与 Google Drive《QIS项目进度日志》。
