# RPO and RTO

Two questions decide what a good backup plan is:

- **RPO, the recovery point objective: how much work may be lost?** After a failure you go back to the newest backup, so the RPO is how old that backup may be.
- **RTO, the recovery time objective: how soon must a VM be back?**

Choose both on the **RPO and RTO** page. Until you do, the defaults are a backup every night, and a VM counts as overdue after two days.

## What they change

| Goal | Sets for new jobs |
|---|---|
| RPO under a day | A run every that many hours |
| RPO of a day or a week | One run at the start time you choose |
| RTO of an hour or less | Boot tests, because you then count on starting VMs from their backups |
| RTO of 5 minutes | A powered-off replica as well |

You can adjust everything before you save. Jobs that already exist stay as they are. **Change these jobs** brings the ones that run too rarely in line, and never makes a job run less often.

A job can have its own RPO and RTO. If a VM is in several jobs, the strictest goal counts, and the job that runs most often has to reach it.

## How long backups are kept

The same page holds two general numbers:

- **Here, keep every backup for … days** (14 to begin with). Tick **Also keep a few older ones** to let one a day, a week, a month or a year stay for longer. The form then says how many backups of each VM that makes and how far back you can go. The newest few always stay, however old they are, so a job that has stopped running never loses its last backups.
- **On the remote copy, keep backups for … days** (30 to begin with). See [the offsite copy](offsite.md#how-long-backups-are-kept-there).

New jobs, guest agents and remote copies follow these numbers. When you change them, everything that follows them changes too, and older backups go after the next run. A job, an agent or a remote copy can have its own numbers instead.

Jobs from before version 1.4 keep the numbers they have. Choose **Give existing jobs these defaults** and tick **How long backups are kept and locked** to let them follow. Locked backups and the ones you chose to keep are never removed.

### Backups of a VM that is gone

When a VM is deleted from vCenter, its backups stay, because nothing new is made that would push them out. The **Virtual machines** page lists such VMs at the bottom. **Delete backups** removes all restore points of one. Locked ones go by themselves on the day their lock ends, and **Keep them** stops that. Restore points that you marked to be kept stay. The space is free after the next daily clean-up.

## How it is measured

- **RPO:** the age of the newest backup. The next backup gets the time that the last one took, plus half an hour, before the VM counts as behind.
- **RTO:** an estimate of the quickest way back, which is starting the replica or starting the VM from its backup. It uses the times and speeds measured on your own server where there are any, and adds two minutes for the operating system. Only a test shows the real time.

You get an alert when a VM falls behind its RPO, and one when all have caught up. A VM that is new to a job first gets the time of one RPO for its first backup.

A backup every hour reads only what changed, but each one makes a snapshot. Watch how long the runs take before you choose an hour for many busy VMs.

## Excluded VMs

The Virtual machines page lists every VM that is not backed up on purpose, with the reason:

| Reason | Where to change it |
| --- | --- |
| Left out in a job that backs up every VM | Edit the job, **Leave these out** |
| Left out by a word in its name | Edit the job, **Leave out VMs with these words in their name** |
| Never backed up, whatever the jobs say | Settings, General, **Never back up these VMs** |
| This backup server | It cannot back itself up. See [disaster recovery](disaster-recovery.md) |
| A replica, or a VM that runs from a backup | Nothing to change. The original VM is what counts |

These do not count as unprotected and cause no warnings. A VM that is in no job at all, and that nobody left out, shows as **No job**. The Jobs page and the job form name what each job does not back up, and each run writes it in its log.

### Leaving out VMs by name

A job for every VM, or for a tag, can leave out VMs by words in their name, such as `test, old, template-*`. Separate the words with commas. Capitals do not matter. A plain word can be anywhere in the name. With `*` for anything or `?` for one character, the word has to fit the whole name: `web-*` is every name that starts with `web-`. New VMs with such a name are left out as well. The form shows which VMs that makes while you type.
