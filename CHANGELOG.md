# CHANGELOG.md

All notable changes to this project will be documented in this file.

## [Unreleased]
### Added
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
