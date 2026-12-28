# ============================================================
# 01:00（周一~周六）「知识库迭代审核 + 提交」任务的 CLI 无头执行器
# 由 Windows 任务计划程序调用（不依赖 IDE 窗口 / Agent Manager）
#
# 定位：审「本轮 22:00 代码同步改动 + 23:00 会话变更提示」这一轮，
#       查过期 / 查写漏 / 查写错 / 查检索可达性，修能修的，再统一提交。
#       周日不跑（周日 03:00 走全量审核）。
#
# 与相邻任务的时序：
#   22:00 kb-sync      拉代码 → 更新代码知识笔记（不提交，产出留在工作区）
#   23:00 daily        写日记 + 产出知识变更提示队列（vault 外）
#   01:00 kb-audit-iter 审上述两者的产出 → 修能修的 → 脚本层统一提交
#   周日 03:00 kb-audit-full 全库全量体检（篇数以 check-gates.ps1 实测为准）
#
# 手动补跑：
#   powershell -ExecutionPolicy Bypass -File run_kb_audit_iter.ps1 -Date 2026-11-09
# 强制重跑（当日已有成功记录时）：
#   powershell -ExecutionPolicy Bypass -File run_kb_audit_iter.ps1 -Date 2026-11-09 -Force
#
# 日志：_automation\logs\kb-audit-iter-<日期>.log（含渲染后的 prompt 快照）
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
        -TaskName 'kb-audit-iter' `
        -PromptFile (Join-Path $PSScriptRoot 'prompt-kb-audit-iter.md') `
        -Date $Date `
        -Model $Model `
        -SkipWorkdayCheck `
        -PostCommitMessage ("auto(kb-audit-iter): {0} 迭代审核与提交" -f $Date) `
        -Force:$Force)
