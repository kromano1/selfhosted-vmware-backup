# Sign in with Active Directory or LDAP

People can use the password they already have, and their groups decide what they may do here. Set it up under **Settings > Users > Sign in with Active Directory or LDAP**.

It works with Active Directory, Samba as a domain controller, and directories such as OpenLDAP and FreeIPA.

## Think about this first

Backups are the way back after an attack, and attackers often take over the domain first. Whoever controls the directory can then sign in here with the roles you hand out below. So:

- **Leave the group for administrators empty** unless you need it. Restorers and operators cannot delete backups or change settings.
- **Keep a local administrator** with two-factor sign-in. The server never lets you remove the last one, and it works when the directory is down.
- **Turn on two-factor sign-in** for people from the directory as well. It is kept on this server, so a stolen domain password alone is not enough.
- Do not join the backup server itself to the domain. This feature does not need it.

## Set it up

1. **In the directory**, make an ordinary account that only looks things up, such as `vmbackup-lookup`. It needs no extra rights. Make a group for each role you want to use, such as `vmbackup-restorers`. In Active Directory, avoid the name *Backup Operators*, which is a built-in group with far-reaching rights on your servers.
2. **In the console**, enter the names of your servers. The next one is asked when the first does not answer.
3. **Choose how to trust their certificate:**
   - **Your own certificate authority signed it:** paste the authority's certificate. This is best for domain controllers, because they get a new certificate every year. On the server that runs Certificate Services, `certutil -ca.cert ca.cer` writes it, and `certutil -encode ca.cer ca.pem` turns it into text.
   - **This exact one:** read it in the form, and compare it on the server. When the server gets a new certificate, sign-in stops until you read it again.
4. Enter the place to look, such as `DC=example,DC=lan`, the lookup account and the groups.
5. Try it with a person. **Test** shows which role they get, before anything is saved.

Allow port 636 (LDAPS) or 389 (StartTLS) from the backup server to the directory. A connection without encryption is not possible, because the password travels over it. A domain controller answers on port 636 only once it has a certificate.

## How it behaves

- An account appears under **Users** after its first sign-in. `sam`, `EXAMPLE\sam` and `sam@example.lan` are the same person.
- Whoever is in several groups gets the strongest role, and whoever is in none stays out.
- Groups inside a group count in Active Directory. *Domain Users* does not work, because it is not listed as a membership.
- An account on this server always wins over one with the same name in the directory.
- Every ten minutes the server checks the people who are signed in. Someone who was disabled, removed or taken out of the groups is signed out, and a changed role applies. When the directory does not answer, nobody is signed out.
- A new person with the name of someone who left does not get the old account. Delete that one first.
- You can disable an account here, whatever the directory says.
- The lookup account's password is stored encrypted, never shown again, and sent only to the servers it was entered for.
