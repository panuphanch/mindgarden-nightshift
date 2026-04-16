<#
.SYNOPSIS
    Register the mindgarden-nightshift Task Scheduler job.

.DESCRIPTION
    Imports deploy\mindgarden-nightshift.task.xml under the current user.
    The task runs 02:00 local on Sun/Mon/Tue/Wed/Thu and wakes the PC.

    Re-run to update — the XML is the source of truth.

.EXAMPLE
    pwsh .\scripts\install_task.ps1
#>
[CmdletBinding()]
param(
    [string]$TaskName = 'mindgarden-nightshift'
)

$ErrorActionPreference = 'Stop'

$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot '..')
$XmlPath = Join-Path $RepoRoot 'deploy\mindgarden-nightshift.task.xml'
if (-not (Test-Path $XmlPath)) {
    throw "Task XML not found at $XmlPath"
}

# Patch the XML's <Command> / <WorkingDirectory> to point at this machine's repo path.
$xml = [xml](Get-Content -Raw -Path $XmlPath)
$ns = New-Object System.Xml.XmlNamespaceManager($xml.NameTable)
$ns.AddNamespace('t', 'http://schemas.microsoft.com/windows/2004/02/mit/task')

$exec = $xml.SelectSingleNode('//t:Actions/t:Exec', $ns)
$exec.SelectSingleNode('t:Command', $ns).InnerText = 'pwsh.exe'
$exec.SelectSingleNode('t:Arguments', $ns).InnerText = "-NoProfile -ExecutionPolicy Bypass -File `"$RepoRoot\scripts\run_nightly.ps1`""
$exec.SelectSingleNode('t:WorkingDirectory', $ns).InnerText = "$RepoRoot"

$patched = Join-Path $env:TEMP "mindgarden-nightshift.task.patched.xml"
$xml.Save($patched)

# Register (-Force overwrites an existing task of the same name).
Register-ScheduledTask -Xml (Get-Content -Raw $patched) -TaskName $TaskName -Force | Out-Null
Write-Host "[install_task] registered '$TaskName' (Sun-Thu 02:00). Run manually: schtasks /run /tn $TaskName"
