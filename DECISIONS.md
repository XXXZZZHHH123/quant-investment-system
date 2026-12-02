# DECISIONS.md — QIS 关键工程决策记录

本文件记录阶段 4（Stage 4 MVP）已拍板的关键技术与协作决策。任何重大架构调整需在此追加条目并说明原因。

---

## ADR-001：阶段 4 零订阅双轨数据路线
- **状态**：已采纳
- **背景**：Stage 4 MVP 阶段需在不采购高成本商业数据库（如 Sharadar / Databento / CRSP）的前提下，验证完整 PIT 数据层、企业行动处理与未复权回测账本。
- **决策**：采用免费公开数据源双轨方案（基本面与申报时间优先基于 SEC EDGAR，行情与基础市场数据基于公开免费接口），同时在 `src/qis/data/adapters/` 与 `.env.example` 中预留未来商业适配器接口。
- **约束**：未经明确批准，禁止接入任何付费订阅 API；所有数据必须落盘保留 `available_at` 双时钟字段以保证 PIT 严谨性。

## ADR-002：DuckDB + Parquet 本地分析存储栈
- **状态**：已采纳
- **背景**：需要轻量、单机可复现、跨平台且支持复杂 PIT 时间区间查询与列式存储的数据栈。
- **决策**：使用 `DuckDB` 作为本地查询与关系视图引擎，`Parquet`（配合 `pyarrow` / `polars`）作为标准化底层存储格式。
- **约束**：本地数据库文件（`*.duckdb`）与数据目录（`data/raw/*`、`data/curated/*`、`data/db/*`）严禁提交至 Git 仓库。

## ADR-003：100% 跨平台与 IDE/AI 工具无关协作标准
- **状态**：已采纳
- **背景**：双人协作分别使用 macOS 与可能的 Windows / Linux 环境，且可能使用不同 IDE（VS Code、Cursor、PyCharm 等）及 AI 编程代理（Antigravity、Claude Code、Codex 等）。
- **决策**：
  1. 统一使用 `uv` + `pyproject.toml` + `uv.lock` 管理 Python 3.12+ 环境，并显式引入 `tzdata` 确保 Windows 下 `zoneinfo.ZoneInfo("America/New_York")` 正常解析。
  2. 通过 `.gitattributes` 强制统一文本文件为 `LF` 换行符，显式保护二进制文件。
  3. 所有脚本使用纯 Python 编写，强制 `pathlib.Path` 与 `encoding="utf-8"`。
  4. 仓库治理规则沉淀至工具无关的 `AGENTS.md`，并在 `.gitignore` 中屏蔽各 IDE/AI 工具的本地私有配置目录。
  5. 鉴于两位协作者分别使用 macOS 与 Windows WSL Linux（同属类 Unix 环境），GitHub Actions CI 统一收敛为单环境 `ubuntu-latest`，同时保留 `tzdata` 依赖与 `.gitattributes` LF 规范以维持代码层面的跨平台洁净度。

## ADR-004：All-in-GitHub 单平台文档与进度闭环
- **状态**：已采纳
- **背景**：双平台同步维护（GitHub 仓库 + Google Drive《QIS项目进度日志》）容易产生状态漂移与额外人工同步开销，且不利于 AI 编程代理自动读取和更新进度。
- **决策**：采用 **All-in-GitHub 单平台闭环**，将日常任务进度、协作规范与工程文档全部以纯文本 Markdown 维护在仓库 `docs/` 目录下（`docs/PROGRESS.md` 与 `docs/COLLAB_GUIDE.md`），进度更新与代码变更在同一 PR 中原子合入 `main`。
- **约束**：Google Drive 仅保留为历史研究总纲与大 CSV 的只读冷归档，日常开发与 PR 评审不再要求更新 Google Drive。
