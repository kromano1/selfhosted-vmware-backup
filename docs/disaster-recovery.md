# When the backup server is gone

You need the repository folder, and its passphrase if it has one.

## Rebuild the server

1. Install the new server, and create an administrator.
2. In the console, choose **Repositories > Add repository**, enter the NAS and the folder, and open the repository found there with its passphrase. If you only need a VM back, you can stop here: connect vCenter and restore.
3. A repository without a passphrase holds no copy of the settings, because that copy contains passwords. Make the jobs again. Otherwise, to bring back jobs, users and settings, find the newest settings file and load it:

   ```bash
   sudo ls /mnt/vmbackup/*/*/settings
   sudo systemctl stop vmbackup
   sudo -u vmbackup /opt/vmbackup/venv/bin/vmbackup admin restore-settings --file /mnt/vmbackup/NAME/vmbackup/settings/20270101.json
   sudo systemctl start vmbackup
   ```

4. Under **Repositories**, choose **NAS settings** on each repository, type the NAS password if it has one, and choose **Test and save**.

Jobs, users and stored passwords come back. The offsite copy starts turned off, because the new server has a new SSH key: add it on the NAS and turn the copy on again. Alerts come back too, if the copy was made by version 1.2 or newer. Check the backup server's UUID in **Settings > vCenter**, because this is a new VM.

## Read a backup with no server and no vCenter

On any Linux machine with Python 3.12:

```bash
pip install .
vmbackup recover /mnt/backup-store/repo                              # list restore points
vmbackup recover /mnt/backup-store/repo --point ID --out /data/out   # write the disks as raw images
qemu-img convert -O vmdk -o subformat=streamOptimized disk0.raw disk0.vmdk
```

An [offsite copy](offsite.md) works the same way: point the command at its folder.

## Practise

Do this once before you need it. A backup nobody has restored is a guess.
