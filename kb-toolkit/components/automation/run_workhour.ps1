# ============================================================
# 23:30「工时草稿」任务的 CLI 无头执行器
# 由 Windows 任务计划程序调用（不依赖 IDE 窗口 / Agent Manager）
#
# 定位：**产出在 {{HR_SYSTEM}}，回执在知识库** —— 读当天日记 → 生成 {{HR_SYSTEM}} 工时填报草稿（主产出流向 {{HR_SYSTEM}} 系统）。
#       它**不是「与知识库无关」**：会改两个 vault 文件 ——
#         01-工作台/自动化任务日志.md 的回执节 + 当日日记的「## 工时填报」节。
#       因此它属于知识库链路的下游一环（只是**主产出不落知识库**）。
#
# 为什么独立成任务（与 23:00 会话整理分开）：
#   ① 产出物不同（工时 → {{HR_SYSTEM}}；日记与变更提示 → vault）
#   ② 职责单一（知识库链路失败不拖累工时填报，反之亦然）
#   ③ 硬顺序 23:00 → 23:30（工时读的是**已写好的日记**；日记缺 `## 工作明细` 则跳过并告警）
#
# 工作日预判：不加 -SkipWorkdayCheck —— 非工作日由脚本层直接跳过，不消耗模型调用。
#
# 手动补跑：
#   powershell -ExecutionPolicy Bypass -File run_workhour.ps1 -Date 2026-10-12
#
# 日志：_automation\logs\workhour-<日期>.log（含渲染后的 prompt 快照）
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
        -TaskName 'workhour' `
        -PromptFile (Join-Path $PSScriptRoot 'prompt-workhour.md') `
        -Date $Date `
        -Model $Model `
        -Force:$Force)
# ⚠ 不做收尾提交（2026-11-16 改）：本轮写进 vault 的「日记 ## 工时填报」与「任务日志回执」
#    留在工作区，由次日 01:00 迭代审核统一提交。
#    原因：原来它带 PostCommitMessage，在 23:30 就把工作区提交干净了，
#          导致 01:00 审核的「未提交改动」范围恒为空 —— 审核等于空转。
