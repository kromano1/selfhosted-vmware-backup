# The vCenter account

The backup server signs in to vCenter with an account of its own. It has a role with only what backups and restores need, which is much less than an administrator has. It can still read and delete VMs.

## Let the server make it

In the console, choose **Settings > vCenter > Add vCenter**, leave **The account for backups** on **Make it for me**, and sign in as a vCenter administrator. The server then:

1. makes the user `svc-vmbackup` in vCenter's own domain, usually `vsphere.local`, with a long random password,
2. makes the role **VM Backup** with the permissions below, or adds what is missing from it,
3. gives the account that role on everything, and connects with it.

On the server itself, the same thing is one command. It asks for what it needs, and Enter takes the suggested answer:

```bash
sudo vmbackup add-vcenter
```

The administrator's password is used for this once. It is not saved and not logged. It goes only to the vCenter whose certificate you confirmed.

**An account that is there already** is not changed until you say so. With a new password, anything else that signs in with it stops working.

**A vCenter that is connected already** has the button **Set up the account**. It makes the role and the permissions complete again, for example after an update that needs a new one. It can also give the account a new password, which is the quickest way out when it is locked or its password has expired.

### Its password does not run out

Passwords in vCenter expire, after 90 days unless you changed that. The server gives an account that it made a new password when half of that time is over. If this keeps failing, you get an alert 14 days before the old one ends. **Settings > vCenter** shows when the next one is due.

- A password that you type yourself, under **Edit** or with **I have one already**, is not touched. Renewing it is up to you.
- After you restore the settings of an old server to a new one, the copy may hold an older password. Choose **Set up the account** with a new password.

## With the script

Choose this if you do not want to type an administrator's password into the backup server. You need a Windows PC with PowerShell. PowerShell 7.4 or later is best.

1. **Add the user.** In vCenter, open **Administration > Single Sign On > Users and Groups**, choose the domain `vsphere.local`, and add `svc-vmbackup` with a long password that you use nowhere else.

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

4. **Connect.** In the console, choose **Settings > vCenter > Add vCenter** and **I have one already**, sign in as `svc-vmbackup@vsphere.local`, and choose **Test sign-in**. It checks the password, every permission below, and that vCenter can see the backup server. Nothing is changed.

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
| vCenter rejected the user name or password | This is never about permissions. Check the spelling, and use the full name, such as `svc-vmbackup@vsphere.local`. **Test sign-in** also says whether the account is locked or its password has expired. Or choose **Set up the account** and tick the new password. |
| Not allowed to make users | The administrator you used is not one of vCenter's own domain. Use `administrator@vsphere.local`. |
| Backups stop after some months | The account's password may have expired. Choose **Set up the account**, and tick the new password. The server renews it from then on. |
