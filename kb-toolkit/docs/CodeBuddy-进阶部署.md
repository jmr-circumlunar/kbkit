# CodeBuddy 进阶部署参考

> 适用于需要技能、启动钩子、旧版目录或自动任务的工作区。轻量版用户无需执行本篇。
> 本篇保留原版操作示例，安装参数、配置备份及升级以《升级与兼容》与当前命令 --help 为准。
> v1.5 旧任务的高权限、Git 快照与自动修复需单独选择，升级前请先读 [兼容说明](升级与兼容.md)。
> 从 v1.4 起默认预览元数据补齐，写入须加 --apply。执行失败先查事务状态，已被他人改动的文件不会强制回滚。
> 项目记忆请参照《接力》，进阶工作区使用 _automation/tools/kb.py 并给出 --project。

> 一套**脱敏可交付**的「AI + 本地 Markdown 知识库」组件。v1.6 起只维护本地读写与检索，不再包含 Obsidian 插件或 MCP 通道。
> 提供知识库模板、检索和维护流程。首次使用先初始化：
> 装完不会直接开工，而是先由 `kb-init` 确认目标库、目录布局与检索通道，
> 之后 hook 才注入路由层，Agent 才知道库在哪、怎么检索、有哪些代码空间。
>
> 本包是**方法论与脚手架**，不含任何业务内容、不含任何凭据。

---

## 一、它解决什么问题

普通做法是「让 AI 写文档」：产出散落各处、无法检索、无法维护、无法验证。
更隐蔽的问题是**前提没定就开始干**——库放哪、走 Wiki 还是本地全文索引、有没有代码可读，
全是 Agent 自己猜的。猜出来的结果看起来像模像样，但没法复用、没法交接。

本组件把知识库工作流拆成 **7 层**，每层有明确载体：

| 层 | 组件 | 作用 |
|---|---|---|
| ① 初始化层 | `skills/kb-init` + `tools/kb_config.py` | 确认目标库和通道，实测通过后启用 `kb-config.json`；未初始化则全局拦截 |
| ② 会话注入层 | `codebuddy/hooks/load-kb.ps1` / `load-kb.py` | 已初始化 → 注入「配置摘要 + 路由层 + 硬规则」；未初始化 → 只注入闸门提示；配置有变化 → 追加 `[KB-CONFIG-PENDING]` |
| ③ 索引层 | `vault/00-索引/`（6 篇） | 路由层 / 全貌 / 体系 / 规范 / 台账 / 仓库，单一真相源 |
| ④ 模板层 | `vault/99-资产/_templates/`（6 个） | 统一笔记骨架与 frontmatter，杜绝各写各的 |
| ⑤ 技能层 | `skills/`（9 个） | 初始化 / 生成 / 归档 / 检索 / 维护 / **对账** / 评审 / SDD / Excel |
| ⑥ 接口层 | `tools/kb_search.py` / `kb_find.py` / `kb_write.py` | Wiki 标题/描述、本地 SQLite 正文索引（块级 FTS5：bm25 / 过滤 / 精确符号 / 分面 / 分页）二选一；纯本地读写 |
| ⑦ 自动化层 | `automation/agent-tasks/`（agent 原生） | 同步 / 日记 / 审核 / 月度刷新；CLI + 计划任务仅作回退 |

### 生命周期

```
未安装 → 已部署 → kb-init 验证基础库 → 基础库可用
                                   └→ 已接入代码空间 → Plan 盘点、确认 → 生成并验收
```

`kb-config.json` 的 `initialized` 是唯一状态开关。**未初始化时，组件主动"不工作"**，
这比"半懂不懂地干活"安全得多。

---

## 二、为什么必须初始化（闸门）

未初始化时，Agent 面对的是三个未知：库在哪、目录怎么分、检索走哪条路。
此时让它「先帮忙查一下」只会得到三种坏结果：

1. 猜错路径 → 读不到，回头问你，白跑一轮；
2. 猜对路径但走错方向 → 用旧版 `vault_read` 而不走本地检索，或反之；
3. 凭印象写 → 目录建错、frontmatter 缺字段，污染沉淀下来。

所以 hook 在未初始化时注入的是**闸门**而不是路由层：

```
[KB-INIT-GATE] 知识库组件尚未初始化
... 初始化完成前，禁止任何知识库操作 ...
... 执行 /kb-init，确认目标库、目录布局和检索通道 ...
```

已初始化则注入一行摘要，让 Agent 和自己之前的假设对齐：

```
[KB-CONFIG] 知识库=演示知识库（default-7） | 检索=index | 代码空间=2 仓/multi-repo | 定时任务=agent×2 | 初始生成=done
```

---

## 三、快速安装（4 步）

### 前提

| 依赖 | 说明 |
|---|---|
| Agent 客户端 | 支持 skills 与 SessionStart hook；支持定时任务时优先用 agent 引擎 |
| Python 3.9+ | Windows 使用 `python`，macOS 使用 `python3`。本地索引用 Python 自带的 SQLite FTS5 |
| PowerShell | Windows 仅 PowerShell 安装入口与旧计划任务需要；macOS 基础初始化和检索不依赖 PowerShell |

### 平台支持

| 能力 | Windows | macOS | Linux |
|---|---|---|---|
| Python hook（`hooks/load-kb.py`） | 支持 | 支持 | 支持 |
| PowerShell hook（`hooks/load-kb.ps1`） | 支持 | 不适用 | 不适用 |
| `install.ps1` | 支持 | 不适用 | 不适用 |
| `install.sh` / `install.py` | 支持 | 支持 | 支持 |
| 配置 / 指针 / 检索 / 巡检工具 | 支持 | 支持 | 支持 |
| agent 定时任务（默认） | 支持 | 支持 | 支持 |
| CLI 计划任务（回退：`kb_task.py`） | 支持 | 支持 | 支持 |
| `check_gates.py` / `normalize_frontmatter.py` | 支持（Python） | 支持（Python） | 支持（Python） |

> 治理门禁与 frontmatter 归一化已提供跨平台 Python 实现（`check_gates.py` / `normalize_frontmatter.py`），
> Windows 兼容入口也调用同一 Python 实现；旧 `.ps1` 仅保留作 Windows 兼容调用，不再作为默认路径。

### 第 1 步：铺文件

**Windows**

```powershell
cd kb-toolkit
powershell -ExecutionPolicy Bypass -File install.ps1 `
  -Workspace "<你的工作区>" `
  -Vault     "<你的工作区>\<你的知识库>" `
  -VaultName "我的知识库" `
  -Project   "我的项目"
```

**macOS / Linux**

```bash
cd kb-toolkit
bash install.sh \
  --workspace "$HOME/work/ws" \
  --vault "$HOME/work/ws/我的知识库" \
  --vault-name "我的知识库" \
  --project "我的项目"
```

等价写法：`python3 install.py --workspace ... --vault ...`。
`install.sh` 只是找 `python3` 的薄封装；两个安装器铺设的组件完全一致，
Windows 的 PowerShell 入口会调用同一个 Python 安装器，并配置 PowerShell hook。macOS 的 hook 使用安装时的 Python 解释器。

> 文档里的命令统一写 `python`；**macOS/Linux 请换成 `python3`**，
> 或执行一次 `alias python=python3`（写入 `~/.zshrc`）。

安装会在工作区部署 hook、规则、技能、脚本和 `_automation/kb-templates`。目标库在确认初始化后才补齐骨架。
安装参数 `--vault` 或 `-Vault` 给出候选路径。初始化时选择 Wiki 或本地全文（`index`）；旧版 `mcp` 配置先运行 `kb.py migrate` 迁移。

已有工作区可用 `--force` 或 `-Force` 更新组件，再运行初始化命令验证现有库和通道。已有配置和笔记会保留。
`--config-file` 或 `-ConfigFile` 可载入批量预置草稿。替换既有配置时需同时指定 `--force` 或 `-Force`，再执行初始化。

### 第 2 步：初始化

重启 IDE 后运行 `/kb-init`，确认目标库、目录布局和检索通道。先向用户展示两个本地选项及依赖，再确认要启用的方式：

| 方式 | 可以查什么 | 运行条件 |
|---|---|---|
| Wiki（`wiki`） | 沿门面和链接浏览，可查文件名、笔记标题、各级标题和 `description` / `summary`。正文中的关键词若没有出现在这些字段，搜索不会命中。 | 本地 Markdown；不使用 SQLite |
| 本地全文（`index`） | 在 Wiki 导航之外，按关键词查正文并返回命中片段。 | 本机 Python 的 SQLite FTS5 |

向导先运行 `python _automation/tools/kb_config.py doctor` 显示当前环境能走哪些方式。macOS 使用 `python3`。`doctor --mode wiki|index` 可单独检查一个方式。筛查不改配置或笔记。
如果机器上有多个 Python，请用同一个解释器运行安装器、`doctor` 和 `initialize`。筛查报告会显示当前解释器路径。
Wiki + SQLite 会实际运行 FTS5 查询。若失败，应更新或更换带 SQLite FTS5 的 Python。
旧版 `mcp` 配置可用 `python _automation/tools/kb.py migrate` 预览迁移到本地通道，迁移前自动备份配置并列出残留入口。
初始化会在创建目标目录或写入骨架前重新检查所选方式。

也可从工作区运行以下命令，按需要选择一条初始化命令：

```powershell
python _automation/tools/kb_config.py initialize --mode wiki
python _automation/tools/kb_config.py initialize --mode index

python _automation/tools/kb_config.py validate
```

macOS 将 `python` 换为 `python3`。接入已有目录可加 `--existing --vault "<路径>"`，需要自定义时用
`--layout custom --dirs-file "<映射.json>"`，其中至少定义 `index`、`projects`、`experience` 和 `assets`。
初始化会创建缺失模板并实际读取路由页。`index` 模式还会检测 FTS5 并验证本地索引；`wiki` 按标题与描述检索。
首次初始化还会确认是否接入代码空间。已确认仓库时，`/kb-init` 继续进入 `kb-bootstrap` 的 Plan 模式。基于实际源码列出项目门面、架构、功能域、数据模型和关键流程的计划，由用户批准后生成。无代码空间时，基础库可直接使用。命令行初始化只负责启用基础库，代码知识计划由客户端内的技能执行。

可用 `kb_config.py report` 查看本机配置回执。基础库就绪由 `initialized` 表示，代码知识生成且通过验收后才更新 `bootstrap.done`。

### 第 3 步：验证 hook

```text
<workspace>/.codebuddy/kb-hook-log.txt
```

| 最新状态 | 含义 | 处置 |
|---|---|---|
| `SUCCESS` | 路由层已注入 | 正常 |
| `INIT-GATE` | 未初始化（正常拦截） | 跑 `/kb-init` |
| `WARNING` / `ERROR` | 注入失败 | 查 BOM / side-car 路径，见 §十一 |

### 第 4 步：验收

- `wiki`：搜索一篇包含给定标题、描述的笔记，再用只在正文中出现的词验证查询无命中。确认没有创建 `index.db`。
- `index`：从空工作区初始化。新建一篇含唯一词的测试笔记，验证搜索命中，改名后旧路径消失，删除后无命中。可另测 `build --full`。
- 旧 `mcp` 配置：复制到临时工作区运行 `kb.py migrate --apply`，核对配置切到本地、原笔记与任务未改、残留入口被列出。
- Windows 和 macOS 分别测试所选通道。每条通道都重新开会话，确认注入的路由页正确。再接入已有库，确认原笔记保留并切换到另一个测试库，核对检索结果与路由页。

---

## 四、配置参考

配置文件：`<workspace>/.codebuddy/kb-config.json`（**唯一真相源**，不要手改，用工具改）。

`kb_config.py report` 输出本机的配置回执，包括目录映射、仓库、任务和日记设置。
也可导出到工作区：

```powershell
python _automation/tools/kb_config.py report --out "_automation/state/知识库配置.md"
```

| # | 配置项 | 字段 | 默认 | 影响面 |
|---|---|---|---|---|
| 1 | 知识库地址 | `vault.path` / `vault.name` | 安装时提供的候选库 | hook 注入哪份路由层；所有读写落点 |
| 2 | 目录架构 | `vault.layout` / `vault.dirs` | `default-7` | 生成与检索的目录范围 |
| 3 | 代码空间 | `codeSpaces.*` | 不接入 | 能否生成代码知识；指针的 `repo-id` |
| 4 | 检索通道 | `retrieval.mode` | 初始化时选择 | 检索/写入走哪条链路 |
| 5 | 定时任务 | `automations.*` | `agent`，任务全关 | 夜间是否自动维护 |
| 6 | 日记采集 | `diary.*` | 关 | 采集哪些会话、是否合并 |
| 7 | 初始生成 | `bootstrap.*` | 未生成 | 是否已有代码知识 |

### 4.1 目录架构（三选一）

| layout | 一级目录 | 适合 |
|---|---|---|
| `default-7` | `00-索引` `01-工作台` `09-业务知识` `10-项目` `20-经验` `90-独立项目` `99-资产` | 多项目、有领域口径、长期维护 |
| `lite-4` | `00-索引` `10-项目` `20-经验` `99-资产` | 单项目/小组，先跑起来 |
| `custom` | 自定义 | 已有既定规范 |

`vault.dirs` 是目录映射，必需键：`index` / `projects` / `experience` / `assets`。
**改架构不搬旧笔记**——只影响后续生成与检索范围；重排目录由人或 `/kb-maintain` 执行。

### 4.2 代码空间（可多个，可为零）

```json
"codeSpaces": {
  "enabled": true,
  "structure": "multi-repo",
  "repos": [
    { "id": "sample", "name": "后端服务", "path": "{{REPO_ROOT}}/service", "branch": "main", "language": "java", "role": "backend" }
  ]
}
```

- `id` 是**代码指针的第一段**（`sample:src/.../X.java#method`），定下别改；
- `structure`：`single` / `monorepo` / `multi-repo`；
- `enabled=false` 合法且常用：只做需求/原型时走**需求原型模式**，不生成代码知识。

### 4.3 检索通道

本地索引按 `vault.path` 和 `retrieval.index.db` 定位。默认在搜索、列目录前增量刷新，数据库留在工作区。关闭 `buildOnDemand` 后可手动运行 `kb_search.py build`。旧版索引首次构建时自动升级，原始 Markdown 笔记独立保留。
用 `initialize --vault "<新地址>"` 切库后，启动钩子与检索共用新配置。

| mode | 检索 | 写入 | 代价 |
|---|---|---|---|
| `index` | `kb_search.py` / `kb.py find`：**本地 SQLite FTS5 块级检索**（`search/show/outline/list/facets/stats`） | `kb.py write plan/apply` 或 Markdown 文件工具 + `check_vault_integrity.py` | 需要本机 SQLite FTS5 |
| `wiki` | `kb_search.py search/show/list`，搜索范围只包括标题和描述 | `kb.py write plan/apply` 或 Markdown 文件工具 + `check_vault_integrity.py` | 依赖标题与描述质量 |

`index` 通道（v1.1.0，与 kbkit 检索后端同源设计、独立实现）：
`search` 支持 `-k/--offset/--max-bytes`、`--path/--kind/--state/--tag`（tag 精确匹配）、
`--symbols`（大小写敏感、词边界）、`--phrase`、`--include-excluded`、`--json`；
`show --heading` 按标题路径定位；`facets` 输出 path/kind/state/tags 分面；
排除区可用 `retrieval.index.exclude` / `allow` 配置（默认值内置、可白名单例外）。

**门禁的工作区例外**（可选）：在 `<工作区>/_automation/gate-overrides.json` 写 `dirExclude`（目录排除）、`volWhitelist`（体积白名单，只报体积不判违规）、`kindByDir`（`[{"pattern": "^10-项目/…/验证过程/", "kinds": ["过程"]}]`）。`check_gates.py` 自动与内置规则合并，缺省文件时行为不变；`--core-only` 升级不会冲掉该配置。

v1.6 已移除 Obsidian 插件与 MCP 通道，只保留上述本地方式。旧项目用 `python _automation/tools/kb.py migrate` 预览迁移（写前备份配置，列出仍引用 Obsidian/MCP 的自定义规则、提示词与旧工具）；本工具不删除自定义文件，由使用者逐项确认。

两种本地通道的**硬规则都写在 `rules/kb-usage.md` 第 2 节**，Agent 每次会话都能看到。

**配置变更 → 对账提示**：任何改配置的命令（`set` / `add-repo` / `remove-repo` / `set-task` 等）
都会让配置与对账基线产生差异；下一次会话启动时 hook 会注入 `[KB-CONFIG-PENDING]`，
按 `kb-reconcile` 技能跑 `kb_config.py reconcile` 看差异与影响，确认后 `--apply` 应用安全调整并更新基线。

### 4.4 定时任务与日记

- `automations.engine`：`none`（新项目默认）/ `agent`（客户端）/ `cli`（系统调度）；
- `diary.sources`：`codex` / `codebuddy` / `ide` / `cli` / `workbuddy` / `wechat` / `manual`；
- `diary.crossSession`：`true` 按主题合并，`false` 按会话分条；
- `diary.scope`：`workspace` 只采本工作区，`all` 采全部。

改任意一项都可以重跑 `/kb-init`，配置不会丢；只想改一个字段时可直接用工具：

```powershell
python _automation/tools/kb.py guide --mode index  # 只预览，确认后加 --apply
python _automation/tools/kb_config.py set-task --id kb-audit --enabled false
python _automation/tools/kb_config.py add-repo --id web --name 前端 --path "<仓库根>\web" --language vue --role frontend
```

---

## 五、目录结构

```
kb-toolkit/
├── README.md                          ← 本文件
├── CHANGELOG.md                       ← 发布说明
├── 脱敏清单.md                         ← 再分发前的检查流程
├── install.py                         ← 跨平台安装（macOS / Linux / Windows）
├── install.sh                         ← macOS / Linux 入口（找 python3 的薄封装）
├── install.ps1                        ← Windows 安装（调用 Python 安装器，注册 PowerShell hook）
├── docs/部门分享-知识库组件.md          ← 分享稿 + 演示脚本
└── components/
    ├── codebuddy/                     ← ①② 初始化 + 会话注入
    │   ├── settings.json                  Hook 注册（SessionStart）
    │   ├── kb-path.txt.template           vault 路径
    │   ├── kb-config.template.json        配置模板（initialized=false）
    │   ├── hooks/load-kb.py               闸门 + 注入（Python，跨平台）
    │   ├── hooks/load-kb.ps1              闸门 + 注入（PowerShell，Windows）
    │   ├── hooks/kb-context-path.txt      路由层相对路径（side-car）
    │   ├── hooks/kb-config-path.txt       配置文件绝对路径（side-car）
    │   └── rules/kb-usage.md              always_on 行为规则（含初始化闸门）
    ├── skills/                        ← ⑤ 技能层（9 个）
    │   ├── kb-init/                       基础初始化与代码知识 Plan 向导
    │   ├── kb-bootstrap/                  按代码生成初始知识库（plan 模式）
    │   ├── kb-ops/                        知识库 CRUD / 归档流程
    │   ├── kb-maintain/                   索引重建与门禁
    │   ├── kb-reconcile/                  配置变更后的结构对账与调整
    │   ├── code-kb-search/                代码知识检索
    │   ├── rules-excel-reader/            评审规则 Excel 解析
    │   ├── document-review/               按规则逐条评审
    │   └── sdd-export/                    转 SDD 格式
    ├── vault/                         ← ③④ 索引层 + 模板层
    │   ├── 00-索引/                       6 篇主控台
    │   └── 99-资产/_templates/            6 个模板
    ├── automation/                    ← ⑦ 自动化层
    │   ├── agent-tasks/                   agent 原生定时任务 prompt（默认）
    │   │   ├── README.md · kb-sync.md · daily-diary.md
    │   │   └── kb-audit.md · kb-bootstrap-refresh.md
    │   ├── nightly-common.ps1             CLI 执行器（互斥锁 / 退出码 / 回执）
    │   ├── hidden-run.vbs                 无窗口启动器
    │   ├── run_*.ps1                      5 个 CLI 任务入口
    │   ├── prompts/                       5 份 CLI 任务 prompt
    │   ├── check_vault_integrity.py       vault 污染巡检与自愈
    │   ├── check_workday.py               工作日判断
    │   ├── collect_daily.py               会话采集（喂日记）
    │   ├── kb_task.py                     跨平台 CLI 任务执行器（替代 nightly-common.ps1）
    │   ├── kb-sync-config.json.template   代码同步配置
    │   └── register-scheduled-tasks.ps1   计划任务注册（CLI 回退）
    ├── tools/                         ← 统一入口 / 配置 / 检索 / 写入 / 备份 / 升级 / 门禁
    │   ├── kb.py                          统一 CLI 入口（分发到下列工具）
    │   ├── kb_config.py                   配置读写与校验 / 对账（唯一入口）
    │   ├── kb_pointer_check.py            代码指针可达性校验
    │   ├── kb_search.py                   index 通道（FTS5 块级检索）
    │   ├── kb_write.py                    写入引擎（plan diff / 原子写 / 回滚 / 回收站）
    │   ├── kb_backup.py                   备份 / 校验 / 恢复
    │   ├── kb_upgrade.py                  配置版本迁移
    │   ├── kb_find.py                     先找笔记再回读原文（问题 → 笔记 → 证据）
    │   ├── kb_eval.py                     查询评测（Hit@K / MRR / 字节预算）
    │   ├── kb_cycle.py                    候选对账（漏报 / 暂缓 / 未分派 / 来源变化）
    │   ├── kb_memory.py                   项目记忆（inventory / remember / recall / review）
    │   ├── kb_queue.py                    候选捕获 / 分派 / 处置
    │   ├── kb_guide.py · kb_session.py · kb_schedule.py · kb_collect.py
    │   ├── migrate_local.py               旧 MCP 配置 → 本地通道迁移
    │   ├── kb_selftest.py                 组件自检（7 项）
    │   ├── check_gates.py                 G1–G9 治理门禁（Python 跨平台）
    │   ├── normalize_frontmatter.py       frontmatter 归一化（Python 跨平台）
    │   └── scan_sensitive.py              敏感残留扫描（交付前）
```

---

## 六、日常怎么用

### 6.1 写入知识库

> **受控写入**：`python _automation/tools/kb.py write plan --ops ops.json`
> 预览 diff 与 `planHash` → `kb.py write apply --ops ops.json --plan-hash <hash>`；
> 失败自动尝试回滚本次写入（冲突时请核对回执）；`delete` 进回收站（`kb.py write trash list|restore <txn>`）。
> 其它常用：`kb.py backup create|list|verify|restore`、`kb.py upgrade --apply`、
> `kb.py task run --task kb-sync`（跨平台定时执行）、`kb.py selftest`。

```text
1. 先读门面：项目「00-xxx-索引.md」→ 按「按场景找」表定位
2. 再读正文：定向读（`show --heading` / `--start/--end`），别整篇读
3. 再写：    `kb.py write` 或文件工具 改 / 建 / 追加
4. 写完必校验：`check_vault_integrity.py` + `kb_search.py outline` 标题树非空
5. 内容变更同步 updated；只调标签/格式则不动
```

### 6.2 检索

```text
index：kb.py find "<问题>" --rewrite "<检索词>" --current → show <path> / kb_search.py search "<唯一符号词>" --path ... --kind 现状 --state 生效
wiki ：kb_search.py search "<标题或描述词>" → show <path>
```

**禁止裸搜**：全库 grep 无 top-k、无路径过滤，体积不可控。
详细口径见 `00-索引/知识库架构.md` §3。

### 6.3 触发技能

| 说什么 | 走哪个 |
|---|---|
| 初始化 / 换库 / 改配置 / 加仓库 | `kb-init` |
| 生成初始知识库 / 补功能域 / 刷新项目知识 | `kb-bootstrap` |
| 归档文档 / 建笔记 / 查知识库 | `kb-ops` |
| 更新索引 / 重建索引 / 结构变了 | `kb-maintain` |
| 配置变了 / 出现 `[KB-CONFIG-PENDING]` / 配置 → 结构对账 | `kb-reconcile` |
| 查模块 / 接口 / 数据模型 / 业务流程 | `code-kb-search` |
| 读规则 Excel / 按规则评审 / 转 SDD | `rules-excel-reader` / `document-review` / `sdd-export` |

> ⚠️ **skill 加载率不可靠**（实测部分技能 85 会话加载 0 次）。
> 每次都要用的规则必须放**常驻层**（hook 注入 + `rules/kb-usage.md`）。

---

## 七、按需安排定时任务

### 7.1 选择引擎和授权范围

新项目默认关闭。可用 `python _automation/tools/kb.py guide --ask` 选择客户端原生调度或当前用户的 Windows 计划任务。任务配置、登记、真实运行和产出核实各有回执，详见 [任务调度](任务调度.md)。已存在的定制任务按原调度器维护，避免重复注册。

### 7.2 四个原有客户端模板

| 任务 | 建议频率 | 做什么 | 默认 |
|---|---|---|---|
| `kb-sync` | 工作日 22:00 | 核对已授权的提交，只更新有变更的功能域 | 关 |
| `daily-diary` | 每天 23:00 | 采集会话 → 按主题合并写日记 | 关 |
| `kb-audit` | 每天 01:00 | 审近期产出和所有未处置候选 | 关 |
| `kb-bootstrap-refresh` | 每月 1 日 03:00 | 重盘代码，补新增功能域 | 关 |

以上是完整部署保留的旧任务模板。新向导另提供五项独立选择，审核任务遍历所有日期的积压。已绑定的客户端任务要在客户端再次核对时间和启用状态。Windows 使用 `schedule status --live` 只读核对。

### 7.3 日记采集范围

- `sources` 决定采哪些工具的会话：`codex` / `codebuddy` / `ide` / `cli` / `workbuddy` / `wechat` / `manual`；
- `crossSession=true` 按主题合并（推荐），`false` 按会话分条；
- `scope=workspace` 避免把别的项目混进日记；
- **自动化任务自身的会话必须排除**（prompt 含 `check_workday.py` / `WORKDAY` / `plan_runner.py` / `lease`），
  否则日记会自我繁殖。

### 7.4 CLI 回退的退出码契约

| 码 | 含义 | 处置 |
|---|---|---|
| 0 | 成功 / 正常跳过 | 无需处理 |
| 2 | 环境缺失 | 修环境后 `-Force` |
| 3 | 等锁超时 | 等前序结束 |
| 4 | 执行异常 | 查日志后 `-Force` |
| 5 | 模型未配置 | 修配置 |
| 6 | 额度耗尽 / 限流 | 补额度 |
| 7 | 被强杀 / 无输出 | 查原因 |

非零退出必留回执：`_automation/state/last-run-status.json` + 日志。
**静默失败是最贵的故障。**

---

## 八、按代码生成初始知识库

由 `kb-bootstrap` 技能完成，**plan 模式**：先出计划，批准后才落笔。

### 8.1 项目知识库的接口（契约）

```text
<项目>/
├── 00-<项目>-索引.md          门面：定位 + 按场景找
├── 项目全景/项目概览.md        定位 / 边界 / 干系人 / 版本
├── 代码/
│   ├── 00-代码-索引.md         功能域清单 + 仓库清单
│   ├── 架构/代码架构总览.md
│   ├── 功能域/<域>.md          一个业务能力一篇
│   ├── 数据模型/00-数据模型-索引.md
│   └── 业务流程/<链路>.md
└── 需求/ 原型/ 决策/ 交付/      仅需求原型模式
```

每篇功能域笔记固定六节：**职责边界 / 入口 / 关键实现指针 / 数据读写 / 依赖 / 待确认**。

### 8.2 代码实现用指针，不复制

```markdown
| 能力 | 代码指针 | 说明 |
|---|---|---|
| 意图识别 | `aide:sample-service/src/main/java/com/bzx/aide/solon/IntentRecognizeService.java#recognize` | 调模型 + 工具循环 |
```

规则：

1. 三段式 `repo-id:相对路径#符号`，路径带扩展名、正斜杠；
2. 符号写类名/方法名，**不写行号**（行号必腐化）；
3. 单段代码块 ≤ 10 行；贴实现就违背了"指针"；
4. 指针可校验：

```powershell
python _automation/tools/kb_pointer_check.py
# exit 0 全部可达 / exit 2 有失效（--csv 导出清单）
```

### 8.3 流程

`P0 盘点 → P1 功能域切分 → P2 出计划（等批准）→ P3 门面优先生成 → P4 自检 → P5 报告`

批准范围记录为验收清单。`kb_config.py record-bootstrap --manifest <清单路径>` 检查标题与描述、功能域六节、代码指针和项目门面导航，通过才记录生成状态。加 `--check-only` 可只检查。

关键判断：**按业务能力切，不按目录切**；`controller` 下 30 个类不是 30 个域。
拿不准的进「待确认」，不猜。增量刷新只动有变更的域。

---

## 九、占位符表

`install.ps1` 在安装时替换；**JSON 文件按 JSON 转义插入**（Windows 路径的反斜杠不会破坏 JSON）。

| 占位符 | 含义 | 默认值 |
|---|---|---|
| `{{WORKSPACE}}` | 工作区根目录 | `-Workspace` |
| `{{VAULT}}` / `{{VAULT_NAME}}` | 知识库路径 / 目录名 | `-Vault` / 目录名 |
| `{{PROJECT}}` | 主项目名 | `-Project`，默认「我的项目」 |
| `{{REPO_ROOT}}` | 代码仓库根目录 | `-RepoRoot`，默认 `<workspace>/repos` |
| `{{SERVICE_NAME}}` / `{{WEB_APP_NAME}}` / `{{COMMON_LIB}}` | 后端 / 前端 / 公共库 | backend-service / frontend-web / common-lib |
| `{{BRANCH_FEATURE}}` / `{{BRANCH_HOTFIX}}` | 主线 / 热修分支 | feature/main / hotfix |
| `{{MODEL}}` / `{{CLI_EXE}}` | CLI 模型 / 可执行文件 | 保持占位，运行时确定 |

没给值的占位符**原样保留**——提醒你还有配置没做，而不是悄悄填假值。

---

## 十、关键设计约定（别改回去）

| # | 约定 | 原因 |
|---|---|---|
| 1 | `load-kb.ps1` 必须 **UTF-8 with BOM**；macOS/Linux 用 `load-kb.py` | PS 5.1 无 BOM 按 GBK 解析 → 中文路径乱码 → 注入空串且 `exit 0`，**规则从不生效**；Python 没有这个坑 |
| 2 | 从 `vault.dirs.index` 解析当前路由页目录 | 两个钩子共用目录配置，旧安装可按侧车路径兼容 |
| 3 | 路由层 ≤ 60 行 / ≤ 3,300 字节 | 每次会话都进上下文，超了挤占工作上下文 |
| 4 | 硬规则放常驻层，不放 skill | skill 加载率实测极低（85 会话 / 0 次） |
| 5 | 写入契约与检索闸门只有一份，其它地方只引用 | 两处必然打架 |
| 6 | 未初始化**不注入路由层** | 注入一份"可能不是你要的库"的规则，比不注入更危险 |
| 7 | 配置只经 `kb_config.py` 改 | 手改 JSON 必漏字段 / 类型错（`"false"` ≠ `false`） |
| 8 | JSON 占位符按 JSON 转义插入 | Windows 路径反斜杠会触发 `Invalid \escape`，配置直接读不出来 |
| 9 | **路径一律用 `/`**（侧车、文档命令、指针） | Windows 接受 `/`；macOS 只认 `/`。反斜杠只保留在 Windows 专属示例与正则里 |
| 10 | 安装器按平台选 hook 解释器 | Windows 可选 PS；macOS 默认 `python3`；两份 hook 行为一致 |
| 11 | 写 vault 必须写后校验 headings | 曾发生 7 篇笔记被写成单行 JSON，标题树与 frontmatter 全失效 |
| 12 | 巡检命中污染即自动还原 | 让同类问题当天自愈，不积累 |
| 13 | git 提交放脚本层，不让 Agent 自己 commit | 客户端常 deny `Bash(git commit:*)`，改动滞留而日志记「成功」 |
| 14 | 额度判定不裸匹配 `429` | 正文里讨论 429 会被误判成额度耗尽 |
| 15 | 活跃入口失效链接必修，历史留痕只报告 | 索引是活的，历史是死的，处置不同 |
| 16 | 定时任务按用户选择 | 用户可关闭调度、选择原生客户端或 Windows 计划任务 |
| 17 | 配置改动不自动改结构：靠对账基线 + hook 提示 + `reconcile` | 改配置与改知识库是两件事；没有提示就不会有人做迁移，差异会静默积累 |
| 18 | 检索后端（wiki/index）在初始化时选定 | 同一份知识库不允许双检索通道并存（避免排除区纪律被绕过）；v1.6 已移除 MCP 通道 |

---

## 十一、常见问题

| 现象 | 大概率原因 | 处置 |
|---|---|---|
| 新会话只看到 `[KB-INIT-GATE]` | 未初始化（设计如此） | 跑 `/kb-init` |
| 改了配置但 hook 摘要没变 | 会话未重启 / 配置未保存 | 重启会话；`kb_config.py summary` 核对 |
| `kb-config.json` 解析失败 | 手改坏 JSON（多见路径反斜杠） | 修正 JSON 或使用已有配置备份 |
| hook 报「文件找不到」 | ① `.ps1` 无 BOM；② `kb-path.txt` 错；③ `kb-context-path.txt` 错 | 依次排除；`.ps1` 存 **UTF-8 with BOM** |
| 配置仍是旧 `mcp` 通道 | v1.5 之前选过 Obsidian MCP | `python _automation/tools/kb.py migrate` 预览后 `--apply` 迁到本地 `index`/`wiki` |
| 门禁需本库白名单或目录例外 | 内置规则不含项目特例 | 写到 `_automation/gate-overrides.json`（`dirExclude` / `volWhitelist` / `kindByDir`），不要改 `check_gates.py`，否则升级会被覆盖 |
| `kb_search.py outline` 返回空标题 | 文件被 JSON 包裹污染 | `python _automation/check_vault_integrity.py --fix` |
| index 模式检索不到内容 | 未启用按需刷新或索引需重建 | `kb_search.py build`，并检查 `retrieval.index.db` |
| 指针校验全是失效 | 仓库路径错 / `id` 改过 | 核对 `codeSpaces.repos`；`id` 定下别改 |
| 定时任务配置了但没跑 | 只在配置里启用，客户端没建 | `automation_update list` 复核并回填 `automationId` |
| 定时任务 `END exit=0` 但没产出 | CLI 报错却 exit 0，或被强杀 | 看 `last-run-status.json`；`-Force` 补跑 |
| macOS：`python: command not found` | 系统只有 `python3` | 命令改用 `python3`，或 `alias python=python3` |
| macOS：hook 日志没有新增 | 客户端没重启 / settings 仍指向 PS hook | 按《升级与兼容》带原工作区及库路径预览，再重注册；确认 command 含 `load-kb.py` |
| macOS：旧 `check-gates.ps1` 跑不了 | 旧 PS 脚本依赖 PowerShell | 改用 Python 版 `check_gates.py`（默认路径）；装 pwsh 仅兼容旧调用 |
| 想一键验证组件是否正常 | — | 运行 `python _automation/tools/kb_selftest.py`（7 项自检，全 PASS 即正常） |
| macOS：日记采集为 0 条 | 会话目录不在候选根目录 | 看 `collect_daily.py` 的 `_platform_history_roots()`，补上实际路径 |
| 路径里出现 `\` 导致找不到文件 | 从 Windows 文档抄了反斜杠 | 统一改 `/`；配置里也必须是 `/` 或本机原生分隔符 |

### 交付前自检

```powershell
python components/tools/scan_sensitive.py .          # 敏感残留（0 = 已启用规则未命中）
python _automation/tools/kb_config.py validate       # 配置合法
python _automation/tools/kb_pointer_check.py         # 指针可达
```

---

## 十二、落地建议

1. 首次初始化先验证布局和检索。接入代码空间时，在同一轮确认生成计划；定时任务可以以后再启用。
2. **路由层第一版别写全**：目录 + 硬规则 + 5 个入口，其余下沉。
3. **索引篇数必须实测**：跑 `check_gates.py` 取真实数字再回填清单。
4. **技能按需长**：从「初始化 / 归档 / 检索」三个开始；新规则先问「是不是每次都要用」。
5. **不要把业务内容塞进包**：本包是骨架，内容留在各自 vault。
6. **代码知识宁少勿滥**：一个域一篇、六节齐全、指针可校验，比二十篇半成品有用。

---

## 十三、脱敏声明

- 本包**不含**：真实业务笔记、数据库凭据、内网 IP、邮箱、人名、内部 Git 地址、组织名、API Key。
- 路径 / 主机 / 凭据 / 人名 / 项目名统一替换为 `{{TOKEN}}` 或通用表述。
- 详见 `脱敏清单.md`；交付前再跑一次 `scan_sensitive.py`。
