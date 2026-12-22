# The guest agent

Most VMs do not need it. Use it for disks a snapshot cannot capture: physical RDMs, independent disks, shared disks and physical machines.

1. In the console, open **Guest agents** and choose **Add agent**. Copy the token.
2. On the machine, as an administrator:
   - Windows: `.\install-agent.ps1 -Server https://backup:8443 -Fingerprint ...`
   - Linux: `sudo ./install-agent.sh https://backup:8443 ...`
3. Back in the console, choose its volumes.

On Windows Server the snapshot involves VSS writers, so SQL Server and Exchange data is application-consistent. Other Windows editions get a crash-consistent copy. On Linux, a mounted volume must be on LVM with free space in its volume group.

To write a volume back, which erases the target:

```
vmbackup-agent points
vmbackup-agent restore -point ID -volume 0 -target E:
```

An agent's token can only add and read that machine's own restore points. It cannot delete anything.
