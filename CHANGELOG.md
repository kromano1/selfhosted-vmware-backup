# Changes

The console shows the part for each new version before you install it. One line per change, for the person who runs the server.

## 1.21.1

- "Invalid configuration for device '0'" now comes with the reason. vCenter sends one with it, but only the first line was shown.
- Before a backup, the server checks that its host can reach the datastore of the VM's disks. If not, it names the host, the datastore and where to move the backup server.
- If vCenter refuses to connect a disk, the server tries twice more. Right after a snapshot, a host sometimes does not know the files yet.
- A disk that an earlier backup left connected to the backup server is named, with what to do about it.
- Opening the files in a backup tries a second time by itself if the small machine that reads them does not start. If it still fails, the error says why.

## 1.21.0

- Emails about backups have a new look. The top says in one sentence how it went, on green, yellow or red, with the main numbers below it.
- What failed comes next, with the reason and the last good backup of each machine. Machines with the same problem are together.
- Every machine is listed with its result, type, sizes and time, failures first. The free space and the next run are at the end.
- The daily or weekly summary has the same look, with your repositories, offsite copies and the newest backup of each machine.
- Every other email has it too: guest agents, offsite copies, checks, clean-ups, machines without a recent backup, the internet line, the server's disk and memory, and the vCenter password. Where you can do something about it, the email says what.
- Email alerts that were set to plain text use the new look once you update. You can choose plain text again under Settings, Alerts.

## 1.20.1

- NAS shutdown, which keeps a NAS on while it is needed, has a tab of its own under Settings, and a button on the Repositories page. It was at the bottom of Alerts, where it was hard to find.
- Password managers such as iCloud Passwords recognize the sign-in page better: its fields have the usual names, and the box for the six-digit code is only there when it is needed.
- Windows that ask for your password again show whose password it is, so a password manager offers the right one.

## 1.20.0

- New page: Reports. Choose what to include and the period, and choose Generate report.
- A report can have an overview with the success rate, the state of every virtual machine, every backup, what went wrong and why, restores and checks, storage, and for administrators the audit log.
- Take it along: print it or save it as a PDF, or download it for Excel, as CSV or as a web page.
- A report can cover today, the last 7, 30 or 90 days, the month before this one or days of your choice, and only machines with a word in their name.

## 1.19.0

- Add vCenter can make the account for you: sign in as a vCenter administrator once, and the server makes the user, its role and its permissions, and connects. The administrator's password is not saved.
- The same from the command line on the server: `sudo vmbackup add-vcenter`.
- A connected vCenter has a new button, Set up the account. It completes missing permissions, and gives the account a new password when it is locked or expired.
- The server gives accounts that it made a new password before the old one expires, so backups no longer stop after 90 days. You get an alert if that fails.
- When vCenter rejects a sign-in, the console now says whether the password is wrong, expired or the account is locked, and that it is not about permissions.
- `sudo vmbackup` now runs the server's own commands, such as `sudo vmbackup admin reset-password --user NAME`.

## 1.18.0

- New tab Internet line under Settings: which line is in use, which one is the main line, and what every offsite copy does when your router fails over.
- More ways to recognize the main line, for an address that changes: its provider, its dynamic DNS name, or everything except your second line. A fixed address still works too.
- Choose how often this server looks, how long the main line has to be back before copies carry on, and what happens while it cannot tell which line is in use.
- Get an alert when the line changes and when the main one is back.
- If you have an ipinfo.io account you can enter its token. You do not need one.

## 1.17.0

- Email alerts can bring the details as a CSV file, with HTML or with plain text: a row for each VM with its result, reason, size and duration, or its newest backup in the summary.

## 1.16.0

- An offsite copy can stay off a second internet line. If your router fails over, the copy stops within about half a minute and carries on when the main line is back, or goes on slower. Choose it in the settings of the copy, under When.
- Your main line is recognized by its provider, or by its address if that is fixed. The provider comes from ipinfo.io, which is asked only when your address changes. Nothing is asked until you turn this on.
- Override the limit can let a copy use the second line all the same, for that copy or for some hours.
- The progress bars show how much is done and how much is still to go, in GB or TB.
- The Server page is now called Server resources.

## 1.15.1

- Override the limit is now always there for an offsite copy with a speed limit or hours, on the copy and in its progress window. Before, it was hidden while the limit did not hold the copy back.
- Choose the speed with a slider, from 10 Mbit/s to full speed.
- Override until this copy is finished: it now also holds if the copy stops for the night or the connection drops, and ends when the copy is complete.
- A copy that may run only between two times can go on outside them with the same button.

## 1.15.0

- New page Server: processor, memory, network and disks of the machine that runs your backups, live and over the last hour, day, week or month. The charts show when a backup or copy was running.
- The Server page says what would help, such as more vCPUs or memory, and when the server is large enough.
- You are warned if the server's own disk is nearly full or its memory is short, with the alerts you have set up, in the summary and through the uptime monitor.
- After an update the console shows once what changed. Settings, Updates, What changed has it for every version.
- The console is quick right after an update or restart. It reads your backups and signs in to vCenter before you open a page.
- The speed limit of an offsite copy now has the hours in which it holds, instead of the hours in which it does not. What you had set stays the same, only written the other way round.
- Email alerts: write your own subject, and choose between a formatted email, plain text and one short line.

## 1.14.0

- The speed limit of an offsite copy now always holds, also for a copy that you start with Copy now outside its hours. Changing the limit or the hours works at once, while a copy runs.
- New button Ignore the speed limit, on the copy and in its progress window: for this copy, for some hours, or until you turn the limit on again.
- A limited copy uses the whole limit. Before, it could stay far below it.
- Works together with a program that switches the NAS off at night, such as nas-power 1.11.0. Connect it under Settings, Alerts, NAS shutdown. It waits for backups and restores. A copy stops in time and carries on in the morning, and jobs that were due start when the NAS is back.
- Click beside a window to close it. A form in which you typed something stays open.

## 1.13.0

- Set the server time under Settings, General. Jobs, hours for copying, the daily clean-up and summaries all follow the time zone you choose there. Until you do, they follow the machine, which on Ubuntu is often UTC.
- If the server's time zone is not the one of your computer, the Jobs and Repositories pages say so, and every field for a time says what time it is on the server.
- Settings, General shows the server's clock, warns if it differs from your computer's, and can turn on the machine's automatic clock.

## 1.12.0

- Pause and Cancel are there for every kind of work, not only for backups: offsite copies, checks, clean-ups and restores. Moving a VM to storage and the speed test can be cancelled.
- The buttons are always in sight at the bottom of the progress window, and also beside everything that is running: on the Virtual machines, Jobs, Activity, Recovery and Repositories pages.
- A paused offsite copy sends nothing, and then goes on where it was. It continues by itself after 12 hours, a clean-up after 30 minutes because backups wait for it, and everything else after 4 hours.
- Cancelling an offsite copy, a comparison or a clean-up works within seconds, also in the middle of a large file.
- Before you cancel, the console says what becomes of the work.
- Compare both sides shows how far it is.
- Test the speed says whether the line or the other NAS is the slow part. It also tries eight files at a time, and copies use that from then on if it is faster.

## 1.11.0

- Add repository offers every way to reach a NAS: straight over NFS or SMB, or as a copy at another place through an open port, Tailscale, SSH or a share.
- A repository can have several copies, each on another NAS and with its own VMs, hours and number of days.
- Copies to an NFS share are much faster over a VPN or the internet when the line loses a packet now and then: 99 instead of 21 MB per second in a test at 1 Gbit/s.
- Test the speed, on the card of a copy, says how fast it can go and which part is the slow one.
- Hours for copying are easier to find. Copy only between two times, or at full speed between them and slower for the rest of the day.
- A copy now stops within seconds when its hours end, so set the end a few minutes before a NAS switches off. If something did not make it, the card says how much.
- Each copy says whether it is encrypted on the way.
- Comparing both sides no longer reports backups as missing that were made since the last copy.
- If a NAS is not on yet when a copy is due, the copy tries again every five minutes.

## 1.10.0

- Click anything for its details: the boxes at the top of a page, a VM's status, a job's name, a result, or a day in the 30-day view.
- A run that failed or finished with warnings says first what to look at, with the VMs it concerns and what helps. Click a VM there to see only its lines in the log.
- A job's name opens what it does, which VMs it leaves out, and its last runs. A VM's status opens why it is so, and how its last backups went.
- Each repository has Browse backups: open a VM, then one of its backups, then the files inside. It shows the offsite copy too, and what is only there.
- An offsite copy has a card of its own under Repositories. It says from where to where it copies, what, when, how much room there is, and what is there now. While a copy runs, it names the backups on their way.
- An offsite copy can take only the VMs you choose, or all but those. It can take every backup, or the first of each day, week or month.
- An offsite copy can run on certain days only, or only when you start it.
- New backup folders get the name of this site, so that several sites can share one NAS. Change it in the form, or under Settings, General. Folders that exist keep their names.

## 1.9.0

- VMs that are no longer in vCenter have buttons on the Virtual machines page: Restore, Files, Choose a date and Delete backups.
- Delete backups removes every restore point of such a VM. Those that are locked go by themselves on the day their lock ends, and until then you can change your mind. Restore points that you marked to be kept stay.
- The Virtual machines page says how many VMs have a backup, and then how many are out of date. It no longer says that 0 are protected because the last job failed.
- While a NAS is off, the pages go by what was there when it was last seen, instead of showing no backups.
- If you tick every VM in a job, new VMs in vCenter are added to it by themselves. The log names the VMs that are new since the last run, and those that are gone.
- A job whose NAS is still switched off or starting now waits for it, up to 2 hours, instead of failing at once. Change the time under Settings, General.
- A share that leads nowhere after the NAS restarted (stale file handle), or to an empty folder because its pool came later, is now connected afresh by itself.
- The console no longer stands still while a NAS is off.
- Jobs can leave out VMs by words in their name, such as test or template-*. New VMs with such a name are left out too.
- The log of a job is much more detailed: every step for each VM, with times, amounts, speeds and reasons. Search it, show only main steps or problems, or download it.

## 1.8.0

- The console is now on the usual port, 443, so its address needs no port: https://your-server
- Plain http:// is sent on to https://.
- Port 8443 goes on working on servers that are updated, so guest agents, Windows apps, uptime monitors and bookmarks need no change. You can turn it off under Settings, General. New servers do not open it.
- If a firewall stands before the server, allow ports 443 and 80.

## 1.7.0

- Each repository can now let the NAS deduplicate and compress, such as TrueNAS with ZFS. It is off to begin with, and this server goes on deduplicating, compressing and encrypting by itself. Find it under Repositories, Compression, or when you add a repository.
- With it on, new backups are stored unencrypted, because a NAS cannot make encrypted data smaller. The console says so before you confirm with your password. Use an encrypted dataset.

## 1.6.0

- Pause, resume and cancel a running job, right on the Jobs page, in the window about the run and in the Windows app. A paused job goes on where it was, and does so by itself after 4 hours, because the snapshot of the VM grows while it waits.
- Progress of a job counts all its VMs. It no longer shows 100% while VMs are still to come, and says which one it is at, such as VM 3 of 12.
- Cancel also works for a guest agent backup.
- The job form is easier to read. How long backups are kept is now one number of days, and older ones to go back further are optional. A summary below it says in plain words what you can go back to, changes while you type, and points out a number that adds nothing. Settings that rarely need a change are folded away.
- Jobs that counted backups instead of days show the days that come to the same. Nothing changes until you save the job, and the days are never fewer than what it keeps now.
- Excluded VMs are named, with the reason, wherever it matters: in their own list on the Virtual machines page, next to each job, in the job form while you choose, in the general settings, and in the log of each run.
- A VM that you leave out of an "every VM" job, and that no other job backs up, now counts as excluded on purpose. It no longer shows as a problem.

## 1.5.1

- Fixed: on Ubuntu 26.04 an offsite copy showed no progress and said that 0 MB was sent, although everything was copied.

## 1.5.0

- Copy your backups to another NAS over the internet without a VPN of your own. Open one port on either router, or none with a free Tailscale account, and paste one text into the other NAS. The console makes the keys, shows when the other NAS makes contact, and starts the first copy.
- Set up offsite copy now starts with a choice of six ways to reach the other NAS. A new one is an NFS or SMB share that this server connects for you.
- Copies are much faster over long lines: several files go at once, and a lost packet no longer slows everything down. On a simulated line with some loss, the speed went from 2 to 21 MB per second.
- Bring backups back: fetches backups that were deleted or expired here and are still on the other NAS.
- Copy only between certain hours, and go on the next night.
- The whole copy is compared with the original every 30 days, or as often as you choose, and damaged files are replaced.
- The free space on the other NAS and the age of the copy are shown, are in the daily summary, and are a problem when they need attention.
- Fixed: a backup that finished while an offsite copy was running could be listed on the other NAS before its data was there. The next copy completed it.

## 1.4.0

- Set in one place how many days backups are kept, here and on the remote copy. It is on the RPO and RTO page, and every job and copy that follows it changes along. Your existing jobs keep their own numbers until you let them follow.
- The remote copy can now hold more history than this server. What expires here stays there, ready to restore, until its own number of days has passed.
- Every way of restoring a VM can leave its network card disconnected: in place, somewhere else, started from the backup, and replicas. It is ticked for you while the original VM still exists, except for a restore in place and a replica.
- Sign in with Active Directory, Samba, OpenLDAP or FreeIPA. Groups decide the role, connections are always encrypted, and your local administrator keeps working. See Settings, Users.
- The offsite copy tries again by itself when the connection drops, for example over the internet, and no longer holds up other work meanwhile.
- Tables fit better on a phone.

## 1.3.0

- RPO and RTO have their own page in the menu. Choose how much work may be lost and how soon a VM must be back, and new jobs start with a schedule, retention and protection to match.
- The page shows for every VM whether it is within both goals, how it would come back quickest, and about how long that takes here.
- Jobs that run too rarely for the RPO are pointed out, and can be changed together. Your existing jobs stay as they are until you do that.
- A job can have goals of its own, for example for a database that needs a backup every hour.
- Once you have chosen your goals, a VM counts as overdue by its RPO instead of after two days, and you get an alert when one falls behind and when all have caught up.
- The job form explains what application-aware processing does.

## 1.2.0

- Restore in place: puts a VM back and keeps its name, host, storage, network and identity. You see these before you confirm.
- Restore in place also works for a deleted VM. It is made again where it was, with the same MAC addresses. Backups made from this version on remember the place; for older ones you choose a host and datastore.
- Restore somewhere else: starts from the original's settings, and you change the name, host, datastore, folder, each network, CPUs or memory.
- A VM started from a backup can move itself to storage in the background, as an option when you start it. It keeps running meanwhile, and a restart of this server does not stop the move.
- VMs that run from a backup read their data more than twice as fast, and so does moving them to storage. The server reads ahead and no longer fetches the same block several times.
- Every progress bar now shows how much is done, the speed, the time left and when it will be ready, how long it has run and what it is doing. A backup of several VMs shows each one, and lists show a small bar too.
- Checks, clean-ups, offsite copies and moves to storage have a real progress bar. An offsite copy counts only what is new.
- Cancel now also stops a move to storage. The VM goes on running from the backup.
- Alerts can go to Discord, Slack, Microsoft Teams, Google Chat, Mattermost, Matrix, Telegram, ntfy, Pushover, Gotify, PagerDuty, email or any webhook, and to several at once. Each has setup steps and a test button.
- Choose for each alert what it tells you: only failures, warnings too, or everything. You also hear when something works again.
- Alerts say which machines had a problem and why. They can also leave out all names and details, for a service that should not know them.
- An alert that cannot be delivered is tried again, and Settings, Alerts shows when each one last worked. The security check warns when one fails.
- Webhook addresses and tokens are now stored encrypted and never shown again. The webhook and email you already had move over by themselves.
- Fixed: a VM on a distributed switch can now be restored with its network.

## 1.1.0

- Every page refreshes by itself, without losing your place or what you typed.
- After 30 minutes without activity you are signed out, and the sign-in screen appears by itself. A window left open no longer keeps you signed in.
- Alerts have their own tab under Settings: Discord, Slack, Teams or another webhook, email, summaries, a test button and the uptime monitor.
- Activity shows what each run did in detail, and can be filtered by text, kind, result, period and who started it.
- The security check has a button that opens the right page for each thing to improve, and also looks at this server's CPUs, memory and hardware virtualization.
- Backups open faster on servers without hardware virtualization, the window shows progress and explains the wait, and a backup you just closed opens again at once.
- The system disk comes first when you look at files, instead of the boot partition.
- The installation guide says how much CPU, memory and disk this server needs, and why.

## 1.0.0

- Back up one VM at any time: open it and choose Back up now.
- Keep a restore point for as long as you like, with a note, for example before an upgrade. Choose More next to it.
- A VM that fails is tried again by itself. New jobs do this twice; set it in each job.
- A speed limit for backups, all day or between the hours you choose, under Settings, General.
- A daily or weekly summary by email or webhook, and a button to send a test message.
- Repositories say when they will be full at the present pace, and the summary warns a month ahead.
- An address for Uptime Kuma or another monitor, which tells you when backups need attention or the server is down.
- Recovery lists every VM that has a backup, each with a Restore button. It also works while vCenter is away, and says so when a repository cannot be reached.
- Look inside a backup and view its files without downloading them: text, logs, configuration files and pictures. Choose Files next to a VM in Recovery.
- Fixed: General settings could not be saved on a new server without filling in a mail port.
- Search everything from any page: VMs, restores, jobs, repositories, settings, users and past runs. Press Ctrl+K or /, or choose Search in the menu.
- New versions are published by themselves once every check on GitHub has passed. You no longer need a signing key, though you can still use one.
- The Windows app updates itself from this server, also when the GitHub repository is private.

## 0.3.0

- Add a repository on a NAS entirely from the console, over NFS or SMB. It finds the shares, tries them out, and reconnects by itself.
- Running backups and restores show their speed and the time left, in the console and in the Windows app.
- The passphrase of a repository is optional. Without one, anyone who can read the share can read the backups, and the settings are not copied there.
- The installer turns on `disk.EnableUUID` in vCenter for you, if it is missing. A wrong address or password can be corrected on the spot.
- The setup page and the installer say where to find the setup code.
- Two-factor sign-in is optional. Each person can turn it on or off under Account, and an administrator can require it for everyone under Settings, General.
- Settings, vCenter has a Test button. It checks the password, every permission the account needs, and that vCenter can see the backup server.
- Settings, vCenter explains how to make the limited vCenter account, with the script to download. The script now installs PowerCLI and connects by itself.
- The steps to the first backup stay visible until they are done, and messages name exactly what is missing.
- Repositories: warns when a folder is on the server's own system disk, and says how to fix a folder it may not write to.
- Passwords for the console need at least 10 characters. The passphrase that protects backups still needs 14.

## 0.2.0

- Update the server from the web console, under Settings, Updates. It asks for your password again, saves your settings first, and puts the old version back if the new one does not start.
- The Windows app updates itself from your server, and tells administrators when the server has an update waiting.
- Only releases signed with a key you trust are installed.
- Ubuntu 26.04 is supported as well as 24.04.
- Upgrading no longer stops the console while packages are installed, only for the final switch.

## 0.1.0

- First version.
