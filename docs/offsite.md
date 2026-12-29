# Copy your backups to another NAS

Each repository can keep an up-to-date copy on a second NAS. It starts by itself, either as soon as each backup job finishes or at a time you choose. Set it up under **Repositories > Set up offsite copy**.

![Choosing how to reach the other NAS](images/offsite.png)

## Which way to choose

| Over the internet | When | What you do |
|---|---|---|
| **Open a port on the router here** | You control this router | Open one UDP port here, and paste a text into the other NAS |
| **Open a port on the router there** | You control the other router | Open one UDP port there, and paste a text into the other NAS |
| **No open port, with Tailscale** | Neither router can open one: Starlink, 5G, a shared address | Paste a key from a free Tailscale account here, and a text into the other NAS |

| On your network, or through a VPN you have | When | What you do |
|---|---|---|
| **SSH** | The NAS has SSH and rsync | Make a user there and give it this server's key |
| **An NFS or SMB share** | Any NAS | Enter the NAS and the share. This server connects it |
| **A folder already on this server** | You mounted it yourself | Enter the folder |

You can change to another way later. If you give the same folder on the other NAS, the copy that is there goes on being used.

## Over the internet

You need no VPN of your own, no user on the other NAS, and no keys to copy by hand.

1. Choose one of the three ways. Enter the folder on the other NAS and, for an open port, the address of the place where it is. **Find my address** fills in this place's. If an address changes now and then, use a dynamic DNS name.
2. **Open the port** that the console shows. It is UDP 51820 unless you change it. Forward it to this server, or to the other NAS.
3. **On the other NAS**, paste the text that the console made:
   - **TrueNAS:** make a dataset for the copy. Open **Apps > Discover Apps**, choose **Install via YAML** in the menu beside **Custom App**, name it `offsite-backup`, paste and save.
   - **Anything else with Docker:** save it as `compose.yaml` in a folder of its own and run `docker compose up -d`. Synology, Unraid and Portainer have a page to paste it into.
4. The console says **Connected** as soon as the other NAS makes contact, and the first copy starts by itself. If nothing happens within a minute or two, it says what to check.

### What the link is

A WireGuard tunnel between this server and one small container on the other NAS. Inside it, the container offers one folder and nothing else.

- **The open port answers nobody** who does not have the right key, so a scan does not find it.
- **The other NAS cannot open anything here.** This server drops everything that comes through the link and is not an answer.
- **The text holds keys.** Whoever has it can read and change that copy, so send it the way you would send a password. **Make new keys** locks the old text out.
- The keys of this server's side are in `/etc/vmbackup/links`, which only root can read.
- With an open port, no other company is involved.

### With Tailscale

Tailscale finds a way between two places that cannot open a port. The WireGuard link above runs inside it, so Tailscale never sees your files.

1. Make an account at tailscale.com, open **Settings > Keys** and choose **Generate auth key**. Turn on **Reusable**, because two machines use it.
2. Paste it in the form. The first time, this server installs Tailscale from Tailscale's own package source.
3. **Turn off key expiry** for both machines on Tailscale's **Machines** page. Otherwise it signs them out after about half a year. The console warns you 60 days ahead.

No other machine in your Tailscale network can connect to this server. If the server was in one already, its settings are left as they are.

If you run your own Headscale, put its address, such as `https://headscale.example.net`, in `/etc/vmbackup/tailscale-server` first. Keep Tailscale at the same version on both machines then: versions before and after 1.106 did not connect through Headscale 0.29 in our tests.

## Over SSH

1. **On the other NAS**, create a user such as `backup-store` and a folder it owns, such as `/mnt/tank/backup-store-offsite`. Turn on SSH. rsync must be installed; TrueNAS has it.
2. **In the console**, copy the key shown in the form into that user's authorised keys. On TrueNAS: **Credentials > Users > Edit > Authorized Keys**.
3. Enter the address, user and folder, then choose **Read the NAS's SSH key**. Compare the fingerprint with the NAS itself:
   ```bash
   ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
   ```

To stop the key from doing anything except rsync into one folder, put this in front of it in `authorized_keys`, all on one line:

```
command="rrsync /mnt/tank/backup-store-offsite",restrict ssh-ed25519 AAAA...
```

With `rrsync`, enter the folder in the console relative to that root, starting with `/`: for example `/mnt/repo` for `/mnt/tank/backup-store-offsite/mnt/repo`.

Do not open SSH to the internet for this. The links above are safer and need less work.

## See what is where

Each copy has a card of its own under **Repositories**. A repository can have several: choose **Add repository**, then **Keep a copy on it**. It says from where to where it copies, what, when, how much room there is, and what is there now. While it runs, **Show progress** names the backups on their way. **Pause** and **Cancel** are beside it: what was sent stays there, and the copy goes on from there. **Browse the copy** lists every VM and backup on the other NAS, and whether it is here as well.

## On a share

Choose the NAS and the share, and this server connects it, the same way as for a repository. The folder's name gets the name of this site, such as `vmbackup-offsite-Main-office`, so that several sites can copy to one NAS. Use a share only on your own network or a good VPN: when a line drops, a share can hang, and the other ways do not.

## What it does

- Sends only new files, already compressed and encrypted. If you let the NAS compress a repository, its files are neither. They are then compressed for the way over a link or SSH, but lie unencrypted on the other NAS.
- Sends four files at once, because one connection alone cannot fill a long line.
- Tries again by itself after a dropped connection, for up to an hour without any progress, and carries on where it stopped.
- Copies data first and restore points last, so the other side never lists a backup it cannot restore.
- Refuses to run if a share is not connected, instead of filling this server's disk.
- Needs no passphrase on the far side. Everything is already encrypted, if the repository has a passphrase and does not leave compression to the NAS.

### Is it private on the way?

| Way | On the way |
|---|---|
| Private link, with an open port or Tailscale | Encrypted by WireGuard |
| SSH | Encrypted by SSH |
| NFS or SMB share | The connection is not encrypted, but the files are, before they leave this server |

Two settings take that last protection away. **Without a passphrase**, the key goes along with the files. **If the NAS compresses**, the data is sent as it is. Use a VPN, a private link or SSH then.

### How fast it is

**Test the speed** on the card of a copy reads and sends about a gigabyte for a trial. It says how fast this server reads the backups, and how fast it sends them one, four and eight files at a time. If eight are faster, copies use that from then on. On a share, it also reads the files back while the other NAS still has them in memory, which shows what the line can do without that NAS's disks.

- **Reading here is slow:** look at this server's connection to its own NAS, and at that NAS's disks.
- **The other NAS is slow:** it confirms each file only when that is safe on its disks. A fast SSD as a log device (SLOG) for the pool helps on TrueNAS.
- **The line is slow:** measure it without this server, with `iperf3` between the two places. If that is slow too, look at the processors of both firewalls. AES-GCM with AES-NI turned on is the fastest on most of them. With IPsec on pfSense, also turn on **MSS clamping on VPN traffic** under **System > Advanced > Firewall & NAT** at both places, with 1360 or a little less.

A share over NFS uses four connections. At 1 Gbit/s, with a round trip of 20 milliseconds and 2 in 10,000 packets lost, that is 99 MB per second. With one connection it was 21.


Measured on a simulated line of 200 Mbit/s with a round trip of 80 milliseconds, where 1 in 5000 packets got lost: 21 MB per second, which is nearly all of the line. A plain rsync over one connection managed 2 MB per second there. On a clean line with the same delay, SSH went from 23 to 72 MB per second.

The first copy is the big one. 1 TB takes about a day at 100 Mbit/s, and about nine days at 10 Mbit/s. If you can, make it on your own network first: choose **SSH** or a share, let it finish, move the NAS, then choose **Reach the other NAS another way**.

## Settings

**What to copy:**

- **Virtual machines:** every VM, only the ones you choose, or every one except those you choose. With the first and the last, new VMs are copied by themselves.
- **Backups of each VM:** every one, or the first of each day, week or month.

Every backup that is copied is complete on the other side and can be restored by itself. Backups of different VMs share data files, so half the VMs can need more than half the space. If you choose fewer later, what is there already stays until it expires.

**When:** as soon as each backup job finishes, at a set time on the days you choose, or only when you start it. With the last, nothing warns you that the copy is old.

**Hours:**

- **Copy only between two times**, for when the internet is used the least. If a NAS switches off at night, let the hours end a few minutes before that. The copy then stops within seconds, keeps what it has sent, and goes on the next time. The card says how much did not make it.
- **Limit the speed between two times**, for when others need the line. The copy goes on all day, at most this fast between the two times and at full speed for the rest of the day.

A copy that you start yourself runs at once, whatever the hours are. The speed limit counts for it too, and changing the limit counts for a copy that is running. **Override the limit** is on the copy and in its progress window. Choose a speed with the slider, or full speed, and how long it holds: until this copy is finished, for some hours, or until you turn the limit on again. You can set it before the limit begins. For one copy it holds until that copy is complete, also if it stops for the night or the connection drops.

**If the internet fails over to a second line**, for a router that switches to mobile internet or another slow or expensive line:

- **Stop, and carry on when the main line is back.** The copy stops within about half a minute, keeps what it has sent, and goes on once the main line has been back for two minutes. A copy that you start yourself waits too.
- **Go on, but slower**, with a speed of its own for the second line.

The line in use when you turn this on is taken as your main line. **Settings > Internet line** shows which line is in use, and has everything about it in one place:

| Recognize the main line by | When |
|---|---|
| Its provider | The usual choice. Your address may change. Both lines need different providers |
| Its dynamic DNS name | Your address may change, and both lines may have the same provider. The name must follow the main line only: in pfSense, choose the interface of the main line under Dynamic DNS, not a gateway group |
| Everything except my second line | You have several main lines, or change their provider. Enter the AS number of the second line's provider, or any public address it had |
| Its public address | Only if that never changes |

There you also choose what each copy does, how often this server looks, how long the main line has to be back, what happens while it cannot tell, and whether you get an alert when the line changes. Unless you choose otherwise, not knowing counts as the second line, so a copy never uses that by mistake. **Override the limit** can allow it for one copy or some hours.

To notice a change, this server asks Cloudflare (1.1.1.1, or api.ipify.org) for its public address every minute, every 20 seconds while a copy runs, and ipinfo.io for the provider of a new address. That needs no account. If you have one, you can enter its token. It asks nobody until you choose one of these two. It sees only the line at its own site. If the site of the other NAS fails over, it does not notice. With a VPN between two routers, the VPN has to use the same line as the internet, which is what happens when both follow the router's default gateway.

Tick **Change the speed limit, or how long backups are kept there** for these:

- **Speed limit.** A little under your upload speed keeps other traffic going.
- **Compare the whole copy** every 30 days. This reads every file on both sides, sends only checksums over the line, and replaces what is damaged.
- **How long backups are kept there.** The general default is on the **RPO and RTO** page.

### How long backups are kept there

- The days count from the day of the backup. With 14 days here and 90 there, the other NAS holds about three months of history.
- Whatever is still kept here stays there too, however old it is.
- What disappears here stays there for at least a week, even if it was old enough to go. That is your time to notice when someone deletes the backups here.
- If this repository is suddenly empty, nothing is removed there.
- A longer time needs more space there. How much depends on how much your VMs change.

An offsite copy that was set up before version 1.4 keeps its old number of days for deleted files until you save its settings again.

## Get backups back

- **A backup that expired or was deleted here:** choose **Bring backups back** on the repository, or find it with **Browse the copy**. It lists what is only on the other NAS any more, and fetches only the data that is missing here. The backup then stays until you let it expire.
- **This NAS is gone:** the copy is an ordinary repository, in a folder named after the repository's ID. Connect the other NAS and add it under **Repositories** as an existing one, or read it with no server at all:
  ```bash
  vmbackup recover /mnt/offsite/0123456789abcdef
  ```
- **This server is gone:** see [disaster recovery](disaster-recovery.md). Links to other NASes have to be set up again, because their keys were only on the old server.

Versions before 1.4 moved deleted files into a `.deleted` folder. To bring something back from `.deleted/2027-01-15`, copy the `packs` and `points` folders inside it back over the ones beside `.deleted`.

## Protect the other side from this server

This server can write to the other NAS, so an attacker who takes over this server could damage both copies. Close that gap with **periodic ZFS snapshots on the other NAS**, which this server cannot delete. A daily snapshot kept for 30 days is enough for most people.

## How you notice a problem

- A copy that fails, or a check that finds damage, sends the same alert as a failed backup.
- The daily or weekly summary shows how old each copy is and how much room there is on the other NAS. A copy that is three days behind or an almost full NAS is listed as a problem.
