# What has been tested

**Automatically, on every change**
- Repository: encryption, deduplication, corruption, tampering, clean-up, interrupted writes, index rebuild, copies
- Engine against a simulated vCenter with the real VMware client library: full and incremental backups, retention, failures, crash clean-up, new-VM restore, roll-back, single disk, replicas, and starting a VM from a backup
- File browsing and file-level backup on a real ext4 filesystem
- The NFS server, with an independent NFS client library and mounted by the Linux kernel
- Sign-in, roles, approvals and the audit log, plus a check that every API route needs a session
- Offsite copies to a folder and over a real SSH connection: resuming order, held-back deletions, damage repair, a changed host key
- The guest agent on real Windows shadow copies and real Linux LVM snapshots
- That every window of the Windows app opens, and that the running program can replace itself
- On real Ubuntu 24.04 and 26.04 machines, with real NFS and SMB servers: finding, testing, connecting and removing shares through the console, backing up, reading back and cleaning up data on each, and reconnecting by itself
- On real Ubuntu 24.04 and 26.04 machines: the installer, an update started from the console's API, a broken version being undone with its settings, and the updater refusing unsigned, forged, renamed and older releases

**Not tested anywhere yet**
- The first release published to GitHub, and the Windows app fetching itself from one
- A TrueNAS or other NAS product. The NFS and SMB servers in the tests are the ones that come with Ubuntu
- The vCenter role script and the permission test. They are tested in real PowerShell against stand-ins, and against the simulator
- Real vCenter and ESXi 7 or 8. The simulator has no guest OS, block data or change tracking, so those parts are stand-ins.
- The installer turning on `disk.EnableUUID`, and the restart that applies it. It is tested against the simulator.
- Hot-adding a disk, and Linux finding it
- Real VSS quiescing through VMware Tools
- ESXi mounting the NFS datastore, and Storage vMotion from it
- SQL Server and Exchange restores, encrypted VMs, and new virtual TPMs

## Your first test

Use a small VM you can lose, and stop if any step fails.

1. Back it up. Check in vCenter that no snapshot is left and that nothing is still attached to the backup server.
2. Change a file inside it and back it up again. The second run should read only a few megabytes.
3. Restore it as a new VM, power that on, and find the changed file.
4. Restore one file from the first backup.
5. Start it from the backup, then move it to storage.
6. Roll the original back.

## Run the tests

```bash
pip install -e '.[dev]'
git clone --depth 1 -b v0.52.0 https://github.com/vmware/govmomi
python tests/fix_vcsim.py govmomi
(cd govmomi/vcsim && go build .)
VCSIM=$PWD/govmomi/vcsim/vcsim pytest
```
