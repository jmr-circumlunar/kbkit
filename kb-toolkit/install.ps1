# Windows 安装入口。参数转交给跨平台安装器，继续使用 PowerShell 会话钩子。
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Workspace,
    [Parameter(Mandatory = $true)][string]$Vault,
    [string]$VaultName,
    [string]$Project,
    [string]$Model,
    [string]$RepoRoot,
    [string]$ConfigFile,
    [switch]$SkipVault,
    [switch]$InstallTasks,
    [switch]$DryRun,
    [switch]$NoHook,
    [switch]$CoreOnly,
    [switch]$ToolsOnly,
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
$python = $null
foreach ($candidate in @('py.exe', 'python.exe', 'python3.exe')) {
    $command = Get-Command $candidate -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($null -eq $command) { continue }
    $launch = @()
    if ($candidate -eq 'py.exe') { $launch += '-3' }
    & $command.Source @launch -c 'import sys; sys.exit(sys.version_info < (3, 9))'
    if ($LASTEXITCODE -eq 0) {
        $python = $command
        break
    }
}
if ($null -eq $python) {
    throw '需要 Python 3.9 或更新版本。未找到可用的 py、python 或 python3。'
}

$arguments = $launch + @(
    '-X', 'utf8',
    (Join-Path $PSScriptRoot 'install.py'), '--workspace', $Workspace,
    '--vault', $Vault, '--windows-ps-hook'
)
$options = @{
    VaultName = '--vault-name'
    Project = '--project'
    Model = '--model'
    RepoRoot = '--repo-root'
    ConfigFile = '--config-file'
}
foreach ($name in $options.Keys) {
    if ($PSBoundParameters[$name]) {
        $arguments += @($options[$name], $PSBoundParameters[$name])
    }
}
if ($SkipVault) { $arguments += '--skip-vault' }
if ($InstallTasks) { $arguments += '--install-tasks' }
if ($DryRun) { $arguments += '--dry-run' }
if ($NoHook) { $arguments += '--no-hook' }
if ($CoreOnly) { $arguments += '--core-only' }
if ($ToolsOnly) { $arguments += '--tools-only' }
if ($Force) { $arguments += '--force' }
& $python.Source @arguments
exit $LASTEXITCODE
