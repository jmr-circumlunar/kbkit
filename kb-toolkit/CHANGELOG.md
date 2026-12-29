# 发布说明

## v1.6.0（2026-12-28）

- 只维护本地知识库：保留 `wiki`（标题与描述）和 `index`（本地 SQLite FTS5 全文），移除 Obsidian MCP 通道、内置插件、相关工具与文档。Obsidian 仍可打开文件夹查看 Markdown，但不再参与检索或写入。
- 新增 `kb_find.py`（问题 → 候选笔记 → 原文片段与行号回读，支持 `--rewrite` / `--must` / `--current` / `--heading` / `--path`）、`kb_eval.py`（Hit@K / MRR / 字节预算 / 耗时评测）与 `kb_cycle.py`（候选对账：漏报日期、暂缓、未分派、来源变化、旧人工回执）。
- 新增 `migrate_local.py`（`kb.py migrate`）：把旧 `mcp` 配置一次性迁到本地 `index` / `wiki`，写前备份并更新对账基线，列出仍引用 Obsidian/MCP 的规则、技能、Hook、提示词与旧工具，不覆盖定制文件。
- 更新内置规则、技能、提示词和 vault 模板为纯本地写入与检索；旧 MCP 项目按迁移清单逐项核对。
- 修复并列回归：`kb_find` 主入口参数、向导非交互输入与校验顺序、`scan_sensitive` 移除内置插件特例后的自检；补迁移工具测试。
- `check_gates.py` 支持可选的 `<工作区>/_automation/gate-overrides.json`（`dirExclude` / `volWhitelist` / `kindByDir`），用于保留本库目录例外与体积白名单，缺省不改变内置规则；`kb_selftest.py` 在该文件存在时校验其可加载；补单元测试。


## v1.5.0（2026-12-28）

- 新增 Agent 引导和交互向导。按项目选择 Wiki、本地全文或 Obsidian MCP，后两者独立运行。新项目不指定时不建全文索引。
- MCP 支持核库、直接检索、条件写入、回读、版本追溯和异常回执，支持整理旧隐藏草稿和历史。新增 `navigation`，在审核发现目录页缺漏时单独修复链接。保留原内置插件及许可。
- 会话自动加载、跨会话授权、定时任务与正式写入权限分开配置。可选项目规则、CodeBuddy Hook、Codex 任务和 Windows 调度。保留原进阶技能、代码指针、审核与月度刷新模板。
- 候选跨日期去重、分派、暂缓、采纳或驳回，采纳前检查实际笔记。新增按项目筛选的 Codex 会话来源，采集默认关闭。
- 任务预览显示每周运行次数，周日全量审核与日常审核去重。完整部署默认沿用客户端权限，脚本层 Git 快照与自动修复改为单独选择，升级前请核对旧任务。MCP 下完整性巡检通过插件核对和修复。
- 定制的完整工作区支持 `--core-only` 核心升级。独立读取器和摘录目录避免与旧采集脚本相互覆盖。仅升级核心会保留原有夜间执行器的权限行为。
- 增加 v1.4 项目原地升级、隔离的 MCP 模拟服务与调度测试。详细说明见 README.md。

## v1.4.0（2026-12-27）

- 新增 start.py 和项目内 .kb 入口。默认本地检索，轻量接入旧库不补模板。支持保留已有 AGENTS.md。
- 新增 inventory、remember、recall、review，保存有出处的项目结论。支持分批预览、来源行校验、状态隔离、同题修订、旧版追溯和跨会话回查。
- 简短主题查询优先返回同题总览与索引，可用 --rank bm25 还原。增加 --project 精确过滤、隐藏目录排除和文件路径 Unicode 归一化。SQLite 索引升级到 schema 5，首次检索重建。
- 安装器增加预览、轻量模式、冲突保护和替换前备份。修复连续版本迁移丢失前序修改、对账失败仍更新基线等问题。
- 写入计划绑定目标库，复查并发变化并保护外部修改。备份先验证再恢复。中断时应检查事务日志，不能假定已回滚。
- 门禁适配实际布局，元数据补齐改为默认预览，写入需 --apply。两个 Windows 治理脚本转调 Python。清除发行包中的私有名单和项目专用规则。扫描器可扫最终 ZIP 和包外禁词。
- 旧版发布说明仅作历史记录。新用户从 README.md 开始，旧用户见 docs/升级与兼容.md。

## v1.3.0（2026-12-24）

闭环补齐：写入引擎、备份恢复、升级器、跨平台 CLI 任务执行器、统一 CLI、可复现出包。

- **写入引擎 `kb_write.py`**：操作清单（create/replace/append/replace_section/replace_lines/set_frontmatter/delete/move）→ `plan`（diff + plan_hash）→ `apply --plan-hash`；写前校验（期望哈希/存在性）→ 事务日志 + 原子写 → 任一步失败**整体回滚**；`delete` 入回收站（`trash list/restore`）；回执落 `_automation/state/write-receipts/`。
- **备份恢复 `kb_backup.py`**：`create`（zip + `_manifest.json` 逐文件 sha256，排除 .git/.obsidian）、`list`、`verify`、`restore --to <空目录>`（逐文件校验）。
- **升级器 `kb_upgrade.py`**：按 `component.version` 顺序迁移（1.0.0→1.3.0 各步幂等），`--apply` 前自动备份配置、写升级回执；重复执行安全。
- **跨平台 CLI 任务执行器 `kb_task.py`**：替代 `nightly-common.ps1` 的 Python 等价实现——工作日预判 + 互斥锁 + 重复跳过 + CLI 调用（同参数/同 stdin UTF-8）+ 退出码契约 0/2/3/4/5/6/7 + 日志/回执 + `--git-commit` 可选；Windows/macOS/Linux 通用。
- **统一 CLI `kb.py`**：`kb.py <搜索/读取/写入/备份/升级/对账/门禁/Obsidian/自检/任务> ...` 单入口分发。
- **可复现出包**：`sanitize.py` 复制后自动回放 `_build/overrides/`（当前 staging 快照），重跑 `sanitize` 结果与 staging 一致；`build_package.py` 校验+打包。
- 包内含写入/备份/升级/任务/统一入口全套工具与文档。

## v1.2.0（2026-12-24）

闭环增强：内置 Obsidian 插件 + 初始化全自动 + 治理脚本 Python 化 + 能力/自检。

- **内置 Obsidian 插件 + Agent 自动配置**：包内随附 `Local REST API with MCP` 5.6.0（MIT，含 `ifNoneMatch` 条件写与路径穿越修复）。选择 `mcp` 通道时用户只需机器上装有 Obsidian，由 Agent 执行 `kb_obsidian_setup.py` 自动完成「装插件 → 启用 → （必要时）重启 Obsidian → 读取 apiKey → 写 `.codebuddy/mcp.json` → 验证」。
- **治理工具 Python 化（跨平台）**：新增 `check_gates.py`（G1–G9 + #16 矩阵，与 `check-gates.ps1` 输出对齐并逐用例回归）与 `normalize_frontmatter.py`（与 PS 版 dry-run/写回结果一致）；`kb-maintain`/审核 prompt 默认调用 Python 版。
- **能力提示与降级提醒**：`doctor` 写入 `_automation/state/capabilities.json`；hook 注入前轻量探测当前通道（`mcp` 端口不通 / `index` 索引缺失）并追加 `[KB-CAPABILITY-WARN]`，附修复命令。
- **会话采集来源可配置**：`diary.extraRoots` / `diary.extraJsonlRoots` 可为 `collect_daily.py` 追加自定义会话根目录（平台默认根仍生效）。
- **包内自检**：新增 `kb_selftest.py`（核心导入 / 配置校验 / 合成库冒烟 / hook 注入 / 通道就绪 / 对账基线 / 门禁可运行）。
- **初始化**：`kb-init` 增补 mcp 自动配置步骤与 selftest 验收；`doctor` 结果落盘。

## v1.1.0（2026-12-24）

本地索引检索后端补齐 + 配置变更对账，属 1.0.0 的向后兼容增强。

- **检索后端（index 通道，kbkit 检索设计同源实现）**：`search` 新增 `--symbols`（大小写敏感、词边界精确符号）、`--offset`、`--max-bytes`（整体字节预算）；`--tag` 改为精确匹配（原为子串）；`show --heading` 按标题路径定位；新增 `facets` 分面（path/kind/state/tags）；排除区支持 `retrieval.index.exclude` / `allow` 配置。
- **配置变更检测与对账**：配置改动（`set` / `add-repo` / `remove-repo` / `set-task` 等）后，配置与对账基线的差异会被检测到；会话启动 hook 注入 `[KB-CONFIG-PENDING]`；新增 `kb_config.py reconcile`（只读差异检查 / `--apply` 应用安全调整并更新基线）；新增 `kb-reconcile` 技能说明按域调整方式。
- **初始化**：成功后写入对账基线；`kb-init` 选项说明更新（`index` = 本地索引后端，可替代 MCP 读侧）。
- 校验：`index` 检索在真实库 40 条黄金集上与 1.0.0 基线一致（Hit@5 0.9394 / MRR 0.9267 / 排除区命中 0 / 负例泄漏 0）。


## v1.0.0（2026-12-14）

部门内部发行版，用于 CodeBuddy 工作区。

- 提供 Windows PowerShell 和 macOS Python 安装入口。安装后运行 `/kb-init` 选择目标库、布局和检索方式。
- 支持 Wiki、Wiki + SQLite、Wiki + Obsidian。纯 Wiki 查标题和描述，SQLite 支持正文关键词查询和命中片段，Obsidian 模式通过 MCP 检索和写入。
- `kb_config.py doctor` 检查 Python、SQLite FTS5 和 Obsidian MCP。所选方式通过筛查后，初始化才补齐骨架并验证检索。
- 保留已有笔记和配置。支持自定义目录、换库、索引按需刷新，以及旧索引重建。
- 包含六类笔记模板、代码知识生成、代码指针校验、知识库完整性检查与可选定时任务模板。
- 首次接入代码空间时，在同一次初始化中进入 Plan，基于源码确定生成范围。批准后生成，并检查笔记结构、导航和代码指针。
