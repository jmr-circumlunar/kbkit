---
name: kb-bootstrap
version: 1.0.0
description: Use during first-time kb-init with a confirmed code space, or when the user asks to generate or refresh project knowledge from actual code. Inventory the repository in Plan Mode, obtain approval, then write and verify knowledge notes with repo-id:path#symbol pointers.
---

# kb-bootstrap — 按代码空间生成初始知识库（plan 模式）

> 输入是 `kb-config.json` 的 `vault` + `codeSpaces`，输出是一套**可直接检索、可增量维护**的初始笔记。
> 核心纪律：**知识库描述「是什么、在哪、怎么走」，不复制「怎么实现」**。代码实现一律用指针。

## 0. 前置

1. `kb_config.py validate` 必须 exit 0（未初始化先跑 `kb-init`）。
2. `codeSpaces.enabled=false` 时走 **需求原型模式**（§5），不要硬造代码知识。
3. 按 `retrieval.mode` 写入：用 `kb.py write plan/apply` 或文件工具写选定库下的 Markdown，写后跑 `check_vault_integrity.py`。
4. **必须用 plan 模式**：先出计划、等批准、再落笔。客户端有 `ExitPlanMode` 就用它；
   没有就用一张「将创建 / 将更新 / 将不动」的清单让用户确认。
5. **命令与路径**：`python` 在 macOS/Linux 用 `python3`；路径统一 `/`。

## 1. 项目知识库的接口（先定契约，再写内容）

这套路径与章节是**契约**：后续增量维护、检索、审核都按它找东西。生成时不得随意改名。

```text
<projects>/<项目名>/
├── 00-<项目名>-索引.md              ← 项目门面（必须有）：一句话定位 + 按场景找的跳转表
├── 项目全景/
│   ├── 项目概览.md                  ← 定位 / 边界 / 干系人 / 版本 / 环境
│   └── 技术栈.md                    ← 语言 / 框架 / 中间件 / 部署形态（可并入概览）
├── 代码/
│   ├── 00-代码-索引.md              ← 代码知识门面：功能域清单 + 仓库清单
│   ├── 架构/
│   │   └── 代码架构总览.md           ← 仓库关系 / 分层 / 关键外部依赖
│   ├── 功能域/
│   │   └── <功能域>.md              ← 一个业务能力一篇（不是目录树一篇）
│   ├── 数据模型/
│   │   └── 00-数据模型-索引.md       ← 表/实体清单 + 指针
│   └── 业务流程/
│       └── <链路>.md                ← 端到端链路（入口 → 编排 → 落库 → 回写）
└── 需求/ · 原型/ · 决策/ · 交付/      ← 仅需求原型模式创建
```

### 1.1 功能域笔记的固定章节

每篇 `功能域/<域>.md` **必须**有这六节，缺一节就算未完成：

```markdown
## 一、职责边界      —— 一句话说清「做什么 / 不做什么」
## 二、入口          —— HTTP / 定时任务 / 事件 / CLI，各自指向指针
## 三、关键实现指针   —— 表格：能力 | 代码指针 | 一句话说明
## 四、数据读写       —— 读哪些表/实体、写哪些，指针到数据模型篇
## 五、依赖           —— 内部服务 / 外部系统 / 公共库
## 六、待确认         —— 读代码读不出来的：业务规则归属、历史包袱、口头约定
```

### 1.2 指针写法（唯一格式）

行内代码，三段式，`repo-id` 必须是 `codeSpaces.repos[].id`：

```markdown
| 能力 | 代码指针 | 说明 |
|---|---|---|
| 意图识别 | `aide:aide-service/src/main/java/com/bzx/aide/solon/IntentRecognizeService.java#recognize` | 调模型 + 工具循环 |
| 对话入口 | `aide:aide-service/src/main/java/com/bzx/aide/solon/controller/IntentChatController.java#intentChat` | 阻塞式接口 |
```

硬约束：

1. 路径**相对仓库根**、正斜杠、**带扩展名**；不要写 `src/main/java/.../Xxx.java` 之外的花哨写法。
2. 符号写**类名或方法名**，不要写行号（行号必腐化）。
3. **禁止**超过 10 行的代码块；贴一段实现就违背了"指针"的初衷。
4. 指针必须可被 `kb_pointer_check.py` 解析 —— 写完全库跑一次，失效的要么修，要么删。

## 2. 阶段化执行

### P0 盘点（只读，不写库）

对每个仓库：

| 要拿到 | 怎么拿 |
|---|---|
| 模块清单 | 顶层目录 + `pom.xml` 的 `<modules>` / `package.json` workspaces / `settings.gradle` |
| 入口 | 搜 `@RestController` `@RequestMapping` `@Scheduled` `main(` `@app.route` `router.` |
| 数据访问 | 搜 `@Mapper` `@TableName` `@Entity` `CREATE TABLE` `*.sql` `*.xml` mapper |
| 外部依赖 | `pom.xml` / `package.json` 依赖段 + 配置里的 `url:` / `host:` |
| 既有文档 | 仓库内 `README.md` / `docs/` / `*.md` —— **优先复用，别重复造** |

首次初始化只盘点用户确认的仓库。打开实际入口和关键路径，将技术栈、模块关系和数据流与源码或配置相互核对。用文件路径和符号解释计划依据。盘点产出**只进计划**，不写笔记。

### P1 功能域切分（这是全流程最容易做错的一步）

规则（按优先级）：

1. **按业务能力切，不按目录切。** `controller/` 下有 30 个类 ≠ 30 个功能域；
   "对话""审批""归档""报表"才是功能域。
2. 一个功能域 = 一条能对用户讲清的价值链：**入口 → 编排 → 数据 → 出口**。
3. 跨仓库的能力（前端页面 + 后端接口 + 公共库）**合成一个域**，指针分别指向各仓库。
4. 拿不准的**不要猜**：列进「候选域 · 待确认」，让用户裁定，不要自己合并或拆分。
5. 基础设施类（鉴权、日志、配置、公共组件）单独成一个域「平台与公共能力」，不要摊进业务域。

产出：功能域清单表（域 / 一句话职责 / 涉及仓库 / 预估指针数 / 置信度）。

### P2 出计划（停下来等批准）

计划必须能回答：**要建哪些文件、每个文件一句话目的、依据哪些代码、哪些地方拿不准**。

```markdown
## 将创建（N 篇）
| # | 路径 | 目的 | 依据 | 指针数 |
|---|---|---|---|---|
| 1 | 10-项目/X/00-X-索引.md | 项目门面 | 概览 | 0 |
...

## 将更新（M 篇）
...

## 将不动
（既有笔记 / 已有人工维护的概览页 —— 只补不覆盖）

## 待确认
1. 「XX」是独立域还是「YY」的子能力？
2. 仓库 Z 没有 README，部署形态需人工确认
```

展示完整计划后等待用户明确批准。确认基础初始化、确认仓库范围以及泛泛授权，都不等于批准写入这份代码笔记计划。如果范围有实质变化，展示修改后的计划并再次确认。

按批准范围保留一份工作区验收清单。用库内完整路径记录项目门面和本批笔记，每个功能域只给一篇主笔记标注 domain。已有内容完全保留的页面无需列入。

```json
{
  "entry": "10-项目/示例项目/00-示例项目-索引.md",
  "notes": [
    {"path": "10-项目/示例项目/00-示例项目-索引.md"},
    {"path": "10-项目/示例项目/代码/功能域/任务提交.md", "domain": "任务提交"}
  ]
}
```

### P3 生成（门面优先，逐篇写）

顺序固定，因为后一篇要链前一篇：

1. `00-<项目>-索引.md`（先立门面，哪怕内容少）
2. `项目全景/项目概览.md`
3. `代码/00-代码-索引.md`（功能域清单表）
4. `代码/架构/代码架构总览.md`
5. `代码/功能域/*.md`（按域逐个）
6. `代码/数据模型/00-数据模型-索引.md`
7. `代码/业务流程/*.md`（只写有明确入口的关键链路，3–5 条足够）

每篇 frontmatter 用统一字段：

```yaml
---
type: note
title: <标题>
description: <一句话说明笔记覆盖的能力、入口或排查场景，供纯 Wiki 检索>
kind: 现状            # 现状 / 设计 / 问题 / 参考
state: 生效
project: <项目名>
topic: 代码            # 代码 / 需求 / 原型 / 决策
source: 代码盘点
source_file: <主指针所在文件>
created: <今天>
updated: <今天>
---
```

写完必须用 `kb_search.py outline <路径>` 确认**标题树非空**，再跑 `check_vault_integrity.py`。

### P4 自检（不通过不许报完成）

```powershell
# 1) 指针可达性：文件存在 + 符号存在
python _automation/tools/kb_pointer_check.py --csv _automation/state/pointer-broken.csv
# 期望 exit 0；exit 2 说明有失效指针

# 2) 结构完整性（每次文件写入后）
python _automation/check_vault_integrity.py

# 3) 全文索引可检索（仅 Wiki + SQLite 模式）
python _automation/tools/kb_search.py build
python _automation/tools/kb_search.py search "<某个域的关键词>"

# 4) 验收本批笔记的元数据、六节、代码指针和项目导航
python _automation/tools/kb_config.py record-bootstrap --manifest _automation/state/kb-bootstrap-manifest.json --check-only
```

再人工过一遍三件事：

- 每篇功能域笔记六节齐全，没有空节；
- 项目门面能导航到每篇已批准的笔记，并用至少一个真实问题试查检索。纯 Wiki 要用标题或描述中的实际问题词验证；
- 回到源码核对入口、关键调用和状态变化。区分源码证实的事实与待确认的业务解释；
- **没有把整段代码贴进笔记**（搜一下 ``` 围栏数量）。

### P5 报告

批准范围的代码笔记已全部写入，P4 自检通过后，用 `kb_config.py record-bootstrap --manifest _automation/state/kb-bootstrap-manifest.json` 记录已生成的功能域。命令重新执行门槛检查，通过才登记时间并置 `bootstrap.done=true`。计划待批准、只完成部分或采用需求原型模式时，保留当前代码生成状态。

给用户的报告只讲四件事，不要复述文件内容：

1. **覆盖率**：识别到 N 个功能域 / 生成了 M 篇 / 指针 K 条（其中失效 0 条）
2. **置信度低的点**：需要在「待确认」章节里被裁定的问题清单
3. **没覆盖的部分**：哪些仓库/模块因缺少入口或文档被跳过
4. **下一步**：建议先人工补哪 3 篇（通常是索引页 + 项目概览 + 最大的那个功能域）

## 3. 增量刷新（不是每次全量重写）

`kb-bootstrap-refresh` 任务或用户再跑本技能时：

1. 读 `bootstrap.domains`（上次生成的功能域清单）与现有笔记；
2. 用 `git log --since=<上次生成日期>` 看各仓库改动集中在哪些模块；
3. **只更新受影响的域 + 新增域**；没动过的域不重写（避免把人工补充的内容冲掉）；
4. 指针批量失效时优先修指针，不要整篇重写；
5. 更新 `bootstrap.generatedAt` 与 `bootstrap.domains`。

## 4. 禁止事项

| 禁止 | 原因 |
|---|---|
| 复制实现代码进笔记 | 代码会变，笔记跟不上；指针才可校验 |
| 用目录名当功能域名 | `controller`/`service` 不是业务能力，检索时毫无意义 |
| 编造业务规则 | 读不出来的写进「待确认」，不要用"大概是"填空 |
| 覆盖已有人工维护的笔记 | 只补缺失章节，冲突时保留人工版本并在报告里点名 |
| 一次写几十篇不校验 | 写坏一篇的代价高于少写十篇 |
| 把 `01-工作台` 的运行时产物当源 | 日记/审核报告不是代码事实 |

## 5. 需求原型模式（无代码空间时）

`codeSpaces.enabled=false` 时生成：

```text
<projects>/<项目名>/
├── 00-<项目名>-索引.md
├── 需求/需求总述.md          ← 目标用户 / 痛点 / 范围边界 / 成功判据
├── 需求/需求清单.md          ← 编号 + 一句话 + 优先级 + 状态
├── 原型/原型说明.md          ← 页面/流程清单 + 原型文件位置（指针到原型目录，不是贴图）
├── 决策/决策记录.md          ← 关键取舍与理由
└── 交付/交付清单.md          ← 产物与验收口径
```

原型文件用**路径指针**（`[[原型/v1/index.html]]` 或相对路径），不要内嵌大段 HTML。
需求条目用 Tasks 格式，便于汇总到看板：

```markdown
- [ ] R-001 支持批量导入客户名单 ⏫ [project:: <项目名>]
```

## 6. 与其它技能的分工

| 场景 | 用哪个 |
|---|---|
| 首次配置组件和确认代码空间 | `kb-init` |
| **按代码生成初始知识库** | **本技能** |
| 日常归档文档 / 建单篇笔记 | `kb-ops` |
| 重构目录 / 重建索引 / 门禁 | `kb-maintain` |
| 查模块 / 接口 / 数据模型 | `code-kb-search` |
