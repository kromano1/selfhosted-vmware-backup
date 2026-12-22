# Selfhosted VMware Backup

Agentless, incremental, encrypted backup and restore for VMware vSphere 7 and 8. You run it yourself on one Linux VM. There is no licence key, no VM limit and no account.

![The console, showing each VM's restore points over the last 30 days](docs/images/console.png)

> **Status: 0.1, not yet proven on real ESXi hosts.** The engine is tested end to end against a simulated vCenter. Back up and restore a VM you do not care about first, and keep your current backups until you trust this one. [What has and has not been tested](docs/testing.md).

## What it does

**Back up**
- Whole VMs, reading only the blocks that changed since last time
- Only chosen files and folders, read from a snapshot so open files are safe
- Application-aware: VSS on Windows, filesystem freeze on Linux, and your own scripts before and after
- VMs picked by name, by vSphere tag, or all of them, with exclusions
- Volumes that snapshots cannot reach, such as physical RDMs, with a small [guest agent](docs/agent.md)

**Restore**
- Start a VM straight from a backup, then move it to real storage while it runs
- A whole VM as a new one, or roll the original back by writing only what differs
- One disk, or files and folders, downloaded or copied into a running VM through VMware Tools
- A SQL Server database or table, or an Exchange mailbox or folder *(experimental)*
- Everything, from the repository alone, if the backup server is gone: [disaster recovery](docs/disaster-recovery.md)

**Protect the backups**
- AES-256-GCM encryption before anything is written, with deduplication and compression
- Restore points that cannot be deleted until a date you set
- A second copy in another repository, and an offsite copy in S3-compatible storage with Object Lock
- Boot tests, block-by-block verification, and warnings when a VM changes in a way that looks like ransomware
- Standby replicas, ready to power on

**Control**
- Web console, native Windows app and an HTTPS API
- Two-factor sign-in, four roles, second-person approval for deletions, and an audit log that shows tampering

It needs no VMware VDDK, which Broadcom has withdrawn from public download. Disks are attached to the backup server through the ordinary vSphere API, which works on VMFS, NFS and vSAN.

## Get started

You need vCenter 7 or 8, and an Ubuntu 24.04 VM inside it (4 vCPU, 8 GB of memory, 40 GB of disk).

1. From PowerCLI, create a limited vCenter account and prepare the VM:
   ```powershell
   ./deploy/create-vcenter-role.ps1 -Account 'VSPHERE.LOCAL\svc-vmbackup' -BackupServer vmbackup-01
   ```
2. Inside the VM, mount your backup storage under `/mnt`, then install:
   ```bash
   git clone https://github.com/kromano1/selfhosted-vmware-backup
   sudo ./selfhosted-vmware-backup/deploy/install.sh
   ```
3. Open the address it prints, enter the setup code, connect vCenter, add a repository and create a job.

[Full installation guide](docs/install.md) · [How it works](docs/how-it-works.md) · [Security](SECURITY.md) · [Limits](docs/limits.md)

## Licence

Apache 2.0. Not affiliated with or endorsed by VMware, Broadcom or Veeam.
