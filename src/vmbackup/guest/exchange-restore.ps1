# Mounts a mailbox database from a backup as a recovery database, and copies a mailbox or folders out of it.
# Runs inside an on-premises Exchange server, as an account with the Mailbox Import Export and Databases roles.
param([Parameter(Mandatory)][string]$Job)
$ErrorActionPreference = 'Stop'
$dir = Split-Path -Parent $Job
$result = @{ ok = $false; message = '' }
$rdb = $null
try {
    $j = Get-Content -Raw -LiteralPath $Job | ConvertFrom-Json
    Add-PSSnapin Microsoft.Exchange.Management.PowerShell.SnapIn
    $edb = @($j.files | Where-Object { $_ -match '\.edb$' })
    if ($edb.Count -ne 1) { throw 'Choose one .edb file and its log files' }
    $edbPath = Join-Path $j.folder $edb[0]
    $log = $j.files | Where-Object { $_ -match '^(E\d\d)\.(log|chk)$' } | Select-Object -First 1
    $ese = Join-Path $env:ExchangeInstallPath 'Bin\eseutil.exe'
    if ((& $ese /mh $edbPath | Out-String) -notmatch 'State:\s+Clean Shutdown') {
        if (-not $log) { throw 'The database needs its log files. Choose the whole log folder as well.' }
        & $ese /r $log.Substring(0, 3) /i /l $j.folder /s $j.folder /d $j.folder | Out-Null
        if ($LASTEXITCODE) { throw "Database recovery failed with code $LASTEXITCODE" }
    }
    $rdb = 'Recovery-' + [guid]::NewGuid().ToString('N').Substring(0, 8)
    New-MailboxDatabase -Recovery -Name $rdb -Server $env:COMPUTERNAME -EdbFilePath $edbPath -LogFolderPath $j.folder | Out-Null
    Mount-Database $rdb
    $folder = 'Restored ' + (Get-Date -Format 'yyyy-MM-dd HHmm')
    $p = @{ SourceDatabase = $rdb; SourceStoreMailbox = $j.mailbox; TargetMailbox = $j.target; TargetRootFolder = $folder
            AllowLegacyDNMismatch = $true; Name = $rdb }
    if ($j.mail_folders) { $p.IncludeFolders = @($j.mail_folders) }
    New-MailboxRestoreRequest @p | Out-Null
    do {
        Start-Sleep 10
        $r = Get-MailboxRestoreRequest -Name $rdb
    } while ($r.Status -in 'Queued', 'InProgress')
    if ("$($r.Status)" -notlike 'Completed*') { throw "Mailbox restore ended as $($r.Status)" }
    $r | Remove-MailboxRestoreRequest -Confirm:$false
    $result = @{ ok = $true; message = "Copied into the folder '$folder' of $($j.target)" }
} catch {
    $result.message = "$($_.Exception.Message)"
} finally {
    if ($rdb) {
        try { Dismount-Database $rdb -Confirm:$false; Remove-MailboxDatabase $rdb -Confirm:$false } catch { $result.message += " Remove $rdb by hand." }
    }
}
$result | ConvertTo-Json -Compress | Set-Content -LiteralPath (Join-Path $dir 'result.json') -Encoding UTF8
exit [int](-not $result.ok)
