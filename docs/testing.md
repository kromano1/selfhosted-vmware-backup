# What has been tested

**Automatically, on every change**
- Repository: encryption, deduplication, corruption, tampering, clean-up, interrupted writes, index rebuild, copies
- Leaving compression and deduplication to the NAS, on a real ZFS pool
- Engine against a simulated vCenter with the real VMware client library: full and incremental backups, retention, failures, crash clean-up, restore somewhere else with other settings, restore in place of a VM that exists and of one that was deleted, single disk, replicas, and starting a VM from a backup
- Alerts: what each service is sent, its size limits, retries, and that a token never goes to another server or into an error
- File browsing, viewing and file-level backup on a real ext4 filesystem
- Publishing a version and a server picking it up with its Windows app, between real git repositories
- The NFS server, with an independent NFS client library and mounted by the Linux kernel
- Sign-in, roles, approvals and the audit log, plus a check that every API route needs a session
- Offsite copies to a folder and over a real SSH connection: resuming order, how long backups stay there, retries after a dropped connection, copy hours, bringing backups back, damage repair, a changed host key
- Links over the internet: a real WireGuard tunnel between two networks, with the line cut during a copy
- Directory sign-in with a real OpenLDAP server: roles, wrong and empty passwords, certificates, a server that is down, people who leave
- The guest agent on real Windows shadow copies and real Linux LVM snapshots
- That every window of the Windows app opens, and that the running program can replace itself
- On real Ubuntu 24.04 and 26.04 machines, with real NFS and SMB servers: finding, testing, connecting and removing shares through the console, backing up, reading back and cleaning up data on each, and reconnecting by itself
- On real Ubuntu 24.04 and 26.04 machines, with Docker as the other NAS and the text from the console pasted into it: a link with the port on either side, a link through Tailscale with a Headscale server, a copy on an NFS share, the link coming back after a restart, and that the other NAS cannot reach the console
- On real Ubuntu 24.04 and 26.04 machines: the installer, an update started from the console's API, a broken version being undone with its settings, and the updater refusing unsigned, forged, renamed and older releases

**Seen working on a real vSphere 8 with TrueNAS**
- Connecting vCenter, and a TrueNAS share over NFS
- A first backup of an Ubuntu VM (46.6 GB in 5 minutes) and an incremental one after it (24 MB in 13 seconds)
- Opening that backup and listing its files
- An update from the console, from 0.3.0 to 1.0.0
- Starting a VM from its backup, with ESXi mounting it over NFS

**Tried once by hand**
- Directory sign-in with a Samba domain controller, which behaves like Active Directory: groups within groups, `EXAMPLE\sam` and `sam@example.lan`, disabled accounts, LDAPS and StartTLS

**Not tested anywhere yet**
- Directory sign-in with a Windows domain controller
- An offsite copy between two real places over the internet, and with Tailscale's own service
- Pasting the text into a real TrueNAS or Synology. Its format is Docker's own, which both use.
- Restoring a whole VM or a disk on real ESXi hosts, in place or somewhere else. The simulator has no guest OS, block data or change tracking, so those parts are stand-ins.
- Alerts to the real services. Their message formats follow each service's documentation, so use **Send a test**.
- ESXi 7
- Real VSS quiescing through VMware Tools
- A move to storage that starts by itself, is cancelled, or goes on after a restart
- SQL Server and Exchange restores, encrypted VMs, and new virtual TPMs

## Your first test

Use a small VM you can lose, and stop if any step fails.

1. Back it up. Check in vCenter that no snapshot is left and that nothing is still attached to the backup server.
2. Change a file inside it and back it up again. The second run should read only a few megabytes.
3. Restore it somewhere else with the network disconnected, power that on, and find the changed file.
4. Restore one file from the first backup.
5. Start it from the backup, then move it to storage.
6. Restore it in place.
7. Delete it in vCenter, then restore it in place again. Check its folder, network and MAC address.

## Run the tests

```bash
pip install -e '.[dev]'
git clone --depth 1 -b v0.52.0 https://github.com/vmware/govmomi
python tests/fix_vcsim.py govmomi
(cd govmomi/vcsim && go build .)
VCSIM=$PWD/govmomi/vcsim/vcsim pytest
```
