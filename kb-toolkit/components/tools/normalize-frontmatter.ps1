# 默认只读，明确指定 -Apply 时补齐元数据。
[CmdletBinding()]
param([switch]$DryRun, [switch]$Apply, [string]$Vault)
$ErrorActionPreference = 'Stop'
if ($DryRun -and $Apply) { throw '请只指定 -DryRun 或 -Apply' }
$arguments = @((Join-Path $PSScriptRoot 'normalize_frontmatter.py'))
if ($Vault) { $arguments += @('--vault', $Vault) }
if ($Apply) { $arguments += '--apply' } else { $arguments += '--dry-run' }
& python @arguments
exit $LASTEXITCODE
