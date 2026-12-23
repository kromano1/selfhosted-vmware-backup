# Updates

**Settings > Updates** in the console shows the installed version, any newer one with what changed, and a button to install it. The server also looks once a day by itself.

## What the button does

1. Asks for your password again, and a six-digit code if you use two-factor sign-in. Only administrators can update.
2. Refuses while a job runs or a VM is running from a backup. No new job starts until the update ends. Jobs that came due start right after.
3. Checks the release's signature.
4. Installs the new version beside the old one, while the console keeps working. This takes a few minutes.
5. Saves a copy of the settings, then switches. The console is away for well under a minute.
6. If the new version does not start, puts back the old version and its settings, and tells you why.

The Windows app updates itself from your server, so PCs need no access to GitHub. Guest agents are not updated this way: run their installer again when the changes mention them.

## Setting it up

Releases must be signed, so that someone who gets into your GitHub account still cannot run code on your backup server. This takes one key and two commands.

**On your own computer**, in a copy of this repository (in Git Bash on Windows):

```bash
./deploy/release.sh setup
git commit -am "Add release key" && git push
```

It makes a signing key in `~/.ssh/vmbackup-release` and prints a command for the next step. Give the key a passphrase, and keep a copy somewhere safe.

**On the backup server**, run the command it printed:

```bash
sudo vmbackup-update trust 'ssh-ed25519 AAAA...'
```

A server you install after pushing the key trusts it already.

### If you would rather not sign

```bash
sudo vmbackup-update allow-unsigned
```

The server then installs any version tag in the repository. Anyone who can push there can run code as root on your backup server. `sudo vmbackup-update require-signature` turns the check back on.

## Publishing a version

1. Raise the version in the five places that hold it, and describe it in `CHANGELOG.md`. A test fails if they disagree.
2. Push to `main` and wait for the checks to pass.
3. On your own computer, run `./deploy/release.sh`. It lists every commit since the last release, asks you to confirm, signs the version and publishes it with the Windows app.

Read that list. The signature says you looked.

## Private repositories

The server needs a read-only deploy key. If you cloned with one over SSH, the installer copies it to `/etc/vmbackup/update-key`, where only root can read it. To add one later:

```bash
sudo ssh-keygen -t ed25519 -N '' -f /etc/vmbackup/update-key
sudo cat /etc/vmbackup/update-key.pub
```

Add the public key on GitHub under **Settings > Deploy keys** without write access. The `repo` line in `/etc/vmbackup/update.json` must then start with `git@github.com:`.

A deploy key reaches only the code, not the files on a release. With a private repository the server therefore has no copy of the Windows app, and you replace the app by hand.

## From the command line

```bash
sudo vmbackup-update check
sudo vmbackup-update install 0.3.0
sudo less /var/lib/vmbackup-update/install.log
```

Going back to an older version on purpose is not possible from the console, because an old signed release may have a known hole. Check out the old tag and run `sudo ./deploy/install.sh`.
