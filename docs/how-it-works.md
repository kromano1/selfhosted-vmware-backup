# How it works

## A backup

1. Leftovers from any interrupted run are cleaned up first: attached disks, then snapshots.
2. Changed block tracking is turned on if it was off.
3. Your *before* script runs in the guest, then VMware Tools quiesces it and vCenter takes a snapshot. Your *after* script runs straight away, so the application is held only for seconds.
4. vCenter says which areas changed since the last backup.
5. The snapshot's disks are hot-added to the backup server, read-only in effect, and the changed 1 MB blocks are read.
6. Each block is hashed. New ones are compressed, encrypted and stored. All-zero blocks take no space.
7. The disks are detached, **then** the snapshot is removed. That order matters: the other way round leaves the VM needing consolidation.
8. The manifest is written last, after everything it refers to is safely on disk.

Every restore point is complete by itself. There is no chain of incrementals to merge or to break.

Every seven days (you can change this) all allocated blocks are read again, in case vSphere's change tracking missed something. Deduplication means this stores almost nothing.

### Pausing and cancelling

A running job has **Pause** and **Cancel** buttons on the Jobs page, in the window about the run and in the Windows app.

- **Pause** stops reading at once and keeps what was read. **Resume** goes on at the same place. The VM being read keeps its snapshot meanwhile, and a snapshot grows while the VM writes, so a paused job continues by itself after 4 hours. Resume it and pause it again for another 4 hours. An update of the server waits for a paused job.
- **Cancel** ends the run. VMs that are finished keep their new backup, the one being read gets none, and its snapshot is removed. Older backups are not touched, and the job runs again at its next time.

Restores, offsite copies and guest agent backups can be cancelled, but not paused.

## The repository

```
vmbackup-repo.json      settings and the wrapped key
packs/ab/abcd...        about 64 MB each: encrypted chunks and an encrypted index
points/<vm>/<id>.vmbp   one encrypted manifest per restore point
settings/<date>.json    an encrypted copy of the server's own settings
```

Files are created or deleted, never changed. Clean-up refuses to delete anything if a single manifest cannot be read.

## Starting a VM from a backup

The server publishes the restore point as an NFS datastore, and vCenter creates a VM on it. Reads come from the repository. Writes go to a separate file on the backup server's own disk, so the backup never changes. Moving it to storage is an ordinary Storage vMotion. It can start by itself as soon as the VM runs, and until it has finished the VM needs this server. VMware reads the whole disk for this, empty parts included, so a 250 GB disk takes about 40 minutes over a 1 Gb network however little is on it. **Restore in place** and **Restore somewhere else** write only the parts that hold data, so choose one of those when the VM does not have to run at once.
