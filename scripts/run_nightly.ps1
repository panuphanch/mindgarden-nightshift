<#
.SYNOPSIS
    Task Scheduler entrypoint for mindgarden-nightshift.

.DESCRIPTION
    Loads BRAVE_API_KEY from the Windows Credential Manager, then invokes
    `uv run` against the repo. Captures stdout/stderr to a per-run log;
    surfaces the Python exit code.

    Credential Manager entries expected:
        Target: mindgarden-nightshift:brave      (password = your API key)

    Create once (interactively):
        cmdkey /generic:mindgarden-nightshift:brave /user:nightshift /pass:<key>

    Anthropic auth: nightshift now invokes `claude -p` directly, so there is
    no ANTHROPIC_API_KEY to stash. The Task Scheduler principal MUST have
    completed `claude login` under their OWN Windows user profile — Claude
    Code stores OAuth tokens per-user and Task Scheduler will not pick up a
    login from a different account.

.PARAMETER DryRun
    Pass -DryRun to invoke `python -m mindgarden_nightshift --dry-run`.

.EXAMPLE
    pwsh .\scripts\run_nightly.ps1 -DryRun
#>
[CmdletBinding()]
param(
    [switch]$DryRun,
    [int]$Limit,
    [switch]$FaithfulCarryover,
    [switch]$Verbose
)

$ErrorActionPreference = 'Stop'

# --- Locate the repo (this script lives in <repo>\scripts) ------------------
$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot '..')
Set-Location $RepoRoot

# --- Load secrets from Credential Manager -----------------------------------
function Get-StoredSecret {
    param([Parameter(Mandatory)][string]$Target)
    $cm = & cmdkey /list:$Target 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $cm) {
        throw "Credential Manager entry '$Target' not found. See run_nightly.ps1 header for setup."
    }
    # cmdkey doesn't return the secret; use CredentialManager module if present.
    if (-not (Get-Module -ListAvailable -Name CredentialManager)) {
        Write-Warning "CredentialManager module not installed. Install with: Install-Module CredentialManager -Scope CurrentUser"
        throw "Cannot read secret from '$Target' without the CredentialManager module."
    }
    Import-Module CredentialManager -ErrorAction Stop
    $cred = Get-StoredCredential -Target $Target -ErrorAction Stop
    if (-not $cred) { throw "Credential '$Target' returned empty." }
    return $cred.GetNetworkCredential().Password
}

try {
    $env:BRAVE_API_KEY = Get-StoredSecret -Target 'mindgarden-nightshift:brave'
} catch {
    Write-Error $_
    exit 2
}

# --- Per-run log file -------------------------------------------------------
$LogDir = Join-Path $env:LOCALAPPDATA 'mindgarden-nightshift\run-logs'
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$Stamp = Get-Date -Format 'yyyy-MM-dd_HHmmss'
$StdoutLog = Join-Path $LogDir "$Stamp.stdout.log"
$StderrLog = Join-Path $LogDir "$Stamp.stderr.log"

$CliArgs = @('run', 'python', '-m', 'mindgarden_nightshift')
if ($DryRun) { $CliArgs += '--dry-run' }
if ($PSBoundParameters.ContainsKey('Limit')) { $CliArgs += @('--limit', $Limit) }
if ($FaithfulCarryover) { $CliArgs += '--faithful-carryover' }
if ($Verbose) { $CliArgs += '--verbose' }

Write-Host "[nightshift] starting at $(Get-Date -Format o)"
Write-Host "[nightshift] logs -> $StdoutLog"

$proc = Start-Process -FilePath 'uv' -ArgumentList $CliArgs `
    -RedirectStandardOutput $StdoutLog -RedirectStandardError $StderrLog `
    -WorkingDirectory $RepoRoot -NoNewWindow -PassThru -Wait

Write-Host "[nightshift] exit code: $($proc.ExitCode)"
if ($proc.ExitCode -ne 0) {
    Write-Warning "Non-zero exit. Tail of stderr:"
    Get-Content $StderrLog -Tail 40 | ForEach-Object { Write-Host "  $_" }
}
exit $proc.ExitCode
