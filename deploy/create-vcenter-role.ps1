<#
.SYNOPSIS
Creates a least-privilege vCenter role for the backup account, and prepares the backup server VM.
.DESCRIPTION
Needs PowerCLI and an administrator session: Connect-VIServer vcenter.example.lan
.EXAMPLE
./create-vcenter-role.ps1 -Account 'VSPHERE.LOCAL\svc-vmbackup' -BackupServer vmbackup-01
#>
[CmdletBinding(SupportsShouldProcess)]
param(
    [Parameter(Mandatory)][string]$Account,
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
$have = Get-VIPrivilege -PrivilegeItem
$privileges = $have | Where-Object Id -In $ids
$missing = $ids | Where-Object { $_ -notin $have.Id }
if ($missing) { Write-Warning "This vCenter does not have: $($missing -join ', ')" }

$role = Get-VIRole -Name $RoleName -ErrorAction SilentlyContinue
if ($role) {
    Set-VIRole -Role $role -AddPrivilege $privileges | Out-Null
} else {
    $role = New-VIRole -Name $RoleName -Privilege $privileges
}
New-VIPermission -Entity (Get-Folder -NoRecursion) -Principal $Account -Role $role -Propagate:$true | Out-Null
Write-Output "$Account now has the role '$RoleName' on the whole inventory"

if ($BackupServer) {
    $vm = Get-VM -Name $BackupServer
    if ($vm.PowerState -ne 'PoweredOff') { throw "Shut down $BackupServer first, then run this again" }
    New-AdvancedSetting -Entity $vm -Name disk.EnableUUID -Value TRUE -Force -Confirm:$false | Out-Null
    $spare = Get-ScsiController -VM $vm | Where-Object Type -EQ ParaVirtual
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
