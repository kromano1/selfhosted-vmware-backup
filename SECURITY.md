# Security

Report a vulnerability privately through **Security > Report a vulnerability** on GitHub. Please do not open a public issue.

## What is protected, and how

| Risk | Control |
|---|---|
| Someone copies the repository | Every chunk, block map and manifest is AES-256-GCM encrypted. The key is wrapped with Argon2id over your passphrase. Only file sizes and dates are visible. **This needs a passphrase, which is optional.** Without one the key lies beside the backups, and whoever can read the folder can read them. The same goes for a repository that you set to [let the NAS compress](docs/how-it-works.md#compression-deduplication-and-encryption), whose blocks are stored without encryption. It is off unless an administrator confirms it with their password. |
| Someone alters the repository | Each piece is authenticated and bound to its identity, so changed, swapped or truncated data fails to restore instead of restoring wrongly. |
| Stolen console password | Two-factor sign-in is available to every user, and an administrator can require it for everyone. It is off by default. Codes work once. Repeated failures are slowed per account and per address. |
| A stolen session | Destructive actions ask for the password and a code again. Sessions end after 30 minutes idle or 12 hours. Cookies are `HttpOnly`, `Secure` and `SameSite=Strict`. |
| A rogue or tricked administrator | Optional second-person approval for deletions, and for turning that rule off. Immutable restore points. What is deleted here stays on the offsite NAS for at least a week, normally longer. |
| A stolen or taken-over directory | [Directory sign-in](docs/directory.md) is optional and only over TLS with a checked certificate. Accounts of this server win over directory ones, and a local administrator always remains. Two-factor sign-in stays on this server. People who lose their group are signed out within ten minutes. |
| Someone impersonates vCenter, ESXi, or this server | Exact certificate pinning everywhere, checked before any password is sent. |
| A malicious guest filesystem | Filesystems are parsed inside a throwaway libguestfs VM, never by the server's own kernel. |
| A bug that writes to a source disk | Disks are attached for backup in *independent non-persistent* mode. ESXi discards every write. |
| A restore to the wrong disk | A device must match by unique ID, size and slot, and must have appeared after the attach, before one byte is written. |
| Covering tracks | The audit log is chained with a keyed hash and can be forwarded to syslog. |
| A malicious update | The console cannot install anything. A separate root service does, only from the repository root chose, only newer versions, and only if the release tag carries an SSH signature you trust. The version inside the signed text must match its name. The Windows app checks its new copy against a hash the server holds. |
| The console mounting something harmful | The console cannot mount anything. A separate root service does, only NFS and SMB, only under `/mnt/vmbackup`, and never with programs, devices or setuid files allowed. It checks every part of a request, and keeps NAS passwords where only root can read them. |
| Someone attacking the open port of an offsite link | It is WireGuard, which answers only the other NAS's key, plus a second shared key. A separate root service makes the link; the console cannot. This server's firewall drops everything that arrives through it and is not an answer, so a taken-over NAS cannot reach the console or SSH. |
| Supply chain | Dependencies are locked by hash. The console has no third-party JavaScript. The agent uses only the Go standard library. |

## What is not protected

- **Root on the backup server.** Root can read the stored vCenter password and repository passphrase, because scheduled jobs need them. Give this VM no other purpose, and patch it.
- **Immutability against root or the NAS.** The local lock is enforced by this server. Someone with access to the storage itself can delete files. Take ZFS snapshots of the share on both NASes, which this server cannot delete.
- **NFSv3 while a VM runs from a backup.** NFSv3 has no real authentication. The server answers only the ESXi hosts involved and stops when you finish, but use a private storage network.
- **The other NAS itself.** Whoever runs it can delete the copy there, and without a passphrase also read it. The container that you paste there has administrator rights inside itself, as WireGuard needs, and sees only the one folder you chose.
- **A lost passphrase.** Nobody can recover it. Keep it outside this server.

- **A stolen release signing key.** Whoever has it, and can also push to the repository, can offer an update that runs as root. Keep it on your own computer with a passphrase, not on the backup server and not in GitHub.

## Hardening checklist

- [ ] Give the repository a passphrase. It cannot be added later: a new repository is needed
- [ ] Allow ports 443 and 80 only from your management network
- [ ] Use the limited vCenter role, not `administrator@vsphere.local`
- [ ] Keep the backup server and its storage off the domain. If people sign in with the directory, do not give it an administrators' group
- [ ] Set an immutability period on every job, and snapshot the share on the NAS
- [ ] Turn on the [offsite NAS copy](docs/offsite.md), and take ZFS snapshots there
- [ ] Turn on two-factor sign-in under Account, at least for administrators
- [ ] Create a second administrator and turn on approvals
- [ ] Forward the audit log to syslog
- [ ] Test a restore every quarter

**Settings > Security check** in the console covers most of this.
