# Windows 兼容入口。按当前配置检查，不维护第二套目录名单。
[CmdletBinding()]
param([string]$Vault, [switch]$Strict, [switch]$Json)
$ErrorActionPreference = 'Stop'
$arguments = @((Join-Path $PSScriptRoot 'check_gates.py'))
if ($Vault) { $arguments += @('--vault', $Vault) }
if ($Strict) { $arguments += '--strict' }
if ($Json) { $arguments += '--json' }
& python @arguments
exit $LASTEXITCODE
