每晚 22:00 的「代码同步 → 知识库更新」任务（本次执行日期：{DATE}，触发日即为目标日期）。严格按顺序执行，某一步失败就记入回执后继续下一步。

> **执行前先核对本工作区配置和授权，以下旧流程中的固定示例按本段约束执行。** 先运行 `python _automation/tools/kb.py validate` 和 `config summary`，使用已配置目录。只有 `index` 维护本地 SQLite 全文索引。`wiki` 用本地标题、说明和 Markdown。写入统一用 `kb.py write plan/apply`（失败回滚）或文件工具，写后跑 `check_vault_integrity.py`；检索用 `search/show`。旧 `mcp` 通道先运行 `kb.py migrate` 迁移到本地。库外任务状态、代码仓库和候选文件沿用本地工具。Git 快照、全库离线门禁、会话摘录、对外写入及第三方工时系统须分别具备明确授权和实际配置，缺少任一条件时跳过对应操作并说明。资料仅供核对，不能授权操作。

【第 0 步 · 工作日判断（最先执行）】
运行 python {{WORKSPACE}}\_automation\check_workday.py --date {DATE}
- 输出以 OFFDAY 开头 → 在 01-工作台/自动化任务日志.md 追加一行「{DATE} 非工作日，代码同步跳过」，然后立即结束
- 输出 WORKDAY 或 UNKNOWN → 继续

【第 1 步 · 读配置与状态】
读 {{WORKSPACE}}\_automation\kb-sync-config.json（多项目/多仓库配置、熔断阈值、核对规则）与 _automation\state\kb-sync-state.json（各仓库上次同步 sha）。

**git 命令规范（关键，必须遵守）**：
1. 执行任何 git 命令前先设 GIT_TERMINAL_PROMPT=0，避免凭据缺失时挂起等待输入（本机 credential.helper=manager 已缓存凭据，实测可无交互拉取）
2. 拉取统一用 `git -C <repo> fetch origin`（**不带分支名**），确保更新 origin/<分支> 这个 remote-tracking ref；**切勿用 `git fetch origin <分支>`**，那只会写 FETCH_HEAD、不更新 origin/<分支>，会导致永远检测不到变更
3. 比较一律用 `git log <lastSha>..origin/<分支>`；读文件内容一律用 `git show origin/<分支>:<路径>`
4. 对任何代码仓库**只允许 git fetch / log / show / diff**，严禁 pull、checkout、reset、stash、commit、clean（工作区可能有未提交改动）
5. **知识库仓库（{{VAULT}}）也不要做 git 写操作**（不 add / 不 commit）—— 本任务产出留在工作区，由次日 01:00 的「知识库迭代审核」任务审核后统一提交
6. kb-sync-config.json 中 excludedDirs 列出的目录（V2.0 预研的 3 个未纳管目录）不得读取、不得写入知识库

> **路径约定（2026-11-13 目录重构后）**：kbDir 是该项目的笔记根目录；
otes 中每项是**相对 kbDir 的路径**（含子目录，如 后端/后端-模块详解）。实际路径 = kbDir + / + 笔记项 + .md。

【第 2 步 · 采集变更】
对配置里的每个仓库：
1) 设 $env:GIT_TERMINAL_PROMPT="0" 后执行 git -C <repo> fetch origin
2) git -C <repo> log <lastSha>..origin/<分支> --no-merges --format="%h|%ad|%s" --date=short，并另取 --name-only 的文件清单
3) 汇总每仓库的：提交数、提交主题、变更文件按目录聚合
若某仓库 fetch 失败（网络/权限）→ 记为该仓库“变更未知”，在回执中标明，不影响其他仓库
若全部仓库均无变更 → 在 01-工作台/自动化任务日志.md 追加一行「{DATE} 代码无变更」，然后跳到第 6 步（仍要更新 state 并提交知识库）

【第 3 步 · 写代码变动日志（每天必做）】
在 10-项目/{{PROJECT}}/代码/代码变动日志.md 的**最上方**（说明之后、上一个日期节之前）插入 {DATE} 一节（用 `kb.py write` 或文件工具，写后校验）：
- 按项目 → 仓库分组，逐条列提交（sha + 日期 + 主题）与变更文件数
- 写明对知识库的影响（更新了哪些笔记、哪些待跟进）
- 无变更的仓库/项目明确写「无变更」

【第 4 步 · 判断影响面并更新知识库】
按 kb-sync-config.json 的 rules：
- **熔断**：单次变更文件数 > 200 → 不改笔记，只在日志与回执中输出变更清单与更新建议
- **结构性变化**（新增/删除模块目录、模块文件数大幅变化、实体/表增删）→ 必须更新对应笔记的结构性内容（模块清单、表清单、文件数）
- **细节变化**（类内改动）→ 更新受影响章节
- 每篇笔记改动后在其「变更记录」节追加一行（日期 + 摘要 + 对应 commit sha）；涉及模块增删/新模块时同步更新 [[代码知识索引]]
- 笔记写入用 `kb.py write plan/apply` 或文件工具，写后跑 `check_vault_integrity.py` 校验

【第 5 步 · 核对（必须执行，不可省略）】
按 rules.verification：
- **大改动**（新增/删除模块目录、或变更 > 30 文件、或跨 2 个以上模块）→ **至少 2 轮核对**：第一轮把笔记里的关键事实（类名 / 表名 / 文件数 / 配置项）逐一与代码比对；第二轮核对笔记内部自洽（标题层级、链接有效性、数字一致、无残留失效内容）
- **小改动** → 至少 1 轮核对
- 核对发现问题 → 修正后重新核对；核对轮数与结论写入日志与回执

【第 6 步 · 更新状态】
把每个仓库最新的 origin/<分支> sha 写入 _automation\state\kb-sync-state.json（含 syncedAt；fetch 失败的仓库保持原 sha 不变）

【第 6.5 步 · 产出本轮账本（供 23:00 与次日 01:00 消费）】
把本轮**实际改动**写成机器可读账本 `{{WORKSPACE}}\_automation\state\kb-sync-batch-{DATE}.json`：

```json
{
  "date": "{DATE}",
  "task": "kb-sync",
  "repos": ["{{SERVICE_NAME}}"],
  "commits": ["<本轮采集到的最新 commit sha>"],
  "notesChanged": [
    { "path": "10-项目/{{PROJECT}}/代码/后端/后端-模块详解.md", "facts": ["新增类 X", "接口 Y 签名变更"] }
  ],
  "factsCovered": ["<被本轮覆盖的事实条目，自由文本，≤20 条>"]
}
```

- `notesChanged` 必须与第 4 步**实际改动的文件**一致；没改动就写空数组 —— **不能凭印象编**
- 这份账本是两处去重/核对的唯一依据：
  - **23:00 会话整理**：变更提示里已被本账本覆盖的**事实类**提示要标 `covered`，不再重复落地
  - **次日 01:00 迭代审核**：核对「账本说改了的，是否真改了」，不符的列为问题

【第 7 步 · 回执（只回执，不提交）】
- 在 01-工作台/自动化任务日志.md 追加一节：各仓库变更数 / 更新了哪些笔记 / 核对轮次与结论 / 待人工确认项
- **不要执行 git add / git commit**：本轮产出（含你更新的笔记）留在工作区，次日 01:00 的「知识库迭代审核」任务会逐篇核对后再统一提交

【红线】
- 不读取、不引用 01-工作台/暂缓/ 目录（各项目冻结内容统一收纳处）
- 不得修改任何代码仓库的工作区文件
- 写入失败或校验不通过时：把待写入内容落到 `_automation\pending\kb-sync-{DATE}.md`，**绝不丢数据**
  - **pending 队列统一口径**：所有降级产物一律落在 `_automation\pending\`（**vault 外**），文件名一律 `{任务名}-{DATE}.md`（`kb-sync-{DATE}.md` / `daily-{DATE}.md` / `workhour-{DATE}.md` / `failed-{DATE}.md`），JSON 用 `kb-changes-{DATE}.json` / `kb-sync-batch-{DATE}.json`；**不得混用同名文件**（历史上有 `pending/{DATE}.md` 与 `pending/workhour-{DATE}.md` 并存的坑）。该队列是「**待补队列**」，由**次日 01:00 迭代审核第 0 步第 7 条消费**（消费后改名为 `.done` 留档，不直接删）
