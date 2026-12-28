# ============================================================
# 周日 03:00「知识库全量审核 + 提交」任务的 CLI 无头执行器
# 由 Windows 任务计划程序调用（不依赖 IDE 窗口 / Agent Manager）
#
# 定位：审**全库**（篇数以 tools\check-gates.ps1 实测为准，2026-11-17 实测 920 篇），
#       分 12 批跑，覆盖迭代审核看不到的**历史遗留**：
#       孤儿笔记 / 全库跨层矛盾 / 全库 tag 污染 / 全部体积超限 / 全部断链。
#
# 修复边界：机械项（索引缺漏 / 计数过期 / 断链 / 字段补齐 / tags 清理）直接修；
#           业务结论类**只报告不改**；历史留痕目录（日记 / 审核报告 / 任务日志 /
#           冻结区 / 独立项目）**只统计不改写**。
#
# 批次与续跑（M4 定稿）：
#   批次文件路径**固定** state\full-audit-batch.json（不带日期，续跑键与执行日解耦）。
#   续跑单位 = **批次**（completed_batches，键 b01…b12，批次粒度 = 二级目录，
#   单批 ≤120 篇；09-业务知识/03-数据模型/表/ 的 429 篇按表名首 token 切 5 批）。
#   completed_files 每累积 100 条才追加写盘（不是每篇写一次）。
#   新一轮开始前，若旧文件 status=done → 先归档为 full-audit-batch-{batch_id}.json 再重置。
#
# 手动补跑：
#   powershell -ExecutionPolicy Bypass -File run_kb_audit_full.ps1 -Date 2026-11-08
#
# 日志：_automation\logs\kb-audit-full-<日期>.log（含渲染后的 prompt 快照）
# ============================================================
# 退出码：0 成功/正常跳过 · 2 环境缺失 · 3 等锁超时 · 4 执行异常 · 5 模型或CLI配置错 · 6 额度耗尽 · 7 被强杀或无输出
# 非零退出 → 自动写失败回执（state\last-run-status.json + 知识库任务日志失败节）

param(
    [string]$Date = (Get-Date).ToString("yyyy-MM-dd"),
    [string]$Model = "{{MODEL}}",
    [switch]$Force
)

$ErrorActionPreference = "Continue"
. (Join-Path $PSScriptRoot 'nightly-common.ps1')

exit (Invoke-NightlyTask `
        -BaseDir $PSScriptRoot `
        -TaskName 'kb-audit-full' `
        -PromptFile (Join-Path $PSScriptRoot 'prompt-kb-audit-full.md') `
        -Date $Date `
        -Model $Model `
        -SkipWorkdayCheck `
        -MaxWaitMinutes 240 `
        -PostCommitMessage ("auto(kb-audit-full): {0} 全量审核与提交" -f $Date) `
        -Force:$Force)
