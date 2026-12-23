<#
.SYNOPSIS
Creates a least-privilege vCenter role for the backup account, and can prepare the backup server VM.
.DESCRIPTION
Create the account in vCenter first, under Administration > Single Sign On > Users and Groups.
The script installs PowerCLI if this PC does not have it, asks for a vCenter administrator, and signs out when it is done.
Nothing is saved. It is safe to run again.
.PARAMETER Server
The vCenter address. Leave it out to use the vCenter you are already connected to.
.PARAMETER Account
The account that gets the role.
.PARAMETER BackupServer
Also prepare this VM: it must be off. Not needed if the installer already did it.
.EXAMPLE
./create-vcenter-role.ps1 -Server vcenter.example.lan
.EXAMPLE
./create-vcenter-role.ps1 -Server vcenter.example.lan -Account 'VSPHERE.LOCAL\svc-vmbackup' -BackupServer vmbackup-01
#>
[CmdletBinding(SupportsShouldProcess)]
param(
    [string]$Server,
    [string]$Account = 'VSPHERE.LOCAL\svc-vmbackup',
    [string]$BackupServer,
    [string]$RoleName = 'VM Backup'
)
$ErrorActionPreference = 'Stop'

$ids = @(
    # Read VMs, take snapshots, and track changes
    'VirtualMachine.State.CreateSnapshot', 'VirtualMachine.State.RemoveSnapshot', 'VirtualMachine.Config.ChangeTracking'
    'VirtualMachine.Provisioning.DiskRandomRead', 'VirtualMachine.Provisioning.GetVmFiles'
    # Attach disks to the backup server
    'VirtualMachine.Config.AddExistingDisk', 'VirtualMachine.Config.RemoveDisk', 'VirtualMachine.Config.DiskLease'
    # Create and start restored VMs
    'VirtualMachine.Inventory.Create', 'VirtualMachine.Inventory.Delete', 'VirtualMachine.Interact.PowerOn', 'VirtualMachine.Interact.PowerOff'
    'VirtualMachine.Config.AddNewDisk', 'VirtualMachine.Config.AddRemoveDevice', 'VirtualMachine.Config.EditDevice'
    'VirtualMachine.Config.AdvancedConfig', 'VirtualMachine.Config.CPUCount', 'VirtualMachine.Config.Memory'
    'VirtualMachine.Config.Settings', 'VirtualMachine.Config.Resource', 'VirtualMachine.Config.Rename', 'VirtualMachine.Config.Annotation'
    'Datastore.AllocateSpace', 'Datastore.Browse', 'Datastore.FileManagement', 'Network.Assign', 'Resource.AssignVMToPool'
    # Scripts and files inside guests, through VMware Tools
    'VirtualMachine.GuestOperations.Query', 'VirtualMachine.GuestOperations.Execute', 'VirtualMachine.GuestOperations.Modify'
    # Run a VM from a backup, then move it to real storage
    'Host.Config.Storage', 'Resource.HotMigrate', 'Resource.ColdMigrate'
    # Encrypted VMs and new virtual TPMs
    'Cryptographer.Access', 'Cryptographer.AddDisk', 'Cryptographer.EncryptNew', 'StorageProfile.View'
)

if (-not (Get-Module -ListAvailable -Name VMware.VimAutomation.Core)) {
    $module = if ($PSVersionTable.PSVersion -ge [version]'7.4') { 'VCF.PowerCLI' } else { 'VMware.PowerCLI' }
    $answer = Read-Host "This PC needs VMware's PowerShell module ($module). Install it for your user? It takes a few minutes [Y/n]"
    if ($answer -and $answer -notmatch '^\s*y') { throw "Install it yourself, then run this again: Install-Module $module -Scope CurrentUser -AllowClobber" }
    # Hyper-V has commands with the same names, such as Get-VM. AllowClobber lets both be installed.
    Install-Module -Name $module -Scope CurrentUser -AllowClobber -Force
}
# Loaded on purpose, so that Get-VM means VMware's and not Hyper-V's here.
Import-Module -Name VMware.VimAutomation.Core

$mine = $null
if (-not $Server) {
    $vi = @($global:DefaultVIServers | Where-Object IsConnected)
    if ($vi.Count -gt 1) { throw 'You are connected to more than one vCenter. Say which with -Server.' }
    if (-not $vi) { $Server = Read-Host 'vCenter address' }
}
if ($Server) {
    $rule = (Get-PowerCLIConfiguration).InvalidCertificateAction | Where-Object { "$_" -ne 'Unset' }
    # Out of the box PowerCLI refuses vCenter's own certificate. Asking about it is what a browser does.
    if (-not $rule) { Set-PowerCLIConfiguration -InvalidCertificateAction Prompt -Scope User -Confirm:$false | Out-Null }
    $admin = Get-Credential -UserName 'administrator@vsphere.local' -Message 'A vCenter administrator. Used once and not saved.'
    $mine = Connect-VIServer -Server $Server -Credential $admin
    $vi = $mine
}

try {
    $have = Get-VIPrivilege -PrivilegeItem -Server $vi
    $privileges = @($have | Where-Object Id -In $ids)
    $missing = @($ids | Where-Object { $_ -notin $have.Id })
    if ($missing) { Write-Warning "This vCenter does not have: $($missing -join ', ')" }

    $role = Get-VIRole -Name $RoleName -Server $vi -ErrorAction SilentlyContinue
    if ($role) {
        $add = @($privileges | Where-Object Id -NotIn $role.PrivilegeList)
        if ($add) { $role = Set-VIRole -Role $role -AddPrivilege $add -Server $vi }
    } else {
        $role = New-VIRole -Name $RoleName -Privilege $privileges -Server $vi
    }

    $top = Get-Folder -NoRecursion -Server $vi
    $old = Get-VIPermission -Entity $top -Server $vi | Where-Object Principal -EQ $Account
    if ($old) {
        Set-VIPermission -Permission $old -Role $role -Propagate:$true | Out-Null
    } else {
        try { New-VIPermission -Entity $top -Principal $Account -Role $role -Propagate:$true -Server $vi | Out-Null }
        catch { throw "vCenter did not accept '$Account'. Create that user first, under Administration > Single Sign On > Users and Groups. ($_)" }
    }
    Write-Output "$Account now has the role '$RoleName' on the whole inventory"

    if ($BackupServer) {
        $vm = Get-VM -Name $BackupServer -Server $vi
        if ($vm.PowerState -ne 'PoweredOff') { throw "Shut down $BackupServer first, then run this again" }
        New-AdvancedSetting -Entity $vm -Name disk.EnableUUID -Value TRUE -Force -Confirm:$false | Out-Null
        $spare = @(Get-ScsiController -VM $vm | Where-Object Type -EQ ParaVirtual)
        if ($spare.Count -lt 2) {
            # A separate controller for backups keeps attached disks away from the system disk.
            $spec = New-Object VMware.Vim.VirtualMachineConfigSpec
            $dev = New-Object VMware.Vim.VirtualDeviceConfigSpec
            $dev.Operation = 'add'
            $dev.Device = New-Object VMware.Vim.ParaVirtualSCSIController
            $dev.Device.Key = -1
            $dev.Device.BusNumber = 1 + ((Get-ScsiController -VM $vm).ExtensionData.BusNumber | Measure-Object -Maximum).Maximum
            $dev.Device.SharedBus = 'noSharing'
            $spec.DeviceChange = @($dev)
            $vm.ExtensionData.ReconfigVM($spec)
        }
        Write-Output "$BackupServer is ready. Start it and run deploy/install.sh inside it."
    }
} finally {
    if ($mine) { Disconnect-VIServer -Server $mine -Confirm:$false }
}
