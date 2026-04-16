<#
.SYNOPSIS
    Remove the mindgarden-nightshift Task Scheduler job.
#>
[CmdletBinding()]
param(
    [string]$TaskName = 'mindgarden-nightshift'
)
$ErrorActionPreference = 'Stop'
if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "[uninstall_task] removed '$TaskName'."
} else {
    Write-Host "[uninstall_task] '$TaskName' not registered."
}
