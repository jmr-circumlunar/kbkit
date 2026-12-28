---
name: kb-reconcile
version: 1.0.0
description: 配置变更后的知识库结构对账与调整。会话出现 [KB-CONFIG-PENDING] 或 kb-config.json 变化（vault 布局/目录映射、检索通道、代码空间、定时任务、日记来源）时使用。
---

# kb-reconcile — 配置变更后的知识库结构对账

配置（`.codebuddy/kb-config.json`）是唯一真相源。**改配置 ≠ 知识库已跟着变**：
配置变了以后，知识库的目录、索引、定时任务、代码知识域可能还停在旧状态。
本技能负责把「配置 → 实际结构」的差异找出来，按确认后的计划调整。

## 触发

- 会话注入出现 `[KB-CONFIG-PENDING]`（hook 检测到配置自上次对账以来发生变化）；
- 用户修改了配置（`kb_config.py set / add-repo / remove-repo / set-task`）；
- 用户说「配置改了」「调整知识库」「结构跟着改」。

## 流程

### 1. 先看差异（只读检查）

```text
python _automation/tools/kb_config.py validate
python _automation/tools/kb_config.py reconcile            # 只看差异与影响，不改动
python _automation/tools/kb_config.py reconcile --json     # 给 Agent 解析
```

输出会列出：待对账域（`vault` / `retrieval` / `codeSpaces` / `automations` / `diary`）、
安全动作（建缺失目录、重建本地索引）与需要人工/Agent 判断的说明（`[NOTE]`）。

### 2. 按域处理（先给计划，再执行）

| 配置域 | 变化后要做什么 |
|---|---|
| `vault.path` | 换库：旧笔记留在原目录；确认新库已存在（或走 `initialize` 新建）后更新注入 |
| `vault.layout` / `vault.dirs` | 目录迁移：按新映射建目录、搬笔记、改 `[[链接]]`；`kb-maintain` 重建三层索引；**不要只改配置** |
| `retrieval.mode` / `retrieval.index` | `index`：重建本地索引（`--apply` 会自动重建）；切 `wiki`：确认旧 `index.db` 是否清理 |
| `codeSpaces` | 新增仓库 → `/kb-bootstrap` 生成对应代码知识域；移除仓库 → 停用并标注对应代码知识笔记（`state`），不再更新 |
| `automations` | 新增/改时间 → 在客户端创建/修改任务并回填 `automationId`；停用 → 删除或停用客户端任务 |
| `diary` | `sources` 变更 → 重探会话来源是否可读；`enabled=false` → 停用采集任务 |

### 3. 应用安全动作 + 更新基线

确认无误后运行：

```text
python _automation/tools/kb_config.py reconcile --apply
```

它只自动做机械安全的事：补建缺失目录、按新通道重建本地索引、写对账快照与回执
（`_automation/state/config-reconcile.json` / `reconcile-receipt.json`）。
**结构迁移**（搬目录、改链接、生成/停用代码知识）由 Agent 按上表在用户确认后执行，
完成后同样以 `reconcile --apply` 收口（清掉 `[KB-CONFIG-PENDING]`）。

### 4. 校验

```text
python _automation/tools/kb_config.py validate
python _automation/tools/kb_search.py build      # index 模式
python _automation/check_vault_integrity.py
```

## 纪律

- 先检查后应用；不跳过差异直接 `--apply`。
- 不自动移动/删除笔记；目录重排与代码知识停用必须经用户确认。
- 只改配置不跑对账 = 知识库仍是旧结构；只跑对账不改配置 = 无变化可对。
