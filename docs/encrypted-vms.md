# Encrypted VMs and virtual TPMs

**A VM with a virtual TPM but no encrypted disks** backs up normally. TPM secrets cannot be exported, so tick **Add a new virtual TPM** when you restore. If the guest uses BitLocker, have its recovery key ready *before* you need it.

**A VM with encrypted disks** can only be read by a backup server that is itself encrypted. That is VMware's rule. Apply an encryption storage policy to the backup server VM's home files, with the same key provider.

The data is decrypted by ESXi as it is read, then encrypted again by this server under your repository passphrase. In a repository without a passphrase, or one that leaves compression to the NAS, the backup of an encrypted VM can be read by anyone who can read the folder. The restored VM is not encrypted: apply the policy again in vCenter.

This is written to VMware's documentation but has not been tested against a real key provider.
