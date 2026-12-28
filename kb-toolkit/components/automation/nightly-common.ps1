# ============================================================
# 夜间定时任务公共执行器（CLI 无头，不依赖 IDE 窗口 / Agent Manager）
#
# 设计要点（2026-10-13 落地）：
#  1) 不依赖 IDE：直接调 codebuddy CLI，绕开 IDE 自动化「排队等 Agent Manager bridge」
#     导致的必然超时（2026-10-12 22:00/23:00 两次失败的真实原因）。
#  2) 默认沿用客户端权限。旧部署高权限、Git 快照和自动修复各自单独授权。
#  3) 工作日预判前置到脚本层：非工作日直接跳过，不消耗模型调用。
#     退出码 1 的 OFFDAY 视为「正常跳过」，本脚本返回 0，避免任务计划误报失败。
#  4) 互斥锁：22:00 与 23:00 两个任务串行，避免并发写知识库 / git 冲突。
#  5) 中文 prompt 走 stdin 管道，显式置 UTF-8，避免 GBK 控制台把中文喂坏。
#
# 退出码契约（2026-11-14 补全；此前只写了 0/2/3/4，实际还会返回 5/6/7）：
#   0 = 成功或正常跳过（OFFDAY / DUP-SKIP）      → 无需处理
#   2 = 环境缺失（prompt 文件不在 / 找不到 CLI）  → 修环境后 -Force 补跑
#   3 = 等锁超时（另一任务占用中）                → 等前序任务结束后补跑
#   4 = 执行异常（抛错 / 未能收尾 END）          → 查日志后 -Force 补跑
#   5 = 模型未配置或 CLI 配置错误                → 修配置后 -Force 补跑
#   6 = 额度耗尽或限流（429）                   → 补额度后 -Force 补跑
#   7 = 进程被强杀（SIGHUP/控制台关闭）或无输出  → 查强杀原因后 -Force 补跑
#   其他 = codebuddy 自身退出码
# ⚠ 非零退出由 finally 统一兜底写失败回执（此前 5/6/7 在知识库里零回执）：
#   _automation/state/last-run-status.json   机器可读，下一个任务启动时会读它并提示
#   01-工作台/自动化任务日志.md 的失败节       人可读；写不进去则降级到 pending\failed-{DATE}.md
# ============================================================

function Write-NightlyLog {
    param([string]$LogFile, [string]$Message)
    $line = "[{0}] {1}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Message
    Add-Content -Path $LogFile -Value $line -Encoding UTF8
    Write-Host $line
}

function Resolve-CodeBuddyExe {
    $candidates = @(
        '{{CLI_EXE}}',
        '{{CLI_EXE_ALT}}'
    )
    foreach ($c in $candidates) { if (Test-Path $c) { return $c } }
    $found = Get-Command codebuddy.cmd -ErrorAction SilentlyContinue
    if ($found) { return $found.Source }
    return $null
}

function Test-ModelConfigured {
    # 预检自定义模型是否在 models.json 中配好 url。
    # 背景（2026-10-20）：用户改了 models.json 的模型 id，脚本仍写死旧 id，
    # CLI 打印 "has no endpoint url configured" 后**以 0 退出**，任务空跑却被记成成功。
    param([string]$Model)

    if ($Model -notmatch '^custom-local:') {
        return @{ ok = $true; msg = "非 custom-local 模型（$Model），跳过预检" }
    }

    $modelsPath = Join-Path $env:USERPROFILE '.codebuddy\models.json'
    if (-not (Test-Path $modelsPath)) {
        return @{ ok = $true; msg = "未找到 $modelsPath，跳过预检" }
    }

    try {
        $cfg = Get-Content $modelsPath -Raw -Encoding UTF8 | ConvertFrom-Json
    }
    catch {
        return @{ ok = $true; msg = "models.json 解析失败（$($_.Exception.Message)），跳过预检" }
    }

    $id = $Model -replace '^custom-local:', ''
    $hit = @($cfg.models) | Where-Object { $_.id -eq $id } | Select-Object -First 1
    $allIds = (@($cfg.models) | ForEach-Object { $_.id }) -join ', '

    if (-not $hit) {
        return @{ ok = $false; msg = "models.json 中无 id=$id（现有：$allIds）" }
    }
    if (-not $hit.url) {
        return @{ ok = $false; msg = "models.json 中 id=$id 缺少 url 字段" }
    }
    return @{ ok = $true; msg = "id=$id url=$($hit.url)" }
}

# ============================================================
# vault 仓库的 git 操作（2026-11-09 新增）
# ============================================================
# 脚本层仅在旧部署另行允许快照时执行 Git 操作。
function Get-KbNightlyConfig {
    param([Parameter(Mandatory = $true)][string]$BaseDir)
    $workspace = Split-Path -Parent $BaseDir
    $cfg = Join-Path $workspace '.codebuddy\kb-config.json'
    $pointer = Join-Path $workspace '.codebuddy\hooks\kb-config-path.txt'
    if ($env:KB_CONFIG) { $cfg = $env:KB_CONFIG }
    elseif (Test-Path -LiteralPath $pointer -PathType Leaf) {
        $chosen = [System.IO.File]::ReadAllText($pointer, [System.Text.Encoding]::UTF8).Trim()
        if ($chosen) { $cfg = $chosen }
    }
    try {
        $data = [System.IO.File]::ReadAllText($cfg, [System.Text.Encoding]::UTF8) | ConvertFrom-Json -ErrorAction Stop
        if ($data.retrieval.mode -in @('wiki','index') -and $data.vault.path) { return $data }
    } catch { }
    return $null
}

function Get-VaultRepoPath {
    <#
      解析知识库 vault 的 git 仓库路径。
      来源：<工作空间>/.codebuddy/kb-path.txt（UTF-8，可能带 BOM）
    #>
    param([Parameter(Mandatory = $true)][string]$BaseDir)

    $workspace = Split-Path -Parent $BaseDir
    $kbPathFile = Join-Path $workspace '.codebuddy\kb-path.txt'
    if (Test-Path $kbPathFile) {
        $raw = [System.IO.File]::ReadAllText($kbPathFile, [System.Text.Encoding]::UTF8).Trim()
        # 去掉可能的 BOM 与尾随换行
        $raw = $raw.TrimStart([char]0xFEFF).Trim()
        if ($raw) { return $raw }
    }
    return (Join-Path $workspace '{{VAULT_NAME}}')
}

function Invoke-VaultGit {
    <#
      在 vault 仓库执行一条 git 命令，返回 @{ ok; code; out }。
      只读操作用于取基线 sha；写操作仅限 add / commit。
    #>
    param(
        [Parameter(Mandatory = $true)][string]$Vault,
        [Parameter(Mandatory = $true)][string[]]$GitArgs
    )

    $env:GIT_TERMINAL_PROMPT = '0'
    $out = (& git -C $Vault @GitArgs 2>&1 | Out-String).Trim()
    $code = $LASTEXITCODE
    return @{ ok = ($code -eq 0); code = $code; out = $out }
}

function Invoke-VaultSnapshot {
    <#
      前置快照：把当前工作区状态先提交成一个 commit，作为「当日变更」的时间轴基线。
      返回快照前的 HEAD sha（= 基线点），供后续 diff 使用。
    #>
    param(
        [Parameter(Mandatory = $true)][string]$Vault,
        [Parameter(Mandatory = $true)][string]$Message,
        [Parameter(Mandatory = $true)][string]$LogFile
    )

    if (-not (Test-Path (Join-Path $Vault '.git'))) {
        Write-NightlyLog $logFile ("vault snapshot SKIP：{0} 不是 git 仓库" -f $Vault)
        return $null
    }

    $head = Invoke-VaultGit -Vault $Vault -GitArgs @('rev-parse', 'HEAD')
    if (-not $head.ok) {
        Write-NightlyLog $logFile ("vault snapshot WARN：取 HEAD 失败（{0}）" -f $head.out)
        return $null
    }
    $base = $head.out

    [void](Invoke-VaultGit -Vault $Vault -GitArgs @('add', '-A'))
    $commit = Invoke-VaultGit -Vault $Vault -GitArgs @('commit', '-m', $Message)
    if ($commit.ok) {
        Write-NightlyLog $logFile ("vault snapshot OK：{0}（基线 {1}）" -f $Message, $base.Substring(0, [Math]::Min(8, $base.Length)))
    }
    elseif ($commit.out -match 'nothing to commit|working tree clean|no changes added') {
        Write-NightlyLog $logFile ("vault snapshot：工作区干净，无需快照（基线 {0}）" -f $base.Substring(0, [Math]::Min(8, $base.Length)))
    }
    else {
        Write-NightlyLog $logFile ("vault snapshot FAIL：{0}" -f $commit.out)
    }
    return $base
}

function Invoke-VaultCommit {
    <#
      收尾提交：把本轮任务（含审核修正）产出的全部改动提交。
      无变更时静默跳过；有变更时提交成功返回新 sha。
    #>
    param(
        [Parameter(Mandatory = $true)][string]$Vault,
        [Parameter(Mandatory = $true)][string]$Message,
        [Parameter(Mandatory = $true)][string]$LogFile
    )

    if (-not (Test-Path (Join-Path $Vault '.git'))) {
        Write-NightlyLog $logFile 'vault commit SKIP：vault 不是 git 仓库'
        return @{ ok = $true; sha = $null; skipped = $true }
    }

    [void](Invoke-VaultGit -Vault $Vault -GitArgs @('add', '-A'))
    $commit = Invoke-VaultGit -Vault $Vault -GitArgs @('commit', '-m', $Message)

    if ($commit.ok) {
        $sha = (Invoke-VaultGit -Vault $Vault -GitArgs @('rev-parse', 'HEAD')).out
        Write-NightlyLog $logFile ("vault commit OK：{0} -> {1}" -f $Message, $sha.Substring(0, [Math]::Min(8, $sha.Length)))
        return @{ ok = $true; sha = $sha; skipped = $false }
    }
    if ($commit.out -match 'nothing to commit|working tree clean|no changes added') {
        Write-NightlyLog $logFile 'vault commit：工作区无变更，无需提交。'
        return @{ ok = $true; sha = $null; skipped = $true }
    }
    Write-NightlyLog $logFile ("vault commit FAIL：{0}" -f $commit.out)
    return @{ ok = $false; sha = $null; skipped = $false }
}

function Test-QuotaError {
    <#
      判定输出里是否真的有「模型额度耗尽 / 限流」。
      背景（2026-11-09）：原实现整段匹配裸 '429'，导致模型正文里讨论
      「429 里带的是 2062（Plan 额度）」这种技术内容时被误判成额度耗尽，
      2026-11-06 的 kb-sync 因此被错判 exit=6（实际产出全部成功）。
      修正：严格模式只认明确表述；裸 429 只在「含错误词的行」里才算数。
    #>
    param([Parameter(Mandatory = $true)][AllowEmptyString()][string]$Tail)

    if (-not $Tail) { return $false }
    $lines = @($Tail -split "`r?`n")

    # ① 严格模式：明确的 429 / 额度表述
    $strict = '(?i)(429\s*Too\s*Many\s*Requests|HTTP/\d(\.\d)?\s+429|status[\s_]*(code)?[\s:=]*429|error[\s_]*(code)?[\s:=]*429|code[\s:=]*429|^\s*429\s*$|too\s+many\s+requests|quota exceeded|insufficient\s+\w*\s*balance|用量上限|(Token\s*Plan.{0,40}(limit|quota|exhaust|exceed|额度|上限|超限))|((limit|quota|exhaust|exceed|额度|上限|超限).{0,40}Token\s*Plan))'
    foreach ($l in $lines) {
        if ($l -match $strict) { return $true }
    }

    # ② 宽松模式：裸 429 只在「像错误的一行」里才算数
    $errLines = $lines | Where-Object { $_ -match '(?i)\b(error|fatal|failed|failure|exception|denied|refused|unauthorized)\b' }
    foreach ($l in $errLines) {
        if ($l -match '(?<![\d-])429(?![\d-])') { return $true }
    }
    return $false
}

function Test-CliKilledBySignal {
    <#
      检测本轮 CLI 是否被系统信号强杀（SIGHUP / SIGTERM / SIGINT）。
      背景（2026-11-12）：2026-11-11 22:31 CLI 收到 SIGHUP（Windows 控制台关闭），
      它**以 code=0 退出**，只看 $LASTEXITCODE 会记成 END exit=0 的「假成功」，
      次日 DUP-SKIP 就会把没产出的日期静默跳过（与 2026-10-28 的 429 事故同类）。
      CLI 把这类事件写在自己的日志里（[ProcessExit] signal | reason=SIGHUP），stdout 里通常没有，
      所以这里直接读 CLI 日志文件，并按「时间戳 >= 本轮开始时间」过滤，避免误判当天早先的记录。
    #>
    param(
        [Parameter(Mandatory = $true)][datetime]$Since,
        [string]$WorkspaceLeaf = ''
    )

    $dirs = @(
        (Join-Path $env:USERPROFILE ('.codebuddy\logs\{0}' -f $Since.ToString('yyyy-MM-dd'))),
        (Join-Path $env:USERPROFILE ('.codebuddy\logs\{0}' -f (Get-Date).ToString('yyyy-MM-dd')))
    ) | Select-Object -Unique

    foreach ($dir in $dirs) {
        if (-not (Test-Path $dir)) { continue }
        try {
            $files = @(Get-ChildItem $dir -File -Filter *.log -ErrorAction SilentlyContinue |
                       Where-Object { $_.LastWriteTime -ge $Since.AddSeconds(-10) })
            # 优先只看本工作区的日志；找不到再退回全部，避免别的任务的信号事件误判
            if ($WorkspaceLeaf) {
                $own = @($files | Where-Object { $_.Name -like "$WorkspaceLeaf*" })
                if ($own.Count -gt 0) { $files = $own }
            }
            foreach ($f in $files) {
                $hits = @(Select-String -Path $f.FullName -Pattern '\[ProcessExit\]\s*signal\s*\|\s*reason=(SIGHUP|SIGTERM|SIGINT)' -AllMatches -ErrorAction SilentlyContinue)
                foreach ($h in $hits) {
                    if ($h.Line -match '\[(\d{4}/\d{2}/\d{2} \d{2}:\d{2}:\d{2}\.\d+)\]') {
                        $t = [datetime]::ParseExact($Matches[1], 'yyyy/MM/dd HH:mm:ss.fff', [System.Globalization.CultureInfo]::InvariantCulture)
                        if ($t -ge $Since.AddSeconds(-10)) { return $true }
                    }
                }
            }
        } catch { }
    }
    return $false
}

# ============================================================
# 失败回执：任一非零退出都必须「可见」
#   1) 机器可读 → _automation/state/last-run-status.json（下一个任务启动时读它）
#   2) 人可读   → 知识库 01-工作台/自动化任务日志.md 的失败节
#      （文件不可写时降级 → _automation/pending/failed-{DATE}.md）
# 2026-11-14 落地：此前 exit 5/6/7 在 vault 里零回执，夜里无人值守时
#   「昨夜失败了」只有翻 logs/ 才知道 —— 静默失败是最贵的故障。
# ============================================================
# ============================================================
# 2026-11-18 新增：SessionStart hook 健康自检（防「静默失效」复发）
#
# 背景（实测）：`.codebuddy\hooks\load-kb.ps1` 因文件**无 UTF-8 BOM**，被
#   Windows PowerShell 5.1 按 GBK 解析 → 脚本内中文字面量（"00-索引\..."）乱码
#   → 找不到上下文文件 → additionalContext 输出空串 → exit 0 不报错
#   → 路由层硬规则（默认不检索区 / 禁裸搜 / 原文复核）**从未进入任何会话**
#   → 约束「写了很久却从不生效」，且无人察觉。
#
# 本自检的职责：同类静默失效一旦复发，当晚写进 state\kb-hook-health.json，
#   由 01:00 迭代审核读出并列入「待人工确认」→ 人工可见。
#   刻意**不影响任务退出码**：hook 坏了不等于本轮知识库任务失败。
# ============================================================
function Test-KbHookHealth {
    param([string]$BaseDir)
    $r = [ordered]@{ checkedAt = (Get-Date).ToString('s'); ok = $true; status = 'unknown'; detail = ''; hookLog = '' }
    try {
        $wsRoot = Split-Path -Parent $BaseDir
        $hookLog = Join-Path $wsRoot '.codebuddy\kb-hook-log.txt'
        $r.hookLog = $hookLog
        if (-not (Test-Path $hookLog)) {
            $r.ok = $false; $r.status = 'missing'; $r.detail = "hook log not found: $hookLog"
            return $r
        }
        $lines = @(Get-Content -Path $hookLog -Encoding UTF8 -ErrorAction SilentlyContinue | Where-Object { $_.Trim() -ne '' })
        if ($lines.Count -eq 0) {
            $r.ok = $false; $r.status = 'empty'; $r.detail = 'hook log empty'
            return $r
        }
        # 取最后一个 [START]..[END] 区块（SUCCESS 行写在 [END] **之前**，
        # 只取 [END] 及其之后会漏掉它 —— 2026-11-18 首版实现即栽在这里）
        $startIdx = -1; $endIdx = -1
        for ($i = $lines.Count - 1; $i -ge 0; $i--) {
            if ($endIdx -lt 0 -and $lines[$i] -match '\[END\]') { $endIdx = $i }
            if ($lines[$i] -match '\[START\]') { $startIdx = $i; break }
        }
        $block = if ($startIdx -ge 0 -and $endIdx -ge $startIdx) { @($lines[$startIdx..$endIdx]) } else { @($lines) }
        $joined = ($block -join ' | ')
        if ($joined -match 'SUCCESS') { $r.status = 'healthy' }
        else {
            $r.ok = $false; $r.status = 'failed'
            $hit = @($block | Where-Object { $_ -match 'WARNING|ERROR' }) | Select-Object -Last 1
            $r.detail = if ($hit) { [string]$hit } else { $joined }
        }
        # 超过 48 小时没有新记录 → hook 可能已不再被触发
        $ageH = ((Get-Date) - (Get-Item $hookLog).LastWriteTime).TotalHours
        if ($ageH -gt 48) {
            $r.ok = $false; $r.status = 'stale'
            $r.detail = ("hook log not updated for {0:N1} hours (last write {1})" -f $ageH, (Get-Item $hookLog).LastWriteTime)
        }
    }
    catch {
        $r.ok = $false; $r.status = 'exception'; $r.detail = $_.Exception.Message
    }
    return $r
}

function Write-KbHookHealth {
    param([string]$BaseDir, $Health)
    try {
        $stateDir = Join-Path $BaseDir 'state'
        if (-not (Test-Path $stateDir)) { New-Item -ItemType Directory -Force -Path $stateDir | Out-Null }
        $json = ($Health | ConvertTo-Json -Depth 4)
        [System.IO.File]::WriteAllText((Join-Path $stateDir 'kb-hook-health.json'), $json, (New-Object System.Text.UTF8Encoding($false)))
        return $true
    }
    catch { return $false }
}

function Write-FailureReceipt {
    param(
        [Parameter(Mandatory = $true)][string]$BaseDir,
        [Parameter(Mandatory = $true)][string]$TaskName,
        [Parameter(Mandatory = $true)][string]$Date,
        [Parameter(Mandatory = $true)][int]$ExitCode,
        [string]$Reason = '',
        [string]$LogPath = '',
        # 2026-11-17：原实现把 vault 路径**写死**为 {{VAULT}} ——
        # 换工作空间（或做隔离回归测试）时，失败回执会写进**另一个 vault**（实测污染了真实 vault）。
        # 改为由调用方传入解析出来的 $vault（Get-VaultRepoPath），不再写死。
        [string]$Vault = ''
    )
    $semantic = switch ($ExitCode) {
        2 { '环境缺失（prompt 文件或 CLI 不可用）' }
        3 { '等锁超时（另一任务占用中）' }
        4 { '执行异常（未收尾 / 抛错）' }
        5 { '模型未配置或 CLI 配置错误' }
        6 { '额度耗尽或限流' }
        7 { '进程被强杀或无任何输出' }
        default { "未分类（$ExitCode）" }
    }
    $needRerun = if ($ExitCode -in 5,6,7) { '需人工处置后用 -Force 补跑' } elseif ($ExitCode -eq 3) { '等前序任务结束后自动补跑' } else { '需人工处置后用 -Force 补跑' }

    # 1) 机器可读状态
    try {
        $stateDir = Join-Path $BaseDir 'state'
        New-Item -ItemType Directory -Force -Path $stateDir | Out-Null
        $payload = [pscustomobject]@{
            task       = $TaskName
            date       = $Date
            exitCode   = $ExitCode
            semantic   = $semantic
            reason     = $Reason
            log        = $LogPath
            needRerun  = $needRerun
            failedAt   = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')
        }
        [System.IO.File]::WriteAllText((Join-Path $stateDir 'last-run-status.json'), ($payload | ConvertTo-Json -Depth 5), (New-Object System.Text.UTF8Encoding($false)))
    } catch { }

    # 2) 人可读回执 → 知识库任务日志；写不进去则降级到 pending 队列
    $body = @"
## $Date（$TaskName）任务失败

- 任务：$TaskName
- 退出码：$ExitCode —— $semantic
- 原因：$Reason
- 日志：$LogPath
- 处置：$needRerun
- 时间：$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')

> 本节由脚本层自动写入（失败可见性）。下一个任务启动时会读 `_automation/state/last-run-status.json`，并在回执中提示上一轮失败。
"@
    $vaultLog = if ($Vault) { Join-Path $Vault '01-工作台\自动化任务日志.md' }
                 else { '{{VAULT}}\01-工作台\自动化任务日志.md' }
    $written = $false
    try {
        $cfg = Get-KbNightlyConfig -BaseDir $BaseDir
        if ($cfg -and $cfg.retrieval.mode -in @('wiki','index') -and $cfg.vault.path -eq $Vault -and (Test-Path -LiteralPath $vaultLog)) {
            $t = [System.IO.File]::ReadAllText($vaultLog, [System.Text.Encoding]::UTF8)
            [System.IO.File]::WriteAllText($vaultLog, ($t.TrimEnd() + "`n`n" + $body.TrimEnd() + "`n"), (New-Object System.Text.UTF8Encoding($false)))
            $written = $true
        }
    } catch { }
    if (-not $written) {
        try {
            $pend = Join-Path $BaseDir "pending\failed-$Date.md"
            New-Item -ItemType Directory -Force -Path (Split-Path $pend -Parent) | Out-Null
            [System.IO.File]::AppendAllText($pend, ($body + "`n"), (New-Object System.Text.UTF8Encoding($false)))
        } catch { }
    }
}

function Invoke-NightlyTask {
    param(
        [Parameter(Mandatory = $true)][string]$BaseDir,
        [Parameter(Mandatory = $true)][string]$TaskName,
        [Parameter(Mandatory = $true)][string]$PromptFile,
        [string]$Date = (Get-Date).ToString('yyyy-MM-dd'),
        [string]$Model = '{{MODEL}}',
        [int]$MaxWaitMinutes = 100,
        [switch]$Force,
        # 跳过工作日预判（审核类任务每天都跑：知识库在周末也会被人改动）
        [switch]$SkipWorkdayCheck,
        # 前置快照：CLI 执行前先把工作区提交成基线 commit，基线 sha 写入 last-sha.txt
        [string]$PreSnapshotMessage = '',
        # 收尾提交：CLI 执行成功后由脚本层提交本轮全部改动
        [string]$PostCommitMessage = ''
    )

    $logDir = Join-Path $BaseDir 'logs'
    New-Item -ItemType Directory -Force -Path $logDir | Out-Null
    $log = Join-Path $logDir ("{0}-{1}.log" -f $TaskName, $Date)
    $projectRoot = Split-Path -Parent $BaseDir

    $cfg = Get-KbNightlyConfig -BaseDir $BaseDir
    if (-not $cfg) {
        Write-NightlyLog $log 'FATAL 当前库配置或检索方式无效，未启动任务。'
        return 2
    }
    $vault = [string]$cfg.vault.path
    if ($env:KB_LEGACY_GIT -ne '1') {
        if ($PreSnapshotMessage -or $PostCommitMessage) { Write-NightlyLog $log 'Git 快照未获单独授权，已跳过。' }
        $PreSnapshotMessage = ''
        $PostCommitMessage = ''
    }
    $shaFile = Join-Path $BaseDir 'state\last-sha.txt'

    # 当日已有成功记录则跳过：避免 StartWhenAvailable 补跑 / 手动重跑造成重复写日记与重复提交
    # ⚠ 只认「最后一次 END 的退出码为 0」，不能认「日志里出现过 exit=0」。
    #   2026-10-28 事故：CLI 报 429 却以 0 退出，日志里留下 END exit=0，
    #   之后任何补跑都会被这里静默跳过（必须 -Force）。2026-10-29 改为只取最后一条 END。
    if (-not $Force -and (Test-Path $log)) {
        $endMatches = @(Select-String -Path $log -Pattern '===== END exit=(\d+)' -AllMatches)
        if ($endMatches.Count -gt 0) {
            $lastExit = [int]($endMatches[-1].Matches[0].Groups[1].Value)
            if ($lastExit -eq 0) {
                Write-NightlyLog $log ("DUP-SKIP {0} {1} 当日已有成功记录，跳过重复执行（强制重跑请加 -Force）。" -f $TaskName, $Date)
                return 0
            }
        }
    }

    # ---------- 上次是否被强杀（只有 START 没有 END）→ 先写诊断，别让「静默消失」 ----------
    # 2026-11-12 新增：2026-11-11 夜里的三条任务全被系统强杀（TaskResult 0xC000013A，
    # CLI 收到 SIGHUP），日志里只剩 START、没有 END，事后完全看不出发生过什么。
    $endCountBefore = 0
    if (Test-Path $log) {
        $prevEnds = @(Select-String -Path $log -Pattern '===== END exit=' -AllMatches)
        $prevStarts = @(Select-String -Path $log -Pattern '===== START task=' -AllMatches)
        $endCountBefore = $prevEnds.Count
        if ($prevStarts.Count -gt $prevEnds.Count) {
            Write-NightlyLog $log ("WARN 上次执行未正常收尾（START {0} 条 > END {1} 条）→ 疑似被系统强杀（0xC000013A / SIGHUP）或断电，本次为补跑。" -f $prevStarts.Count, $prevEnds.Count)
        }
    }

    Write-NightlyLog $log ("===== START task={0} date={1} model={2} =====" -f $TaskName, $Date, $Model)

    # ---------- 工作日预判（脚本层前置，非工作日不消耗模型） ----------
    $py = (Get-Command python -ErrorAction SilentlyContinue).Source
    $checker = Join-Path $BaseDir 'check_workday.py'
    if ($SkipWorkdayCheck) {
        Write-NightlyLog $log 'workday check: skipped（该任务不受工作日限制）。'
    }
    elseif ($py -and (Test-Path $checker)) {
        $wdOut = (& $py $checker --date $Date 2>&1 | Out-String).Trim()
        $wdCode = $LASTEXITCODE
        Write-NightlyLog $log ("workday check: exit={0} :: {1}" -f $wdCode, $wdOut)
        if ($wdCode -eq 1) {
            Write-NightlyLog $log ("OFFDAY-SKIP {0} 非工作日，本次任务跳过（不写日记、不做工时）。" -f $Date)
            Write-NightlyLog $log '===== END exit=0 (offday skip) ====='
            return 0
        }
    }
    else {
        Write-NightlyLog $log 'warn: 未找到 python 或 check_workday.py，跳过脚本层预判，交由任务 prompt 第 0 步自行判断。'
    }

    # 锁持有者记录文件（2026-11-14 修正：定义原先放在互斥段之后，导致等锁失败时读不到、
    # 持锁时也写不进去 → 「锁持有者可观测」一直是死代码，state\lock-owner.txt 从未被写过）
    $lockFile = Join-Path $BaseDir 'state\lock-owner.txt'

    # ---------- 互斥：避免两个任务并发写知识库 ----------
    # 2026-11-12 修正：前一个任务被系统强杀（SIGHUP / 控制台关闭）时，它持有的互斥量
    # 会进入 abandoned 状态。此时 WaitOne 抛 AbandonedMutexException，但**异常本身就代表
    # 锁已归属当前线程**（内核释放并转移所有权）。原实现 catch 掉异常一律 $locked=$false，
    # 导致后一个任务被误判成「等锁超时」直接放弃 —— 2026-11-11 22:31 的 kb-audit 就是
    # 这样冤死的（实际只等了 69 秒，日志却写「等锁超时（100 分钟）」）。
    $mutex = New-Object System.Threading.Mutex($false, 'Local\AideNightlyAutomation')
    $locked = $false
    try {
        $locked = $mutex.WaitOne([TimeSpan]::FromMinutes($MaxWaitMinutes), $false)
    }
    catch [System.Threading.AbandonedMutexException] {
        # abandoned = 上一个持有者崩了，锁已归本线程，继续执行
        $locked = $true
        Write-NightlyLog $log 'WARN 互斥量处于 abandoned 状态（前一个任务被强杀、未正常释放）→ 视为已获得锁，继续执行。'
    }
    catch {
        $locked = $false
        Write-NightlyLog $log ("WARN 等锁出现异常：{0}" -f $_.Exception.Message)
    }

    if (-not $locked) {
        # 等锁失败必须说清「谁占着锁」：原来只有一句「等锁超时（100 分钟）」，
        # 11-11 那次实际只等了 69 秒（是异常不是超时），排查时无从下手。
        $ownerInfo = '（无锁持有者记录，可能上一任务已崩溃释放）'
        try {
            if (Test-Path $lockFile) {
                $raw = [System.IO.File]::ReadAllText($lockFile, [System.Text.Encoding]::UTF8).Trim()
                $parts = $raw -split "`t"
                if ($parts.Count -ge 3) {
                    $ownerPid = [int]$parts[0]
                    $alive = $null -ne (Get-Process -Id $ownerPid -ErrorAction SilentlyContinue)
                    $ownerInfo = ("锁持有者 PID={0} 任务={1} 起={2} 进程存活={3}" -f $ownerPid, $parts[1], $parts[2], $alive)
                }
            }
        } catch { Write-NightlyLog $log ("WARN 读取锁持有者记录失败：{0}" -f $_.Exception.Message) }
        Write-NightlyLog $log ("等锁超时（{0} 分钟），放弃本次执行。{1}" -f $MaxWaitMinutes, $ownerInfo)
        Write-NightlyLog $log '===== END exit=3 (lock timeout) ====='
        return 3
    }

    # 持锁期间登记持有者
    try {
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $lockFile) | Out-Null
        [System.IO.File]::WriteAllText($lockFile, ("{0}`t{1}`t{2}" -f $PID, $TaskName, (Get-Date -Format 'yyyy-MM-dd HH:mm:ss')), (New-Object System.Text.UTF8Encoding($false)))
    } catch { Write-NightlyLog $log ("WARN 写入锁持有者记录失败：{0}" -f $_.Exception.Message) }

    try {
        # ---------- 渲染 prompt ----------
        if (-not (Test-Path $PromptFile)) {
            Write-NightlyLog $log ("FATAL prompt 文件不存在: {0}" -f $PromptFile)
            Write-NightlyLog $log '===== END exit=2 (no prompt) ====='
            return 2
        }
        $prompt = [System.IO.File]::ReadAllText($PromptFile, [System.Text.Encoding]::UTF8)
        $prompt = $prompt.Replace('{DATE}', $Date)
        $rendered = Join-Path $logDir ("{0}-{1}.prompt.md" -f $TaskName, $Date)
        [System.IO.File]::WriteAllText($rendered, $prompt, (New-Object System.Text.UTF8Encoding($false)))
        Write-NightlyLog $log ("prompt rendered -> {0} ({1} chars)" -f $rendered, $prompt.Length)

        # ---------- 前置快照（可选）：把工作区先提交成基线，基线 sha 写入 last-sha.txt ----------
        # 用途：daily 任务要「先提交再 diff」来得到当日变更清单。
        # 仅对明确授权的库保存基线。
        if ($PreSnapshotMessage) {
            $base = Invoke-VaultSnapshot -Vault $vault -Message $PreSnapshotMessage -LogFile $log
            if ($base) {
                New-Item -ItemType Directory -Force -Path (Split-Path -Parent $shaFile) | Out-Null
                [System.IO.File]::WriteAllText($shaFile, $base, (New-Object System.Text.UTF8Encoding($false)))
                Write-NightlyLog $log ("baseline sha written -> {0}" -f $shaFile)
            }
        }

        # ---------- 解析 CLI ----------
        $exe = Resolve-CodeBuddyExe
        if (-not $exe) {
            Write-NightlyLog $log 'FATAL 未找到 codebuddy CLI（已尝试 {{CLI_EXE}} 与 PATH）。'
            Write-NightlyLog $log '===== END exit=2 (no cli) ====='
            return 2
        }

        # ---------- 执行 ----------
        # 工作目录必须是项目根目录，确保使用本项目的配置。
        Set-Location $projectRoot
        $utf8 = New-Object System.Text.UTF8Encoding($false)
        $OutputEncoding = $utf8
        try { [Console]::OutputEncoding = $utf8 } catch { }

        # ---------- 模型配置预检（避免空跑却被记成成功） ----------
        $pre = Test-ModelConfigured -Model $Model
        if (-not $pre.ok) {
            Write-NightlyLog $log ("FATAL 模型预检失败：{0}" -f $pre.msg)
            Write-NightlyLog $log '===== END exit=5 (model-not-configured) ====='
            return 5
        }
        Write-NightlyLog $log ("model precheck: {0}" -f $pre.msg)

        $cbArgs = @('-p', '--model', $Model)
        if ($env:KB_LEGACY_UNATTENDED -eq '1') {
            $cbArgs += @('--permission-mode', 'bypassPermissions', '-y')
        }
        $cbArgs += @('--output-format', 'text')
        Write-NightlyLog $log ("exec: `"{0}`" {1}  (cwd={2})" -f $exe, ($cbArgs -join ' '), $projectRoot)

        # 记录执行前日志行数：后面只对「本次新增输出」做错误关键字判定，
        # 否则日志里上一次的历史错误会被误判为本次失败（2026-10-21 补跑实测踩过）。
        $linesBefore = 0
        if (Test-Path $log) { $linesBefore = @(Get-Content -Path $log -Encoding UTF8).Count }

        $cliStart = Get-Date

        # 用 Out-File -Encoding UTF8 承接：既保留逐行实时落盘，又避免 PS 5.1 的 *>> 重定向默认写 UTF-16 导致日志乱码
        $prompt | & $exe @cbArgs 2>&1 | Out-File -FilePath $log -Encoding UTF8 -Append
        $code = $LASTEXITCODE

        # CLI 在模型/凭据类配置错误时会打印错误却仍以 0 退出（2026-10-20 实测），
        # 全靠 $LASTEXITCODE 会把空跑记成 END exit=0，次日 DUP-SKIP 也会误判为「当日已成功」。
        $tail = @(Get-Content -Path $log -Encoding UTF8 | Select-Object -Skip $linesBefore) -join "`n"
        if ($tail -match 'has no endpoint url configured|Missing API key|invalid api key|Unknown model|not logged in|is not configured') {
            Write-NightlyLog $log ("codebuddy exit={0}（输出含配置类错误，判为失败）" -f $code)
            Write-NightlyLog $log '===== END exit=5 (cli-config-error) ====='
            return 5
        }

        # 2026-10-28 事故：MiniMax Token Plan 额度耗尽返回 429，CLI 打印错误后仍以 0 退出，
        # 导致 22:00/23:00 两个任务「静默假成功」——没有日记、没有 {{HR_SYSTEM}} 草稿、没有回执，
        # 而计划任务结果仍是 0、无人察觉。这里显式判为失败（exit=6），让失败可见、可补跑。
        # 2026-11-09 修正：原实现整段匹配裸 '429'，模型正文里讨论「429 里带的是 2062」
        # 会被误判（2026-11-06 kb-sync 实测误报 exit=6，产出其实全部成功）。改为严格模式。
        if (Test-QuotaError -Tail $tail) {
            Write-NightlyLog $log ("codebuddy exit={0}（输出含 429/额度类错误，判为失败）" -f $code)
            Write-NightlyLog $log ("FAIL {0} 模型额度耗尽或限流，本次无产出，需补跑（补跑请加 -Force）。" -f $TaskName)
            Write-NightlyLog $log '===== END exit=6 (quota-or-rate-limit) ====='
            return 6
        }

        # ---------- 2026-11-12 新增：进程被强杀（SIGHUP / 控制台关闭）判失败 ----------
        # 事故：2026-11-11 22:31 CLI 收到 SIGHUP 后**以 code=0 退出**，只看 $LASTEXITCODE
        # 会写成 END exit=0 的「假成功」→ 次日 DUP-SKIP 把没产出的日期静默跳过
        # （与 2026-10-28 的 429 事故同类）。判据两条：
        #   ① CLI 自己的日志里有 [ProcessExit] signal（按本轮开始时间过滤，避免误判当天旧记录）
        #   ② 本轮 stdout 完全为空（进程被秒杀，管道缓冲都没来得及刷出）
        if (Test-CliKilledBySignal -Since $cliStart -WorkspaceLeaf (Split-Path -Leaf $projectRoot)) {
            Write-NightlyLog $log ("codebuddy exit={0}（CLI 日志含 ProcessExit signal，判为被强杀）" -f $code)
            Write-NightlyLog $log ("FAIL {0} 进程被系统强杀（SIGHUP/控制台关闭），本次无产出，需补跑（补跑请加 -Force）。" -f $TaskName)
            Write-NightlyLog $log '===== END exit=7 (killed-by-signal) ====='
            return 7
        }
        if (-not ($tail -replace '\s', '')) {
            Write-NightlyLog $log ("codebuddy exit={0}（本轮没有任何输出，判为启动后即被强杀）" -f $code)
            Write-NightlyLog $log ("FAIL {0} CLI 无任何输出即退出，本次无产出，需补跑（补跑请加 -Force）。" -f $TaskName)
            Write-NightlyLog $log '===== END exit=7 (no-output) ====='
            return 7
        }

        # 完整性检查跟随所选通道。自动修复须另行授权。
        $integrity = Join-Path $BaseDir 'check_vault_integrity.py'
        if ($py -and (Test-Path $integrity)) {
            try {
                $vcArgs = @()
                if ($env:KB_LEGACY_INTEGRITY_FIX -eq '1') { $vcArgs += '--fix' }
                $vcOut = (& $py $integrity @vcArgs 2>&1 | Out-String).Trim()
                $vcCode = $LASTEXITCODE
                Write-NightlyLog $log ("vault integrity: exit={0} :: {1}" -f $vcCode, ($vcOut -replace "`r?`n", ' | '))
                if ($vcCode -eq 3) {
                    Write-NightlyLog $log 'WARN vault 曾被 JSON 包裹污染，已自动还原；请核查本次任务的写入方是否用文件工具直写 vault。'
                }
                elseif ($vcCode -ne 0) {
                    Write-NightlyLog $log 'FAIL 巡检异常或发现待处理的笔记，请检查原库和日志。'
                    if ($code -eq 0) { $code = 4 }
                }
            }
            catch {
                Write-NightlyLog $log ("vault integrity EXCEPTION {0}" -f $_.Exception.Message)
                if ($code -eq 0) { $code = 4 }
            }
        }
        else {
            Write-NightlyLog $log 'warn: 未找到 check_vault_integrity.py，跳过 vault 完整性巡检。'
        }

        # ---------- 2026-11-18：SessionStart hook 健康自检（不改变本任务退出码） ----------
        $hookHealth = Test-KbHookHealth -BaseDir $BaseDir
        [void](Write-KbHookHealth -BaseDir $BaseDir -Health $hookHealth)
        if ($hookHealth.ok) {
            Write-NightlyLog $log ("kb-hook health OK (status={0})" -f $hookHealth.status)
        }
        else {
            Write-NightlyLog $log ("kb-hook health FAIL (status={0}) detail={1}" -f $hookHealth.status, $hookHealth.detail)
        }

        # ---------- 收尾提交（可选）：由脚本层把本轮全部改动提交 ----------
        if ($PostCommitMessage -and $code -eq 0) {
            $commitRes = Invoke-VaultCommit -Vault $vault -Message $PostCommitMessage -LogFile $log
            if ($commitRes.ok -and $commitRes.sha) {
                New-Item -ItemType Directory -Force -Path (Split-Path -Parent $shaFile) | Out-Null
                [System.IO.File]::WriteAllText($shaFile, $commitRes.sha, (New-Object System.Text.UTF8Encoding($false)))
            }
        }
        elseif ($PostCommitMessage) {
            Write-NightlyLog $log ("vault commit SKIP：任务退出码 {0} 非 0，不提交本轮改动（保留在工作区待补跑）。" -f $code)
        }

        Write-NightlyLog $log ("codebuddy exit={0}" -f $code)
        if ($code -ne 0) {
            Write-NightlyLog $log ("FAIL {0} 未正常完成，请检查上方日志与知识库回执。" -f $TaskName)
        }
        Write-NightlyLog $log ("===== END exit={0} =====" -f $code)
        return $code
    }
    catch {
        Write-NightlyLog $log ("EXCEPTION {0}" -f $_.Exception.Message)
        Write-NightlyLog $log '===== END exit=4 (exception) ====='
        return 4
    }
    finally {
        # ---------- END 兜底 ----------
        # 正常路径各自写了 END；这里补一次「一条都没写」的情况（脚本内部异常 / 意外提前返回），
        # 保证日志永远能看出这次任务收没收尾，而不是只剩一行 START。
        try {
            $endCountNow = 0
            if (Test-Path $log) { $endCountNow = @(Select-String -Path $log -Pattern '===== END exit=' -AllMatches).Count }
            if ($endCountNow -le $endCountBefore) {
                Write-NightlyLog $log '===== END exit=4 (no-end-written) ====='
            }
        } catch { }
        try { $mutex.ReleaseMutex() } catch { }
        try { $mutex.Dispose() } catch { }
        try { if (Test-Path $lockFile) { Remove-Item $lockFile -Force -ErrorAction SilentlyContinue } } catch { }

        # ---------- 失败可见：非零退出必须留回执 ----------
        # 从日志反解本轮退出码（所有 return 路径都会写 END exit=N），
        # 一次覆盖 exit 2/3/4/5/6/7，无需逐个 return 前插调用。
        try {
            $endLines = @(Select-String -Path $log -Pattern '===== END exit=(\d+)' -AllMatches -ErrorAction SilentlyContinue)
            if ($endLines.Count -gt 0) {
                $finalCode = [int]($endLines[-1].Matches[0].Groups[1].Value)
                if ($finalCode -ne 0) {
                    Write-FailureReceipt -BaseDir $BaseDir -TaskName $TaskName -Date $Date -ExitCode $finalCode -Reason '详见任务日志' -LogPath $log -Vault $vault
                    Write-NightlyLog $log ("失败回执已写：state\last-run-status.json + 知识库任务日志（exit={0}）" -f $finalCode)
                }
            }
        } catch { }
    }
}
