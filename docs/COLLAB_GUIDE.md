# QIS 双人协作规范（COLLAB_GUIDE）

本指南面向 `xzh` 与 `lqy` 的日常工程协作，遵循 **All-in-GitHub 单平台闭环** 原则，不绑定任何特定 IDE 或 AI 编程工具。

---

## 1. 开发环境约定
- **`xzh`（macOS）**：本地使用 `uv` + Python 3.12+，支持任意 IDE（VS Code / Cursor / PyCharm 等）或 AI 编程代理（Antigravity / Claude Code / Codex 等）。
- **`lqy`（Windows WSL2 Linux）**：仓库必须克隆在 **WSL 原生文件系统目录**（如 `~/projects/quant-investment-system`），**严禁放在 `/mnt/c/` 等跨文件系统挂载路径下**（避免文件权限、换行符与 DuckDB/IO 性能问题）。
- **工具无关性**：仓库统一通过 `pyproject.toml`、`uv.lock`、`AGENTS.md` 与 `.gitattributes`（强制 LF）约束行为，不提交任何 IDE 或 AI 工具的本地私有配置目录。

---

## 2. 分支与 PR 规范
- **分支命名**：`<type>/<owner>-<topic>`
  - `<type>` 常用：`feat`、`fix`、`test`、`docs`、`chore`、`refactor`
  - `<owner>`：`xzh` 或 `lqy`
  - 示例：`feat/lqy-calendar`、`feat/xzh-daily-collector`、`docs/xzh-all-in-github-progress`
- **PR 合入规则**：
  - 统一采用 **Squash & Merge** 合入 `main`，保持主干历史线性清晰；
  - 合入前必须通过本地三项检查（`uv run ruff check .`、`uv run mypy src`、`uv run pytest`），且 GitHub Actions **`ubuntu-latest` CI 全绿**。

---

## 3. 安全与 `.gitignore` 红线
严禁将以下内容提交至 Git 仓库：
1. `.env`、API 密钥、个人凭证（如 `SEC_USER_AGENT` 仅存于本地 `.env`）；
2. 本地数据库与原始/中间数据文件（`*.duckdb`、`data/raw/*`、`data/curated/*`、`data/db/*`）；
3. 商业订阅原始数据或未经授权抓取的受限数据；
4. 各 IDE / AI 工具本地配置目录（`.vscode/`、`.idea/`、`.cursor/`、`.claude/` 等）。

---

## 4. 单平台文档铁律（All-in-GitHub）
为消除跨平台重复维护成本，日常研发遵循单一事实来源：
- **日常进度**：只维护 [`docs/PROGRESS.md`](./PROGRESS.md)（勾选 `[x]` 并在「迭代流水」顶部追加一行）；
- **代码变更**：只维护 [`CHANGELOG.md`](../CHANGELOG.md)；
- **技术决策**：重大架构或契约调整只维护 [`DECISIONS.md`](../DECISIONS.md)；
- **项目总纲与设计主本**：[`docs/MASTER_PLAN.md`](./MASTER_PLAN.md)（已统一归档至本地 `docs/` 目录，作为只读设计主本按需检索查阅；未经开发者明确指示，日常编码 PR 中不得修改）。
