# Automatic copy to an offsite NAS

Each repository can keep an up-to-date copy on a second NAS. It starts by itself, either as soon as each backup job finishes or at a time you choose.

![Setting up the offsite copy](images/offsite.png)

## What it does

- Sends only new files. The first copy is the big one; if you can, make it on the local network, then move the NAS.
- Tries again by itself after a dropped connection, for up to an hour without any progress, and carries on where it stopped.
- Copies data first and restore points last, so the offsite side is usable at every moment.
- Keeps each backup there for 30 days, or as long as you choose. What is deleted here stays there until then, and can be restored from there.
- Refuses to run if the offsite share is not mounted, instead of filling this server's disk.
- Needs no passphrase on the far side. Everything is already encrypted, if the repository has a passphrase.

## Set it up over SSH

SSH suits a VPN or a slow link best, because a dropout cannot hang this server.

1. **On the offsite NAS**, create a user such as `backup-store` and a folder it owns, such as `/mnt/tank/backup-store-offsite`. Turn on SSH. rsync must be installed; TrueNAS has it.
2. **In the console**, open **Repositories > Set up offsite copy**. Copy the public key shown there into that user's authorised keys. On TrueNAS: **Credentials > Users > Edit > Authorized Keys**.
3. Enter the address, user and folder, then choose **Read the NAS's SSH key**. Compare the fingerprint with the NAS itself:
   ```bash
   ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
   ```
4. Choose when to copy, set a speed limit if the link is shared, and save. The connection is tested before anything is stored.

Allow TCP port 22 from the backup server to the offsite NAS, and nothing else.

### Limit what the key can do

To stop the key from doing anything except rsync into one folder, put this in front of it in `authorized_keys`, all on one line:

```
command="rrsync /mnt/tank/backup-store-offsite",restrict ssh-ed25519 AAAA...
```

With `rrsync`, enter the folder in the console relative to that root, starting with `/`: for example `/mnt/repo` for `/mnt/tank/backup-store-offsite/mnt/repo`.

### Over the internet

The copy is made for a slow link: only new data goes over it, already compressed and encrypted.

- **Use a VPN between the sites** and enter the NAS's address inside it. Do not open SSH to the whole internet. If you have no VPN, forward a port on the far router that accepts only your own address, enter that port in the form, and turn off password sign-in for SSH on the NAS.
- **Set a speed limit** a little under your upload speed, so that other traffic keeps working. 1 TB takes about a day at 100 Mbit/s, and about nine days at 10 Mbit/s.
- **Make the first copy at home** if you can. Put the other NAS on the local network, let it finish, then move the NAS and change only its address in the form.
- Compare the size of a normal night under **Activity** with what your link can carry in a day.

## Or use a mounted share

Mount the share on the backup server under `/mnt`, choose **A share already mounted on this server**, and enter where it is mounted.

This suits a NAS on the same network. Over the internet use SSH, because a mounted share can hang when the link drops.

## How long backups are kept there

The general default is on the **RPO and RTO** page, and a repository can have its own number of days.

- The days count from the day of the backup. With 14 days here and 90 there, the other NAS holds about three months of history.
- Whatever is still kept here stays there too, however old it is.
- What disappears here stays there for at least a week, even if it was old enough to go. That is your time to notice when someone deletes the backups here.
- If this repository is suddenly empty, nothing is removed there.
- A longer time needs more space there. How much depends on how much your VMs change.

An offsite copy that was set up before version 1.4 keeps its old number of days for deleted files until you save its settings again.

## Protect the offsite side from this server

The backup server can write to the offsite NAS, so an attacker who takes over the backup server could damage both. Close that gap with **periodic ZFS snapshots on the offsite NAS**, which the `backup-store` user cannot delete. A daily snapshot kept for 30 days is enough for most people.

## Check it

- **Check offsite copy** reads every file on both sides and compares them. Anything damaged is replaced by the next copy. Run it once a quarter.
- A failed copy sends the same notice as a failed backup.

## Use it

The copy is an ordinary repository, in a folder named after the repository's ID. Mount or copy it anywhere, then either add it under **Repositories** as an existing one, or read it with no server at all:

```bash
vmbackup recover /mnt/offsite/0123456789abcdef
```

Versions before 1.4 moved deleted files into a `.deleted` folder instead. To bring something back from `.deleted/2027-01-15`, copy the `packs` and `points` folders inside it back over the ones beside `.deleted`.
