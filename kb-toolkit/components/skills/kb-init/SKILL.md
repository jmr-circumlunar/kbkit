---
name: kb-init
version: 1.6.0
description: Initialize, switch, or reconfigure the workspace knowledge base. Confirm the vault and retrieval mode. On first setup with a code space, plan and generate the initial code knowledge through kb-bootstrap.
---

# kb-init — 初始化知识库

安装器只在工作区部署组件与骨架模板。先确认目标，再运行初始化命令。命令会补齐缺失骨架、验证通道，最后启用配置。

## 1. 确认目标和检索方式

先用 `python _automation/tools/kb.py guide --inspect` 查看当前配置、旧版 MCP 残留与可用检索通道。只探测用户指定的目标项目和库，不扫描其他目录或读取令牌。Windows 使用 `python`，macOS 使用 `python3`。已安装旧版本时沿用原库并核对升级范围。

在一组问题中确认：

- **目标**：新建库或接入已有库。候选地址来自 `vault.path`。路径变化时，告诉用户旧笔记仍留在原目录。
- **布局**：新建库默认 `default-7`，可选 `lite-4`。已有库推荐保留已确认的目录映射。确需自定义时，用 `custom` 并确认映射。
- **检索**：新库没有预选通道。用下面两个本地选项和对应说明请用户选择；已有库可保持当前确认过的方式。

| 选项 | 向用户说明 |
|---|---|
| **Wiki**（`wiki`） | 沿 Wiki 门面浏览，也能查笔记标题和描述。标题或描述没覆盖关键词时，正文里有也搜不到。无需 SQLite 索引。 |
| **本地全文索引**（`index`） | 保留 Wiki 导航，另建本地 SQLite FTS5 全文索引：块级检索（bm25 排序）、按 path/kind/state/tag 过滤、精确符号 `--symbols`、分面 `facets`、`show/outline` 定向读。索引数据库存放在工作区，需要本机 Python 的 SQLite FTS5。写入用 `kb.py write` 或文件工具 + 写后校验。 |

用户明确检索方式以后，才用 `python _automation/tools/kb.py doctor --mode 所选方式 --json` 检查对应通道。两种选择互斥。缺少依赖时说明可选的修复方式，不自行改变选择。

若配置仍是旧版 `mcp` 通道，先运行 `python _automation/tools/kb.py migrate` 预览并迁移到本地 `index` 或 `wiki`（写前备份配置，列出仍引用 Obsidian/MCP 的规则、提示词与旧工具）；不要直接覆盖用户定制的规则或提示词。

首次初始化还要确认**代码空间**。先看 `codeSpaces.repos`，再在当前工作区和配置的仓库根 `{{REPO_ROOT}}` 查找可读的项目目录。检查根目录和直接子目录，使用 `.git`（目录或工作树文件）及 `pom.xml`、`package.json`、`pyproject.toml` 等构建文件作为候选线索。排除知识库自身和安装工具目录。列出候选路径，让用户确认要接入哪些仓库，也可以指定路径。

汇总目标库、布局、检索方式、新建或补齐范围和仓库清单，确认一次后执行。用户已明确给出全部选项时，按其选项执行。代码笔记的写入范围在后续 Plan 步骤单独确认。日记和定时任务按需配置。

## 2. 启用基础知识库

按用户已选的方式初始化。以下三个命令只运行其中一个：

```text
python _automation/tools/kb_config.py initialize --vault "<目标目录>" --layout default-7 --mode wiki
python _automation/tools/kb_config.py initialize --vault "<目标目录>" --layout default-7 --mode index
python _automation/tools/kb_config.py initialize --existing --vault "<目标目录>" --layout default-7 --mode index
```

用配置中的候选地址，只选通道时可简写为 `kb_config.py initialize --mode index`。指定目标若要沿用安装时填写的展示名，可传 `--name`。已有自定义布局时可使用 `--layout custom --dirs-file "<目录映射.json>"`。映射至少有 `index`、`projects`、`experience` 和 `assets`，值为已有的一级目录名。例如：

```json
{"index":"导航","projects":"项目","experience":"经验","assets":"资源"}
```

初始化只创建缺失笔记，保留同名笔记。失败时，之前已验证的有效配置继续生效。已补齐的文件会保留，重试时跳过它们。`index` 模式先验证本机 SQLite FTS5 可用并检测本地索引，`wiki` 按标题与描述检索；验证失败时让用户决定重试或显式切换另一种本地方式。

命令成功后运行 `kb_config.py validate` 并回显摘要。此时 `initialized=true` 表示基础库可用。再运行 `python _automation/tools/kb_selftest.py` 自检（应全 PASS；任一项 FAIL 按提示修）。首次初始化有已确认的代码仓库时，同一会话继续第 3 步。没有代码空间时先用真实项目做一次记忆交接。

## 3. 有代码空间时，按实际代码走 Plan

1. 用 `kb_config.py add-repo --id "<稳定 ID>" --path "<确认的仓库>"` 登记新接入的仓库。沿用已登记仓库的 ID。多仓时确认仓库边界；单仓内的多个构建模块留在同一个仓库 ID 下。
2. 在本次初始化会话进入 **Plan 模式**，按 `kb-bootstrap` 的 P0–P2 盘点已确认仓库。只读核对真实代码、模块、入口、数据读写、关键调用和已有笔记，并给每项代码结论附上可定位的 `repo-id:path#symbol`。缺证据的内容列为待确认。
3. 展示代码来源与范围、功能域、计划创建或补充的 Markdown 文件、保留的既有内容。等待用户批准这份计划。客户端没有原生 Plan 模式时，用同样的只读计划和单独确认。
4. 批准后继续 P3–P5，只生成批准范围内的项目门面、架构、功能域、数据模型和业务流程笔记，按所选检索方式验证内容与代码指针。全部通过后记录 `bootstrap.done=true` 并回显结果。用户暂缓时，基础库仍可使用，代码生成状态保留待完成。

最终回执同时说明基础库状态和代码知识状态。用 `kb_config.py report` 可输出完整回执。重新开会话确认注入的库名和通道与回执一致。

## 4. 按需启用自动化并交接

初始化后先执行 `python _automation/tools/kb.py session status` 和 `schedule status --live`，在客户端另查已有调度。问用户是否要自动加载、授权哪些会话来源、是否需要定时整理。已配置的选项保留，资源有限时建议不安排新任务。由 Agent 按回答预览 `guide --project "项目名" --session instructions|codebuddy|both|none --engine none|codex|windows`，每组只传一个值，已有配置且无需调整的选项省略。开启任务必须另传 `--tasks`，按需选择 sync、daily、worklog、audit、full。审核默认仅提供建议，用户单独授权才加 `--policy verified`。会话来源 `--sources` 单独选择，默认关闭。确认变更后追加 `--apply`。

保存方案只代表 planned。逐个读取 `schedule show --task 任务键`。客户端任务由 Agent 在真实项目目录创建并回读原生 ID，核准后 `schedule bind --task 任务键 --id 实际ID --verified --apply`。Windows 计划任务先 `schedule register --task 任务键` 预览，获准后加 `--apply`，再 `schedule status --live` 核对。无能力时明确标注待启用。保留原定制任务，不能重复调度。

开工按项目运行 `inventory`、`recall`、`review`、`backlog`。依据真实材料提炼第一批项目记忆，先 `remember` 预览，再按授权带 `--apply 计划哈希` 提交，重开进程回查结论、来源和下一步。无权读取或材料不足的内容列为缺口。

## 5. 后续调整

- 换库地址、布局或检索通道时重新运行 `initialize`，只传需要改变的选项。发布批量配置时，安装器载入的配置为草稿，同样执行 `initialize` 后启用。
- 接入仓库用 `kb_config.py add-repo`，代码知识生成用 `/kb-bootstrap`。先看生成计划并确认写入。无仓库时也可独立使用知识库。
- 定时任务与日记按需开启。先确认客户端支持、范围与执行时间，再由客户端创建任务并回填实际任务 ID。macOS 使用客户端任务引擎，Windows 可另设计划任务。
- **配置改动之后**（`set` / `add-repo` / `remove-repo` / `set-task` 等）：配置只是声明，结构未必已经跟上。
  下一轮会话会注入 `[KB-CONFIG-PENDING]`；按 `kb-reconcile` 技能跑 `kb_config.py reconcile` 看差异，确认后 `--apply` 应用安全调整并更新对账基线。
