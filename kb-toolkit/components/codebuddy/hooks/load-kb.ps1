# ============================================================
# load-kb.ps1 — SessionStart hook: 初始化闸门 + 注入知识库「路由层」
#
# 原理
#   A. 读 <workspace>/.codebuddy/kb-config.json（路径可由同目录 kb-config-path.txt 覆盖）
#   B. initialized != true  → 只注入「先去初始化」的闸门提示，**不注入路由层**
#      initialized == true  → 注入 路由层 + 一行配置摘要
#   C. 路由层文件位置由 <hook dir>/kb-context-path.txt 指定
#   D. 日志写 <workspace>/.codebuddy/kb-hook-log.txt
#
# 为什么要闸门
    #   初始化完成后才能访问当前项目的知识库。
#   它只能靠猜：猜库路径、猜目录、猜检索方式，产出必然不可信且难追责。
#   与其"尽力而为"，不如明确拦住并给出 7 步清单。
#
# 必须知道的坑（都是踩过的）
#   ① 本文件必须存成 **UTF-8 with BOM**。PS 5.1 对无 BOM 的 UTF-8 按 GBK 解析
#      → 中文字面量乱码 → 找不到文件 → 输出空串且 exit 0 → 规则从不生效且无人察觉。
#   ② 中文路径不要写死在 .ps1 里，走同目录 side-car（kb-config-path.txt / kb-context-path.txt）。
#   ③ 路由层若被写成单行 JSON 包裹，绝不能注入：既污染上下文，又掩盖损坏事实。
#
# 健康自检：看 .codebuddy/kb-hook-log.txt 末行。
#   SUCCESS    路由层已注入
#   INIT-GATE  组件未初始化（正常拦截，不是故障）
#   WARNING    注入失败，需排查
# ============================================================

[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
$ErrorActionPreference = "Stop"

$utf8Bom = New-Object System.Text.UTF8Encoding $true
$logPath = $null

function Write-Log($msg) {
    if (-not $logPath) { return }
    try {
        [System.IO.File]::AppendAllText($logPath, $msg + "`r`n", $utf8Bom)
    } catch { }
}

function Trim-Log {
    param([string]$Path)
    $maxLines = 30
    if (-not $Path) { return }
    try {
        if (Test-Path $Path) {
            $lines = [System.IO.File]::ReadAllLines($Path, $utf8Bom) | Where-Object { $_.Trim() -ne '' }
            if ($lines.Count -gt $maxLines) {
                $kept = $lines[($lines.Count - $maxLines)..($lines.Count - 1)]
                [System.IO.File]::WriteAllText($Path, ($kept -join "`r`n") + "`r`n", $utf8Bom)
            }
        }
    } catch { }
}

function Emit-Context([string]$text) {
    $output = @{ hookSpecificOutput = @{ hookEventName = "SessionStart"; additionalContext = $text } }
    $output | ConvertTo-Json -Depth 3 -Compress
}

$start = Get-Date

try {
    # ---------- 1. 定位工作区 ----------
    # hook 的 stdin 是 JSON，含 cwd；优先用它，避免 IDE 的 cwd 与实际工作区不一致
    $input_text = [Console]::In.ReadToEnd()
    $cwd = $null
    if ($input_text -and $input_text.Trim()) {
        try {
            $parsed = $input_text | ConvertFrom-Json
            $cwd = $parsed.cwd
        } catch { }
    }
    if ([string]::IsNullOrEmpty($cwd) -or -not (Test-Path (Join-Path $cwd ".codebuddy"))) {
        $cwd = (Get-Location).Path
    }

    $logPath = Join-Path $cwd ".codebuddy\kb-hook-log.txt"
    Write-Log "$start : [START] load-kb.ps1 invoked (cwd=$cwd)"

    # ---------- 2. 定位配置文件 ----------
    $cfgPathFile = Join-Path $PSScriptRoot "kb-config-path.txt"
    $configPath = ""
    if (Test-Path $cfgPathFile) {
        try { $configPath = [System.IO.File]::ReadAllText($cfgPathFile, [System.Text.Encoding]::UTF8).Trim().TrimStart([char]0xFEFF).Trim() } catch { }
    }
    if (-not $configPath) {
        $configPath = Join-Path $cwd ".codebuddy\kb-config.json"
    }

    $cfg = $null
    if (Test-Path $configPath) {
        try {
            $raw = [System.IO.File]::ReadAllText($configPath, [System.Text.Encoding]::UTF8)
            $cfg = $raw | ConvertFrom-Json
        } catch {
            Write-Log "$start : ERROR - kb-config.json 解析失败：$($_.Exception.Message)"
            $cfg = $null
        }
    }

    # ---------- 3. 初始化闸门 ----------
    $initialized = $false
    if ($null -ne $cfg) {
        if ($cfg.initialized -eq $true) { $initialized = $true }
    }

    if (-not $initialized) {
        $reason = if (-not (Test-Path $configPath)) { "配置文件不存在" } else { "initialized 不为 true" }
        Write-Log "$start : INIT-GATE - $reason ($configPath)"
        $gate = @"
[KB-INIT-GATE] 知识库组件尚未初始化

- 配置文件：$configPath
- 状态：$reason

**初始化完成前，禁止任何知识库操作**：不读写笔记、不归档、不检索、不创建定时任务。
此时连知识库地址与检索通道都未确定，任何"先查一下"都不会可靠。

执行 /kb-init，确认目标库、目录布局和本地全文或 Wiki 检索。

若你确认已经配置过，检查 kb-config.json 的 initialized 字段是否为 true，
或运行：python _automation/tools/kb_config.py validate
"@
        Emit-Context $gate
        Write-Log "$start : [END] output sent (init-gate)"
        Trim-Log
        exit 0
    }

    # ---------- 4. 解析 vault 路径（配置优先，kb-path.txt 兜底） ----------
    $vaultPath = ""
    if ($cfg.vault -and $cfg.vault.path) { $vaultPath = [string]$cfg.vault.path }
    $kbPathFile = Join-Path $cwd ".codebuddy\kb-path.txt"
    if (-not $vaultPath -and (Test-Path $kbPathFile)) {
        $vaultPath = [System.IO.File]::ReadAllText($kbPathFile, [System.Text.Encoding]::UTF8).Trim().TrimStart([char]0xFEFF).Trim()
    }
    if (-not $vaultPath) {
        Write-Log "$start : ERROR - 配置与 kb-path.txt 都没有可用 vault 路径"
        Emit-Context "[知识库上下文] 已初始化但 vault 路径为空，请重跑 /kb-init 检查第 1 项。"
        Write-Log "$start : [END] output sent (no vault path)"
        Trim-Log
        exit 0
    }
    Write-Log "$start : Vault path resolved: '$vaultPath'"

    # ---------- 5. 配置摘要（一行，附在路由层前面） ----------
    $vaultName = if ($cfg.vault.name) { [string]$cfg.vault.name } else { Split-Path -Leaf $vaultPath }
    $layout = if ($cfg.vault.layout) { [string]$cfg.vault.layout } else { "?" }
    $retrieval = if ($cfg.retrieval.mode) { [string]$cfg.retrieval.mode } else { "?" }
    $repoCount = 0
    $structure = "none"
    if ($cfg.codeSpaces -and $cfg.codeSpaces.enabled -eq $true) {
        if ($cfg.codeSpaces.repos) { $repoCount = @($cfg.codeSpaces.repos).Count }
        if ($cfg.codeSpaces.structure) { $structure = [string]$cfg.codeSpaces.structure }
    }
    $engine = if ($cfg.automations.engine) { [string]$cfg.automations.engine } else { "none" }
    $taskCount = 0
    if ($cfg.automations -and $cfg.automations.tasks) {
        $taskCount = @($cfg.automations.tasks | Where-Object { $_.enabled -eq $true }).Count
    }
    $boot = "pending"
    if ($cfg.bootstrap -and $cfg.bootstrap.done -eq $true) { $boot = "done" }
    $csText = if ($repoCount -gt 0) { "$repoCount 仓/$structure" } else { "未接入" }
    $summary = "[KB-CONFIG] 知识库=$vaultName（$layout） | 检索=$retrieval | 代码空间=$csText | 定时任务=$engine×$taskCount | 初始生成=$boot"

    if ($retrieval -notin @('wiki', 'index')) {
        Emit-Context '[KB-CAPABILITY-WARN] 请先核对本地检索方式或运行 migrate_local.py 迁移。'
        exit 0
    }

    # ---------- 6. 读路由层相对路径（side-car 文件，避免 .ps1 里的 CJK 字面量）----------
    $ctxRelFile = Join-Path $PSScriptRoot "kb-context-path.txt"
    $ctxRel = ""
    if (Test-Path $ctxRelFile) {
        try { $ctxRel = [System.IO.File]::ReadAllText($ctxRelFile, [System.Text.Encoding]::UTF8).Trim() } catch { }
    }
    if ($cfg.vault.dirs.index) {
        $ctxRel = Join-Path ([string]$cfg.vault.dirs.index) "工作空间上下文.md"
    }
    if (-not $ctxRel) {
        Write-Log "$start : ERROR - kb-context-path.txt missing/unreadable; context NOT injected"
        $context = @"
$summary

[知识库上下文 - 会话启动自动加载]

[警告] 路由层索引的相对路径配置（hooks\kb-context-path.txt）缺失或不可读，本次**不注入**上下文。
请检查该文件是否为 UTF-8 编码且内容形如：00-索引\工作空间上下文.md
修复后重新开会话即可恢复；期间请按 retrieval=$retrieval 的方式按需查知识库。
"@
        Emit-Context $context
        Write-Log "$start : [END] output sent (degraded)"
        Trim-Log
        exit 0
    }

    $contextFile = Join-Path $vaultPath $ctxRel
    Write-Log "$start : Context file path: '$contextFile'"

    # ---------- 7. 读并注入 ----------
    if (-not (Test-Path $contextFile)) {
        Write-Log "$start : WARNING - Context file not found at '$contextFile'"
        $context = @"
$summary

[知识库上下文 - 会话启动自动加载]

[警告] 路由层文件不存在：$contextFile
组件已初始化，但索引层缺失。请运行 /kb-maintain 重建索引层，或检查 vault 结构（vault.dirs.index）。
"@
    }
    else {
        $content = Get-Content -Path $contextFile -Raw -Encoding UTF8

        if ($content -match '^\s*\{\s*"content"') {
            # 污染兜底：索引被写成单行 JSON —— 注入即污染，且掩盖损坏事实
            Write-Log "$start : ERROR - context file is JSON-wrapped (polluted); injection skipped"
            $context = @"
$summary

[知识库上下文 - 会话启动自动加载]

[警告] 路由层索引已被异常写入（JSON 包裹），本次**不注入**其内容。
请先执行修复：python <工作区>/_automation/check_vault_integrity.py --fix
修复后重新开会话即可恢复。
"@
        }
        else {
            if ($retrieval -eq "wiki") {
                $retrievalHint = 'Wiki 仅查询标题和描述，使用 python _automation/tools/kb_search.py search "<词>"；写后用 check_vault_integrity.py 校验。'
            }
            elseif ($retrieval -eq "index") {
                $retrievalHint = "Wiki + SQLite 正文关键词检索：python _automation/tools/kb_search.py search ""<词>""；写入用文件工具，写后跑 check_vault_integrity.py。"
            }
            $context = @"
$summary

[知识库上下文 - 会话启动自动加载]

$content

[提示] $retrievalHint
[提示] 归档规则见 20-经验\协作规范\文档归档与知识库维护指引.md。
[提示] 未生成初始知识库时（初始生成=pending），可运行 /kb-bootstrap 按代码空间生成。
"@
            Write-Log "$start : SUCCESS - loaded $((Get-Item $contextFile).Length) bytes from vault"
        }
    }

    Emit-Context $context
    Write-Log "$start : [END] output sent"
    Trim-Log
    exit 0
}
catch {
    Write-Log "$start : ERROR - $($_.Exception.Message)"
    Trim-Log
    '{"hookSpecificOutput":{"hookEventName":"SessionStart","additionalContext":""}}'
    exit 0
}
