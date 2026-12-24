# Changes

The console shows the part for each new version before you install it. One line per change, for the person who runs the server.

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
