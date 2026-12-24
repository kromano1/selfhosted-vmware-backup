# Limits

| | |
|---|---|
| Physical RDMs, independent and shared disks | Skipped by VM backups, with a warning. Use the guest agent. |
| Browsing files | NTFS, ext, XFS and Btrfs work, on plain partitions or LVM. ReFS, BitLocker, LUKS and Windows deduplicated volumes do not. |
| Restoring files into a guest | Permissions and links are not carried over. Use a disk or VM restore when they matter. |
| SQL Server | The database returns to the moment of the backup. There is no transaction log backup or point-in-time restore, and logs are not truncated: keep your own log backup job for databases in the full recovery model. |
| Exchange | On-premises only. Restores a mailbox or folders, not single messages. |
| Boot order settings | NVRAM is not saved. Windows and most Linux systems find their boot loader anyway. |
| Restoring a deleted VM in place | Its tags, permissions, DRS and HA rules, storage policies and PCI devices are not in the backup. Give it its tag again if a job picks VMs by tag. |
| Backup server | One per vCenter, on Linux, on a host that sees the datastores |
| Not supported | Standalone ESXi without vCenter, other hypervisors, tape, storage-array snapshots, continuous replication |
