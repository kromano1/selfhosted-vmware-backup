# The vCenter account

The backup server signs in to vCenter with an account of its own. Give it a role with only what backups and restores need, which is much less than an administrator has. It can still read and delete VMs, so give it a long password that you use nowhere else. The console has these steps too, under **Settings > vCenter > How to make the account**.

## With the script

You need a Windows PC with PowerShell. PowerShell 7.4 or later is best.

1. **Add the user.** In vCenter, open **Administration > Single Sign On > Users and Groups**, choose the domain `vsphere.local`, and add `svc-vmbackup` with a long password.

2. **Get the script.** Download it from the console, or copy it from the server:

   ```powershell
   cd ~\Downloads
   scp YOU@BACKUP-SERVER:selfhosted-vmware-backup/deploy/create-vcenter-role.ps1 .
   ```

3. **Run it** with your vCenter's address:

   ```powershell
   Unblock-File .\create-vcenter-role.ps1
   .\create-vcenter-role.ps1 -Server vcenter.example.lan
   ```

   It installs VMware's PowerShell module if the PC has none, asks for a vCenter administrator, makes the role and gives it to the account. The administrator's password is used once and not saved. Running it again is safe.

4. **Connect.** In the console, choose **Settings > vCenter > Add vCenter**, sign in as `svc-vmbackup@vsphere.local`, and choose **Test sign-in**. It checks the password, every permission below, and that vCenter can see the backup server. Nothing is changed.

Another account name works too: add `-Account 'VSPHERE.LOCAL\another-name'`.

## Each step yourself

```powershell
Install-Module VCF.PowerCLI -Scope CurrentUser -AllowClobber
Import-Module VMware.VimAutomation.Core
Set-PowerCLIConfiguration -InvalidCertificateAction Prompt -Scope User -Confirm:$false
Connect-VIServer vcenter.example.lan -Credential (Get-Credential administrator@vsphere.local)
.\create-vcenter-role.ps1
Get-VIPermission -Principal 'VSPHERE.LOCAL\svc-vmbackup'
Disconnect-VIServer -Confirm:$false
```

For vCenter 7, or PowerShell older than 7.4, install `VMware.PowerCLI` instead of `VCF.PowerCLI`.

## By hand in vCenter

Under **Administration > Roles**, make a role with the permissions below. Then give it to the account on the top item of the inventory, with **Propagate to children** ticked. Some names differ slightly between vSphere 7 and 8.

| In vCenter | Tick these | Needed for |
|---|---|---|
| Virtual machine > Snapshot management | Create snapshot, Remove snapshot | Back up VMs |
| Virtual machine > Provisioning | Allow read-only disk access, Allow virtual machine download | Back up VMs |
| Virtual machine > Change Configuration | Acquire disk lease, Add existing disk, Add new disk, Add or remove device, Advanced configuration, Change CPU count, Change Memory, Change Settings, Change resource, Modify device settings, Remove disk, Rename, Set annotation, Toggle disk change tracking | Back up and restore VMs |
| Virtual machine > Edit inventory | Create new, Remove | Restore VMs |
| Virtual machine > Interaction | Power on, Power off | Restore VMs |
| Datastore | Allocate space, Browse datastore, Low level file operations | Restore VMs |
| Network | Assign network | Restore VMs |
| Resource | Assign virtual machine to resource pool | Restore VMs |
| Virtual machine > Guest operations | Guest operation modifications, Guest operation program execution, Guest operation queries | Scripts and files inside VMs (optional) |
| Host > Configuration | Storage partition configuration | Run a VM from a backup (optional) |
| Resource | Migrate powered off virtual machine, Migrate powered on virtual machine | Run a VM from a backup (optional) |
| Cryptographic operations | Direct Access, Add disk, Encrypt new | Encrypted VMs and virtual TPMs (optional) |
| VM storage policies | View VM storage policies | Encrypted VMs and virtual TPMs (optional) |

## If something goes wrong

| What you see | What to do |
|---|---|
| Commands are already available on this system | The PC has Hyper-V, whose commands share names with VMware's. Add `-AllowClobber`. The script does that itself. To choose one later, write `Hyper-V\Get-VM` or `VMware.VimAutomation.Core\Get-VM`. |
| `Connect-VIServer` is not recognized | The module is not installed, or its installation failed. Look for a red error above. |
| Running scripts is disabled, or the script is not digitally signed | Run `Unblock-File .\create-vcenter-role.ps1`, then `Set-ExecutionPolicy -Scope Process RemoteSigned`. |
| vCenter did not accept the account | Add the user first, and check the spelling. |
| Backups stop after some months | The account's password may have expired. See the password policy under **Administration > Single Sign On > Configuration**, then type the new one under **Settings > vCenter > Edit**. |
