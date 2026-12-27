# How it works

## A backup

1. Leftovers from any interrupted run are cleaned up first: attached disks, then snapshots.
2. Changed block tracking is turned on if it was off.
3. Your *before* script runs in the guest, then VMware Tools quiesces it and vCenter takes a snapshot. Your *after* script runs straight away, so the application is held only for seconds.
4. vCenter says which areas changed since the last backup.
5. The snapshot's disks are hot-added to the backup server, read-only in effect, and the changed 1 MB blocks are read.
6. Each block is hashed. New ones are compressed, encrypted and stored, unless you [leave that to the NAS](#compression-deduplication-and-encryption). All-zero blocks take no space.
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

### When the NAS is off

If the storage is not there when a job starts, the job waits for it, looks every 15 seconds, and starts by itself. It has made no snapshot yet, so nothing grows meanwhile. After 2 hours it gives up and tells you. Change that time under **Settings > General**. This suits a NAS that is switched off at night, but schedule the job so that it is finished before the NAS goes off again: a NAS that disappears during a backup holds the job, and the snapshot of the VM, until it is back.

A NAS can answer before its pool is imported. The share then opens, but leads to an empty folder. This server notices that the repository is missing and connects the share afresh, once a minute, until it is there.

### The log of a job

Choose a run under **Activity**, or its result on the **Jobs** page. The log has every step for each VM with its time: why a disk is read completely or only its changes, how much and how fast, how long the snapshot took, what was new, and which restore points expired. Show only the main steps or the problems, find a VM by its name, or download the whole log as a text file. Logs are kept for 180 days, and their finest details for 60.

## Compression, deduplication and encryption

This server does all three by itself, for every backup. A block that is already in the repository, from any VM, job or date, is not stored again. New blocks are compressed with zstd and then encrypted. That is the right choice for nearly every NAS, and other backup products start the same way.

### Letting the NAS do it

Some prefer to leave this to the storage, such as ZFS on TrueNAS. Encrypted data can be neither compressed nor deduplicated, so the NAS has to get the blocks unencrypted. Under **Repositories**, choose **Compression** and tick **Let the NAS deduplicate and compress**. You can also tick it when you add a repository.

- New blocks are then stored as they are, each at a whole multiple of 1 MB in its file, so that the filesystem can line them up.
- **Whoever can read the share, its snapshots or the offsite copy can read your VMs.** Use an encrypted dataset, here and on the other NAS. The lists of restore points stay encrypted, and changed data is still noticed.
- A block that is already in the repository is still not sent again, because incremental backups are built on that. So deduplication on the NAS finds only what several repositories, or other data, have in common. Most of the gain is from its compression.
- The amounts in this console are from before the NAS compresses. It shows its own.
- More data goes over your network. An offsite copy over a link or SSH is compressed on the way.
- You can switch at any time. It counts for data stored from then on, and clean-up converts older data when it rewrites it.

On TrueNAS, set the dataset's **Compression level** to LZ4 or ZSTD and its **Record size** to 1M. **ZFS deduplication** is optional. Its table needs roughly 3 GB of memory for every 10 TB at that record size, and about eight times as much at the usual 128K. Turning it off later does not undo it for data that is already there.

## Starting a VM from a backup

The server publishes the restore point as an NFS datastore, and vCenter creates a VM on it. Reads come from the repository. Writes go to a separate file on the backup server's own disk, so the backup never changes. Moving it to storage is an ordinary Storage vMotion. It can start by itself as soon as the VM runs, and until it has finished the VM needs this server. VMware reads the whole disk for this, empty parts included, so a 250 GB disk takes about 40 minutes over a 1 Gb network however little is on it. **Restore in place** and **Restore somewhere else** write only the parts that hold data, so choose one of those when the VM does not have to run at once.
