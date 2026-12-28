---
name: kb-ops
version: 1.6.0
description: Use when the user asks to file/archive documents, create or query knowledge base notes, search the knowledge base, or update project information. Triggers on "归档"、"整理文档"、"创建笔记"、"查知识库"、"搜索知识"、"更新项目信息". Handles knowledge base CRUD via local search and Markdown writes.
---

> **唯一副本（2026-11-02 起）**：项目已收敛为**单一工作区** `{{WORKSPACE}}`，本文件即唯一权威副本，**无需再同步到别处**。
>
> 变更记录：v1.6.0 —— 组件只维护本地检索（`index` / `wiki`）与 Markdown 写入，移除 Obsidian MCP 通道；
> 写入契约与检索闸门统一在路由层 `00-索引/工作空间上下文.md` 硬规则第 1、6、8 条（CLI + IDE 双端注入）。
> 本技能保留**业务动作**（归档流程 / 目录速查 / 模板选择）与低频应急（污染还原）。

# kb-ops — 知识库操作技能

## 触发条件

当用户要求以下操作时使用此技能：

- 归档文档 / 整理文档
- 创建/更新知识库笔记
- 查询知识库内容
- 搜索特定知识
- 更新项目信息（人员、版本、里程碑）
- 输入 `/kb-ops` 显式调用

---

## 0. 参数契约在哪（不要在这里找）

**写入契约与检索闸门统一在路由层**：`00-索引/工作空间上下文.md` → 硬规则第 1、6、8 条
（本地受控写入、`--plan-hash`、检索过滤参数与默认不检索区）。本技能**不重复**这些细则 —— 两处都写必然出现两份口径。

> **每次调用都要用的规则必须放常驻层，不能放 skill。** 本技能只管业务动作。

### 本技能保留的应急项（低频，不在路由层）

- **发现写入污染先还原**：`python {{WORKSPACE}}/_automation/check_vault_integrity.py --fix`
  （备份在 `_automation/state/vault-integrity-backup/`），再继续业务动作。
  背景：2026-11-02 曾有 7 篇笔记被误写成单行 JSON（`{"content":"..."}`），导致标题树与 frontmatter 解析全失效。
- **改完结构查链接**：运行 `python {{WORKSPACE}}/_automation/tools/check_gates.py --strict`（G7 活跃入口断链 / G9 索引可达）。
- **配置仍是旧 `mcp` 或规则里还写 `vault_*`**：运行 `python {{WORKSPACE}}/_automation/tools/kb.py migrate` 预览迁移并列出残留入口，不直接覆盖定制规则。
- 目录结构已于 2026-10-30 重构为 **9 类**（见下表）；本技能 1.0.0 描述的「7 类结构」与 `09-Agent索引` 等旧编号**均已作废**。

---

## 操作流程

### A. 归档文档

```
1. 读取文档内容（docx/xlsx/pptx 用 officecli，不用通用文件工具）
2. 判断归属：子项目? 通用? 外部参考?
3. 提取版本号（四位格式 X.X.X.X）
4. 确定分类：需求/设计/计划与跟踪/评审与验收
5. 移动到对应物理目录
6. 评估是否提取知识到知识库（新功能/新规则/新方案 → 提取）
7. 如提取：按模板创建笔记，带标签和双向链接
8. 更新相关索引页
```

### B. 创建/更新笔记

读取 `vault.dirs` 与 `retrieval.mode`。两种本地模式均可用 `kb_search.py list` 定位，写入用 `kb.py write plan/apply` 或文件工具写入选定库的 Markdown，写后运行 `check_vault_integrity.py` 和 `kb_search.py outline <路径>`。

批量 / 离线 / 需要事务保证时用写入引擎：`python _automation/tools/kb.py write plan --ops ops.json` 预览 diff 与 planHash → `kb.py write apply --ops ops.json --plan-hash <hash>`；失败自动回滚；删除进回收站（`kb.py write trash list|restore <txn>`）。其余工具统一入口 `kb.py`（`selftest` / `backup` / `upgrade` / `task` / `reconcile` / `migrate`）。

```
1. 确定笔记所属目录（按 vault.dirs 和项目门面定位）
2. 按命名规范命名：{子项目名}-{主题}.md
3. 使用 _templates/ 中对应模板
4. 头部加 frontmatter（type/title/tags/created/updated）
5. 使用 [[双向链接]] 关联已有笔记
6. 末尾注明源文件路径（如有）
7. 更新相关索引页
```

### C. 查询知识库

Wiki 只匹配标题或描述；`index` 可查正文关键词与精确符号。两种本地模式均按 `kb_search.py show <门面路径>` → `kb_search.py search "<符号>" --path "<范围>/" -k 5` → `kb_search.py show <命中路径>` 查询，引用实际笔记路径。macOS 使用 `python3`。

```
1. `kb_search.py show <门面路径>` 读项目/主题门面，按「按场景找」定位
2. `kb_search.py search "<唯一符号或关键词>" --path "<范围>/" --kind 现状 --state 生效 -k 5`（或 `kb.py find "<问题>" --rewrite "<检索词>" --current` 先找笔记再回读）
3. `kb_search.py show <命中路径> --heading "A > B"` 或 `kb_search.py outline <路径>` 定向读
4. 返回结果时附上文件路径、行号和上下文；不用全库 grep，不读默认不检索区
```

### D. 更新项目信息

```
1. 按本地写入流程更新笔记，并按 B 节执行写后校验
2. 如影响全局（人员变动/新版本/仓库变更），同步更新 vault.dirs.index 下的工作空间上下文.md
3. 内容变更时同步更新该笔记 frontmatter 的 updated；仅调标签/格式则不动
```

### E. 版本日志维护

```
1. 新功能开发完成时：在对应版本的变更记录表中添加条目
2. 新版本启动时：在 10-项目/{{PROJECT}}/项目全景/版本日志/ 下新建 V{版本号}.md
3. 发版时：更新版本日志索引中的状态，填写发版检查项
4. 跨版本分析：按 C 节检索 "版本号 + 关键词" 快速定位变更
```

版本文件位置：

- 项目级：`10-项目/{{PROJECT}}/项目全景/版本日志/V{版本号}.md`
- 子项目级：在各子项目概览文件的「变更记录」段落中补充

### F. 涉及库表结构时

文档里的表名/字段名可能滞后（如 `{{TABLE_NAME}}` 只是改造方案里的**目标名**，现网表名可能不同）。
**以实际库为准**：用查库工具（`DESCRIBE <表>`）确认真实表名与字段后，再写文档。

---

## 知识库目录速查（7 个一级目录 · 2026-11 重构后）

| 目录 | 内容 |
|------|------|
| `00-索引/` | **六篇主控台**：工作空间上下文（Hook 注入，唯一必读）/ 知识库清单 / 代码仓库索引 / 项目清单 / 知识库架构 / 知识库目录规范 |
| `01-工作台/` | 运行时（**原地保留**）：项目仪表板、任务看板、待办总览、日记、纪要归档、审核报告、任务日志、**冻结（⛔ 默认隔离，各项目冻结内容统一收纳）** |
| `09-业务知识/` | **业务口径唯一权威源**（**原地保留**，跨项目引用；做任何业务前先读 `业务知识总述`） |
| `10-项目/{{PROJECT}}/` | 主项目：项目全景 / 代码（27 篇）/ 规则 / 方案 + 主题目录（工时管理·工单审核·文档审核·版本归档·周报生成·会议管理·任务提醒·AI工作报告·文档生成·看板与指标·画像分析） |
| `10-项目/{{PROJECT_B}}/` | 财政智能技术平台（设计与架构 / 验证过程 / {{PROJECT_D}} / 概览） |
| `10-项目/{{PROJECT_C}}/` | 政府客户智能体门户网站（产品与需求 / 设计与架构 / 安全与集成 / 部署与运维） |
| `10-项目/监控/` | 财政资金支付监控（规则体系 / 数据契约 / 误报画像 / 跑数手册 / Dify现况） |
| `20-经验/` | 跨项目经验（工程实践 / 协作规范 / 工具手册）+ **跨项目规范**（`文档归档与知识库维护指引` / `Obsidian知识库与AI协作实践分享`） |
| `90-独立项目/` | {{PROJECT_E}} / {{PROJECT_F}} / {{PROJECT_G}}（**默认排除**，不计入工时、不参与发版） |
| `99-资产/` | `_templates/` Templater 模板 + `_attachments/` 附件（app.json 已配置） |

> vault 根目录另有三个高频入口：`项目仪表板.md` / `任务看板.md` / `会议纪要.md`（刻意不放子目录）。

## 模板选择

| 场景 | 模板 |
|------|------|
| 功能设计/需求分析 | 模板-功能设计笔记.md |
| 会议记录 | 模板-会议纪要.md |
| Bug排查/问题处理 | 模板-问题排查记录.md |
| 技术选型/方案决策 | 模板-决策记录.md |
