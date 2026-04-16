<#
.SYNOPSIS
    Run mindgarden-nightshift in dry-run mode and open the scratch dir in Explorer.
#>
[CmdletBinding()]
param(
    [int]$Limit
)
$ErrorActionPreference = 'Stop'

$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot '..')
$args = @()
if ($PSBoundParameters.ContainsKey('Limit')) { $args += @('-Limit', $Limit) }
& (Join-Path $RepoRoot 'scripts\run_nightly.ps1') -DryRun @args

$DryDir = Join-Path $env:LOCALAPPDATA 'mindgarden-nightshift\dryrun'
if (Test-Path $DryDir) {
    $latest = Get-ChildItem $DryDir -Directory | Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if ($latest) {
        Write-Host "[dry_run] opening $($latest.FullName)"
        Start-Process explorer.exe $latest.FullName
    }
}
