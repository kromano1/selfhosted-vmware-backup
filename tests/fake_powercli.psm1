# Stands in for VMware's module and records what the role script asks of it.
$global:DefaultVIServers = @()
function Log($n, $d) { Add-Content $env:FAKE_LOG (@{ cmd = $n; data = "$d" } | ConvertTo-Json -Compress) }
function Get-PowerCLIConfiguration { [pscustomobject]@{ InvalidCertificateAction = $env:FAKE_CERT } }
function Set-PowerCLIConfiguration { param($InvalidCertificateAction, $Scope, [switch]$Confirm) Log certs $InvalidCertificateAction }
function Connect-VIServer { param($Server, $Credential) Log connect "$Server $($Credential.UserName)"; [pscustomobject]@{ Name = $Server; IsConnected = $true } }
function Disconnect-VIServer { param($Server, [switch]$Confirm) Log disconnect $Server.Name }
function Get-VIPrivilege { param([switch]$PrivilegeItem, $Server) $env:FAKE_IDS -split ',' | ForEach-Object { [pscustomobject]@{ Id = $_ } } }
function Get-VIRole { [CmdletBinding()] param($Name, $Server) if ($env:FAKE_ROLE) { [pscustomobject]@{ Name = $Name; PrivilegeList = $env:FAKE_ROLE -split ',' } } }
function New-VIRole { param($Name, $Privilege, $Server) Log newrole ($Privilege.Id -join ','); [pscustomobject]@{ Name = $Name } }
function Set-VIRole { param($Role, $AddPrivilege, $Server) Log setrole ($AddPrivilege.Id -join ','); $Role }
function Get-Folder { param([switch]$NoRecursion, $Server) [pscustomobject]@{ Name = 'Datacenters' } }
function Get-VIPermission { param($Entity, $Server) if ($env:FAKE_PERM) { [pscustomobject]@{ Principal = $env:FAKE_PERM } } }
function New-VIPermission { param($Entity, $Principal, $Role, [switch]$Propagate, $Server)
    if ($env:FAKE_NOUSER) { throw 'user not found' }
    Log newperm "$Principal $($Role.Name) $($Entity.Name) $Propagate" }
function Set-VIPermission { param($Permission, $Role, [switch]$Propagate) Log setperm "$($Permission.Principal) $Propagate" }
Export-ModuleMember -Function *
