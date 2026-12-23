# Updates

**Settings > Updates** in the console shows the installed version, any newer one with what changed, and a button to install it. The server also looks once a day by itself.

## What the button does

1. Asks for your password again, and a six-digit code if you use two-factor sign-in. Only administrators can update.
2. Refuses while a job runs or a VM is running from a backup. No new job starts until the update ends. Jobs that came due start right after.
3. Checks that the version is what it says it is, and its signature if you require one.
4. Installs the new version beside the old one, while the console keeps working. This takes a few minutes.
5. Saves a copy of the settings, then switches. The console is away for well under a minute.
6. If the new version does not start, puts back the old version and its settings, and tells you why.

The Windows app updates itself from your server, so PCs need no access to GitHub, also when the repository is private. Guest agents are not updated this way: run their installer again when the changes mention them.

## Setting it up

Choose who decides what may run on the server. You can change it later.

### GitHub publishes, and you click Update

Run this once on the backup server:

```bash
sudo vmbackup-update allow-unsigned
```

A new version on `main` is then published by itself, but only after every check on GitHub has passed. Nothing installs until an administrator clicks **Update**.

Your GitHub account becomes the lock. Anyone who gets into it could publish code that runs as root here once somebody clicks Update, so protect it with a passkey or two-factor sign-in.

### You sign each release with a key

The server then refuses anything that you did not sign, even if someone gets into your GitHub account. In exchange, you publish each version from a computer that has the key. In a copy of this repository there (in Git Bash on Windows):

```bash
./deploy/release.sh setup
git commit -am "Add release key" && git push
```

It makes a signing key in `~/.ssh/vmbackup-release` and prints a command to run on the server:

```bash
sudo vmbackup-update trust 'ssh-ed25519 AAAA...'
```

Give the key a passphrase, and keep a copy somewhere safe. With a key in `deploy/release-signers`, GitHub stops publishing by itself. A server you install after pushing the key trusts it already. `sudo vmbackup-update require-signature` turns the check back on if you switched it off.

## Publishing a version

1. Raise the version in the five places that hold it, and describe it in `CHANGELOG.md`. A test fails if they disagree.
2. Push to `main`. When the checks pass, GitHub makes the tag and the release page (`deploy/publish.sh`). A push without a new version publishes nothing. It runs only the main tests, about 7 minutes. A new version runs all of them, about 30, which matters because a private repository has 2,000 free minutes a month.

If you sign releases yourself, wait for the checks, then run `./deploy/release.sh` on your own computer. It lists every commit since the last release, asks you to confirm, signs the version and publishes it with the Windows app.

## Private repositories

The server needs a read-only deploy key. If you cloned with one over SSH, the installer copies it to `/etc/vmbackup/update-key`, where only root can read it. To add one later:

```bash
sudo ssh-keygen -t ed25519 -N '' -f /etc/vmbackup/update-key
sudo cat /etc/vmbackup/update-key.pub
```

Add the public key on GitHub under **Settings > Deploy keys** without write access. The `repo` line in `/etc/vmbackup/update.json` must then start with `git@github.com:`.

A deploy key reaches only what is in git, not the files on a release. For versions that GitHub publishes, the Windows app is therefore kept in git as well, under `refs/app/windows`. The server fetches it from there and checks its SHA-256 against the version's tag. After a release signed by hand from a private repository, replace the app on your PCs yourself.

## From the command line

```bash
sudo vmbackup-update check
sudo vmbackup-update install 0.3.0
sudo less /var/lib/vmbackup-update/install.log
```

Going back to an older version on purpose is not possible from the console, because an old signed release may have a known hole. Check out the old tag and run `sudo ./deploy/install.sh`.
