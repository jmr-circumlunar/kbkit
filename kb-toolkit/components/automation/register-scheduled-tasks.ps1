# ============================================================
# register-scheduled-tasks.ps1 — 注册知识库夜间定时任务（Windows 任务计划程序）
#
# 为什么不用「直接执行 powershell.exe」：
#   直接跑会分配一个**可见控制台窗口**。一旦有人手贱把窗口关了，
#   所有子进程一起死（PowerShell 0xC000013A / Node 收到 SIGHUP），
#   且任务计划仍显示「成功」—— 静默失败，最贵的一种故障。
#   本包统一走 wscript.exe + hidden-run.vbs（GUI host，无控制台），
#   并把真实退出码透传回任务计划。
#
# 用法：
#   powershell -ExecutionPolicy Bypass -File register-scheduled-tasks.ps1 `
#       -BaseDir "<你的工作区>\_automation" -Vault "<你的工作区>\<你的知识库>"
#
#   -Remove  卸载全部已注册任务
#   -Tasks    只注册指定任务（默认全部）
# ============================================================

param(
    [Parameter(Mandatory = $true)][string]$BaseDir,
    [string]$Vault = '',
    [string[]]$Tasks = @(),
    [switch]$Remove
)

$ErrorActionPreference = 'Stop'

# 任务名 → 触发时间 / 脚本 / 星期
$TaskDefs = @(
    @{ Name = 'KB-代码同步与知识库更新(22-00)'; Script = 'run_kb_sync.ps1';      At = '22:00'; Days = 'Daily' }
    @{ Name = 'KB-会话整理与日记(23-00)';       Script = 'run_daily.ps1';       At = '23:00'; Days = 'Daily' }
    @{ Name = 'KB-工时草稿(23-30)';             Script = 'run_workhour.ps1';    At = '23:30'; Days = 'Daily' }
    @{ Name = 'KB-知识库迭代审核(01-00)';       Script = 'run_kb_audit_iter.ps1'; At = '01:00'; Days = 'Daily' }
    @{ Name = 'KB-知识库全量审核(周日03-00)';    Script = 'run_kb_audit_full.ps1'; At = '03:00'; Days = 'Weekly'; WeekDay = 'Sunday' }
)

if ($Tasks -and $Tasks.Count -gt 0) {
    $TaskDefs = @($TaskDefs | Where-Object { $Tasks -contains $_.Script -or $Tasks -contains $_.Name })
}

$runner = Join-Path $BaseDir 'hidden-run.vbs'
if (-not (Test-Path $runner)) {
    throw "找不到 hidden-run.vbs：$runner"
}

function Remove-Task([string]$name) {
    $t = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
    if ($t) {
        Unregister-ScheduledTask -TaskName $name -Confirm:$false
        Write-Host "[REMOVED] $name"
    }
}

if ($Remove) {
    foreach ($d in $TaskDefs) { Remove-Task $d.Name }
    Write-Host "`n全部任务已卸载。"
    exit 0
}

foreach ($d in $TaskDefs) {
    $scriptPath = Join-Path $BaseDir $d.Script
    if (-not (Test-Path $scriptPath)) {
        Write-Warning "跳过 $($d.Name)：找不到脚本 $scriptPath"
        continue
    }

    $action = New-ScheduledTaskAction `
        -Execute 'C:\Windows\System32\wscript.exe' `
        -Argument ("//nologo `"{0}`" `"{1}`"" -f $runner, $scriptPath) `
        -WorkingDirectory $BaseDir

    $trigger = $null
    if ($d.Days -eq 'Weekly') {
        $trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek $d.WeekDay -At $d.At
    }
    else {
        $trigger = New-ScheduledTaskTrigger -Daily -At $d.At
    }

    $settings = New-ScheduledTaskSettingsSet `
        -StartWhenAvailable `
        -AllowStartIfOnBatteries `
        -DontStopIfGoingOnBatteries `
        -MultipleInstances IgnoreNew `
        -ExecutionTimeLimit (New-TimeSpan -Hours 6)

    # 幂等：先卸载同名任务再注册
    Remove-Task $d.Name

    Register-ScheduledTask `
        -TaskName $d.Name `
        -Action $action `
        -Trigger $trigger `
        -Settings $settings `
        -Description ('知识库自动化任务，执行器：' + $scriptPath) `
        -Force | Out-Null

    Write-Host "[REGISTERED] $($d.Name)  @ $($d.At)  -> $($d.Script)"
}

Write-Host ""
Write-Host "已注册 $($TaskDefs.Count) 个任务。"
Write-Host "立即验证（用某个任务的执行器手动跑一次，看退出码与日志）："
Write-Host "  powershell -ExecutionPolicy Bypass -File `"$BaseDir\run_kb_sync.ps1`" -Date $(Get-Date -Format 'yyyy-MM-dd') -Force"
Write-Host "日志目录：$BaseDir\logs\"
