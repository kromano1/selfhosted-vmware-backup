# Installation

## 1. The VM

| | |
|---|---|
| System | Ubuntu Server 24.04 or 26.04, in the vCenter it protects |
| Size | 4 vCPU, 8 GB of memory, 40 GB of disk ([what each is for](#how-much-this-vm-needs)) |
| CPU option | *Expose hardware assisted virtualization to the guest OS*, so files in backups open in seconds |
| Host | Must see every datastore that holds VMs you back up |
| Settings | `disk.EnableUUID` = `TRUE`, and a VMware Paravirtual SCSI controller |
| Never | Snapshot it, encrypt it (unless you back up encrypted VMs), or let another tool back it up while jobs run |

Only this VM needs `disk.EnableUUID`, not the VMs you back up. It gives each attached disk a unique ID, so a restore can never go to the wrong one.

You do not have to set it yourself. If it is missing, the installer offers to turn it on: it asks for your vCenter address and sign-in, shows the certificate to compare, finds this VM and changes that one setting. The sign-in is used once and not saved. Enter accepts the suggested answer at every question, so look at the certificate before you press it. The VM then restarts, and you run the installer again.

Two other ways, both with the VM off:
- `deploy/create-vcenter-role.ps1 -Server VCENTER -BackupServer NAME`, which also adds a separate disk controller for backups
- By hand: **Edit Settings > Advanced Parameters** in vSphere 8, or **Edit Settings > VM Options > Advanced > Edit Configuration** in vSphere 7

### How much this VM needs

| | To try it out | Recommended | Many or large VMs |
|---|---|---|---|
| vCPU | 2 | 4 | 8 |
| Memory | 4 GB | 8 GB | 16 GB |
| Disk | 30 GB | 40 GB | 100 GB |

- **CPU** sets the speed of backups. Each one compresses, encrypts and checks roughly 100 to 150 MB per second, until your storage or network is the limit. As a measured example, a first backup of 46.6 GB took 5 minutes with 2 vCPUs, and the next one 13 seconds, because only changes are read.
- **Memory:** the service itself stays below about 500 MB. Each backup you open to look at files takes about 800 MB more, and four can be open at once.
- **Disk** holds Ubuntu, two versions of this program and an index of about 160 MB for each TB of stored backups. Leave room for the files you download, which are packed here first, and for what a VM writes while it runs straight from a backup. The backups themselves go to your NAS.
- **Network:** 10 Gbit/s between this VM and the NAS is worth having. At 1 Gbit/s the network allows about 110 MB per second of new data.

**Is it enough?** The **Server resources** page in the console shows processor, memory, network and disk use, live and over the last month, together with the backups that ran. It says so when the processor was the limit, memory was short or the disk is nearly full.

**Hardware virtualization.** To look inside a backup safely, this server starts a tiny isolated VM of its own. Without hardware virtualization that takes one to three minutes, with it a few seconds. Shut this VM down, choose **Edit Settings > CPU** in vCenter, and tick **Expose hardware assisted virtualization to the guest OS**. `ls /dev/kvm` on the server shows whether it is on.

With NFS datastores, keep this VM on the same host as the VMs it backs up where you can. On NFSv3, removing a snapshot can pause a VM for several seconds when the disk was attached from a different host.

## 2. Storage

Use storage that does not also hold your VMs. The console connects to it, so there is nothing to do on this server.

On the NAS, share a folder in one of these ways:

- **NFS:** let this server's address open the share, and map all users to one account that owns the folder. In TrueNAS that is **Mapall User** and **Mapall Group** under the share's advanced options.
  If you rename or delete that account later, choose it again in the share. TrueNAS keeps the share working until its next restart and then leaves it out, and this server is told that access is denied.
- **SMB:** make a user for this server that may write to the share, with a password that opens nothing else.

Then, after installing, choose **Repositories > Add repository** in the console. **Find shares** lists what the NAS offers. The server tries the share out before it saves anything, and says what to change on the NAS if it cannot write there. It connects again by itself after a restart, and within a minute when a NAS comes back. **NAS settings** changes the address or password later.

The suggested folder carries the name of this site, such as `vmbackup-Main-office`, so that several sites can use one NAS. Change the name right there, or later under **Settings > General**. It starts as the name of this machine. Folders that exist keep their names.

### A share or disk you mount yourself

This works too: choose **A folder already on this server**. For an NFS share, in `/etc/fstab`:

```
nas.example.lan:/mnt/tank/backup-store  /mnt/backup-store  nfs  vers=4.2,hard,noatime,nosuid,nodev,noexec,_netdev  0 0
```

The `vmbackup` user must own the folder. On the NAS, either map all users to one account that owns the share, or create a user with the same numeric ID as `id -u vmbackup`. Export it to this VM only.

If the NAS sleeps or shuts down at night, schedule jobs, and the daily clean-up in **Settings > General**, for when it is on.

## 3. The vCenter account

The backup server signs in to vCenter with an account of its own that has a limited role. It makes that account for you: after installing, choose **Settings > vCenter > Add vCenter** in the console, or run `sudo vmbackup add-vcenter` on the server, and sign in as a vCenter administrator once. [The vCenter account](vcenter-account.md) has the details, and a script if you would rather make it yourself.

## 4. Install

```bash
sudo ./deploy/install.sh
```

Later versions can be installed from the console: see [Updates](updates.md). Running this again after `git pull` works too. Either way, settings and backups stay in place, and the old version comes back if the new one does not start.

It prints the address, the certificate fingerprint and a one-time setup code. The console asks for that code when you create the first administrator. To see it again:

```bash
sudo cat /var/lib/vmbackup/setup-code
```

The file is gone once the first administrator exists. If someone else created that account before you did, the server is not yours to trust: install it again.

Compare the certificate fingerprint with the one your browser shows before you go past its warning.

To use your own certificate, run `systemctl edit vmbackup`:

```
[Service]
ExecStart=
ExecStart=/opt/vmbackup/venv/bin/vmbackup serve --state /var/lib/vmbackup --cert /etc/vmbackup/tls.crt --key /etc/vmbackup/tls.key
```

The Windows app and guest agents pin the certificate, so they must be told about a new one.

### The server's time

Jobs, hours for copying, the daily clean-up and summaries follow the server's time zone, which on Ubuntu is often UTC. Choose yours under **Settings > General > Set the server time**. If it differs from your computer's, the console says so. It changes only this program, not the machine.

## 5. Firewall

| From | To | Port | For |
|---|---|---|---|
| Your management network | This server | 443/tcp | Console, Windows app |
| Your management network | This server | 80/tcp | Only sends http:// on to https://. Optional |
| The internet, only for an [offsite link](offsite.md) with the port here | This server | 51820/udp | The other NAS |
| Machines with the agent | This server | 443/tcp | Agent backups |
| This server | vCenter | 443/tcp | Everything |
| This server | ESXi hosts | 443/tcp | Files and scripts in guests |
| This server | github.com | 443/tcp, or 22/tcp with a deploy key | Updates |
| This server | Offsite NAS | 22/tcp | Offsite copy, if you use SSH |
| ESXi hosts | This server | 111, 2049/tcp | Only while a VM runs from a backup |

### Coming from version 1.7 or older

The console was on port 8443 then. After the update it is on 443, and **port 8443 goes on working**, so guest agents, Windows apps, uptime monitors and bookmarks need no change. If a firewall stands between you and this server, allow 443 and 80 as well.

To give up the old port, change the address in the Windows app and in your monitor, enrol the guest agents again with the new address, and untick **Also answer on the old port 8443** under **Settings > General**.

If another program already uses port 443 on this server, the console stays on 8443. To choose a port yourself, run `sudo systemctl edit vmbackup` and enter:

```
[Service]
ExecStart=
ExecStart=/opt/vmbackup/venv/bin/vmbackup serve --state /var/lib/vmbackup --port 9443
```

## 6. The Windows app

Download `VMwareBackup.exe` from a release or the latest build, and run it. It needs no installation. Once the server has a copy, you can also download it from **Settings > Updates**, and the app then updates itself from your server. On first connection it shows the server's fingerprint for you to compare.

It covers daily work: status, running jobs, files, new-VM restores and starting a VM from a backup. Setup and the less common restores are in the web console.
