# ============================================================
# 每晚 23:00「日记 + 工时草稿」任务的 CLI 无头执行器
# 由 Windows 任务计划程序调用（不依赖 IDE 窗口 / Agent Manager）
#
# 手动补跑：
#   powershell -ExecutionPolicy Bypass -File run_daily.ps1 -Date 2026-10-12
# 换模型（2026-10-30 起 CLI 全链路统一 MiniMax，一般不用换）：
#   额度备胎（换计费池，同厂商）：-Model {{MODEL_ALT}}
#   异厂兜底（自建 API 额度耗尽时）：-Model {{MODEL_ALT2}}
#
# 日志：_automation\logs\daily-<日期>.log（含渲染后的 prompt 快照）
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
        -TaskName 'daily' `
        -PromptFile (Join-Path $PSScriptRoot 'prompt-daily.md') `
        -Date $Date `
        -Model $Model `
        -PreSnapshotMessage ("auto(vault): 每日快照 {0}" -f $Date) `
        -PostCommitMessage ("auto(daily): {0} 日记与回执" -f $Date) `
        -Force:$Force)
