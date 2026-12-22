<#
.SYNOPSIS
Installs the guest agent on Windows and starts it at boot. Run as an administrator, next to vmbackup-agent.exe.
#>
[CmdletBinding()]
param([Parameter(Mandatory)][string]$Server, [Parameter(Mandatory)][string]$Fingerprint)
$ErrorActionPreference = 'Stop'
$dir = Join-Path $env:ProgramFiles 'VMware Backup Agent'
$exe = Join-Path $dir 'vmbackup-agent.exe'
New-Item -ItemType Directory -Force $dir | Out-Null
Stop-ScheduledTask -TaskName 'VMware Backup Agent' -ErrorAction SilentlyContinue
Copy-Item (Join-Path $PSScriptRoot 'vmbackup-agent.exe') $exe -Force
& $exe enroll -server $Server -fingerprint $Fingerprint
if ($LASTEXITCODE) { throw 'Enrolment failed' }
$action = New-ScheduledTaskAction -Execute $exe -Argument 'run'
$settings = New-ScheduledTaskSettingsSet -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName 'VMware Backup Agent' -Action $action -Trigger (New-ScheduledTaskTrigger -AtStartup) -Settings $settings `
    -User 'SYSTEM' -RunLevel Highest -Force | Out-Null
Start-ScheduledTask -TaskName 'VMware Backup Agent'
Write-Output 'Installed. Choose this machine''s volumes in the console, under Guest agents.'
