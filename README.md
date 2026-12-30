<div align="center">

<img src="src/vmbackup/static/icon.svg" width="84" alt="">

# Selfhosted VMware Backup

**Agentless, incremental, encrypted backup and restore for VMware vSphere 7 and 8.**<br>
You run it yourself on one Linux VM. No licence key, no VM limit, no account.

[![CI](https://github.com/kromano1/selfhosted-vmware-backup/actions/workflows/ci.yml/badge.svg)](https://github.com/kromano1/selfhosted-vmware-backup/actions/workflows/ci.yml)
![vSphere 7 and 8](https://img.shields.io/badge/vSphere-7%20%7C%208-12494a)
![Licence](https://img.shields.io/badge/licence-Apache%202.0-12494a)

[Install](docs/install.md) &nbsp;&bull;&nbsp; [How it works](docs/how-it-works.md) &nbsp;&bull;&nbsp; [Offsite NAS copy](docs/offsite.md) &nbsp;&bull;&nbsp; [Disaster recovery](docs/disaster-recovery.md) &nbsp;&bull;&nbsp; [Updates](docs/updates.md) &nbsp;&bull;&nbsp; [Security](SECURITY.md) &nbsp;&bull;&nbsp; [Limits](docs/limits.md)

</div>

![The console: every VM's restore points over the last 30 days](docs/images/console.png)

> **Try a restore before you rely on it.** Backups have run on a real vSphere 8. Starting a VM straight from its backup has worked there too. Full restores are tested end to end against a simulated vCenter, but not yet confirmed on real ESXi hosts. Back up and restore a VM you do not care about first, and keep your current backups until you trust this one. [What has and has not been tested](docs/testing.md).

## What it does

**Back up**
- Whole VMs, reading only the blocks that changed since last time
- Only chosen files and folders, read from a snapshot so open files are safe
- Application-aware: VSS on Windows, filesystem freeze on Linux, and your own scripts before and after
- VMs picked by name, by vSphere tag, or all of them, with exclusions
- Volumes that snapshots cannot reach, such as physical RDMs, with a small [guest agent](docs/agent.md)

**Restore**
- Start a VM straight from a backup, then move it to real storage while it runs
- A whole VM in place, with its existing settings, writing only what differs. A deleted VM comes back where it was.
- A whole VM somewhere else, with another name, host, storage, network, CPU or memory
- Look inside a backup and view files without downloading them
- One disk, or files and folders, downloaded or copied into a running VM through VMware Tools
- A SQL Server database or table, or an Exchange mailbox or folder *(experimental)*
- Any of these with the network card left disconnected, to look at the VM first
- Everything, from the repository alone, if the backup server is gone: [disaster recovery](docs/disaster-recovery.md)

**Protect the backups**
- AES-256-GCM encryption before anything is written, with deduplication and compression. Or [leave these to the NAS](docs/how-it-works.md#compression-deduplication-and-encryption), for each repository
- Restore points that cannot be deleted until a date you set
- An automatic [copy to another NAS](docs/offsite.md): over the internet without a VPN of your own, over SSH, or on a share. Plus an optional second repository on site
- Boot tests, block-by-block verification, and warnings when a VM changes in a way that looks like ransomware
- Standby replicas, ready to power on

**Control**
- [RPO and RTO](docs/goals.md) that set the defaults for jobs, show which VMs are within them, and alert when one falls behind. One place to set how many days backups are kept, here and on the remote copy
- Web console with search across everything, native Windows app and an HTTPS API
- Automatic retries, a speed limit for working hours, and restore points you can keep for good
- [Reports](docs/reports.md) on the success rate, every VM, failures, restores, storage and the audit log, as a PDF, Excel, CSV or web page
- [Alerts](docs/alerts.md) to Discord, Slack, Teams, Google Chat, Mattermost, Matrix, Telegram, ntfy, Pushover, Gotify, PagerDuty, email or a webhook
- A daily or weekly summary, a warning before a repository is full, and an address for an uptime monitor
- A page for the server itself: processor, memory, network and disks, live and over a month, with what was running
- Works with a program that [switches your NAS off at night](docs/alerts.md#a-nas-that-is-switched-off-at-night): it waits for backups, and copies carry on in the morning
- [Updates from the console](docs/updates.md), published only after every check passes, undone automatically if the new version does not start
- Sign-in with [Active Directory or LDAP](docs/directory.md), with roles by group
- Optional two-factor sign-in, four roles, second-person approval for deletions, and an audit log that shows tampering

| Restore points for one VM | Choosing how to restore |
|---|---|
| ![One VM's history](docs/images/vm.png) | ![Restore choices](docs/images/restore.png) |

## How it fits together

```mermaid
flowchart LR
  subgraph vSphere
    VC[vCenter]
    ESX[ESXi hosts]
    VM[Your VMs]
  end
  subgraph BS[Backup server VM]
    ENG[Backup engine]
    WEB[Console and API]
  end
  VC -- snapshots, changed blocks --> ENG
  VM -- snapshot disks, hot-added --> ENG
  AG[Guest agent] -- HTTPS --> WEB
  WIN[Windows app] -- HTTPS --> WEB
  ENG -- encrypted --> NAS[(NAS on site)]
  NAS -- WireGuard or SSH --> OFF[(NAS offsite)]
  ENG -. runs VMs from backup .-> ESX
```

It needs no VMware VDDK, which Broadcom has withdrawn from public download. Disks are attached to the backup server through the ordinary vSphere API, which works on VMFS, NFS and vSAN.

## Get started

You need vCenter 7 or 8, and an Ubuntu 24.04 or 26.04 VM inside it (4 vCPU, 8 GB of memory, 40 GB of disk).

1. Inside the VM, install:
   ```bash
   git clone https://github.com/kromano1/selfhosted-vmware-backup
   sudo ./selfhosted-vmware-backup/deploy/install.sh
   ```
2. Open the address it prints, enter the setup code it prints (or run `sudo cat /var/lib/vmbackup/setup-code`), and create your account.
3. Connect vCenter under **Settings > vCenter > Add vCenter**. Sign in as an administrator once, and the server makes its own [limited account](docs/vcenter-account.md). Then add a repository on your NAS and create a job.

Then read [the installation guide](docs/install.md) for storage, firewall rules and the Windows app, and set up the [offsite copy](docs/offsite.md).

## What is in this repository

| Folder | |
|---|---|
| `src/vmbackup` | The server: engine, API and web console (Python) |
| `clients/windows` | The Windows app (.NET 10, WPF) |
| `agent` | The guest agent for Windows and Linux (Go, standard library only) |
| `deploy` | Installer, updater, release signing, systemd units, vCenter role script, agent installers |
| `docs` | Guides |
| `tests` | End-to-end tests against a simulated vCenter |

## Licence

Apache 2.0. Not affiliated with or endorsed by VMware, Broadcom or Veeam.
