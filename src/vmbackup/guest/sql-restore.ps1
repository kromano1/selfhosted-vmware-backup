# Attaches database files recovered from a backup, and optionally copies single tables out of them.
# Runs inside the guest. All input comes from a JSON file, so nothing is ever built into a command line.
param([Parameter(Mandatory)][string]$Job)
$ErrorActionPreference = 'Stop'
$dir = Split-Path -Parent $Job
$result = @{ ok = $false; message = '' }
try {
    $j = Get-Content -Raw -LiteralPath $Job | ConvertFrom-Json
    $files = @($j.files | ForEach-Object { Join-Path $j.folder $_ })
    if (-not ($files | Where-Object { $_ -match '\.mdf$' })) { throw 'Choose the .mdf file and its .ldf file' }
    $cs = New-Object System.Data.SqlClient.SqlConnectionStringBuilder
    $cs['Data Source'] = $j.instance
    $cs['Integrated Security'] = $true
    $cs['Initial Catalog'] = 'master'
    $cn = New-Object System.Data.SqlClient.SqlConnection $cs.ConnectionString
    $cn.Open()
    function Invoke-Sql([string]$sql, [hashtable]$p = @{}) {
        $c = $cn.CreateCommand(); $c.CommandText = $sql; $c.CommandTimeout = 0
        foreach ($k in $p.Keys) { [void]$c.Parameters.AddWithValue($k, $p[$k]) }
        $c.ExecuteScalar()
    }
    # Let the SQL Server service account open the files.
    $svc = Invoke-Sql "SELECT TOP 1 service_account FROM sys.dm_server_services WHERE filename LIKE '%sqlservr.exe%'"
    foreach ($f in $files) {
        & "$env:SystemRoot\System32\icacls.exe" $f /grant "${svc}:F" | Out-Null
        if ($LASTEXITCODE) { throw "Could not set permissions on $f" }
    }
    if ((Invoke-Sql 'SELECT COUNT(*) FROM sys.databases WHERE name=@n' @{ '@n' = $j.database }) -gt 0) {
        throw "A database named $($j.database) already exists"
    }
    $q = { param($s) (Invoke-Sql 'SELECT QUOTENAME(@n)' @{ '@n' = $s }) }
    $db = & $q $j.database
    $list = ($files | ForEach-Object { "(FILENAME=N'" + $_.Replace("'", "''") + "')" }) -join ','
    [void](Invoke-Sql "CREATE DATABASE $db ON $list FOR ATTACH")
    $msg = "Attached as $($j.database)"
    if ($j.tables) {
        $to = & $q $j.target_database
        foreach ($t in $j.tables) {
            $schema, $table = $t.Split('.', 2)
            $src = "$db.$(& $q $schema).$(& $q $table)"
            $dst = "$to.$(& $q $schema).$(& $q ($table + '_restored'))"
            [void](Invoke-Sql "SELECT * INTO $dst FROM $src")   # fails, and changes nothing, if it already exists
        }
        $msg = "Copied $($j.tables.Count) table(s) into $($j.target_database) with the ending _restored"
        if ($j.drop_after) {
            [void](Invoke-Sql "ALTER DATABASE $db SET SINGLE_USER WITH ROLLBACK IMMEDIATE; DROP DATABASE $db")
        }
    }
    $cn.Close()
    $result = @{ ok = $true; message = $msg }
} catch {
    $result.message = "$($_.Exception.Message)"
}
$result | ConvertTo-Json -Compress | Set-Content -LiteralPath (Join-Path $dir 'result.json') -Encoding UTF8
exit [int](-not $result.ok)
