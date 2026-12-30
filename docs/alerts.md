# Alerts

Set these up in the console under **Settings > Alerts > Add an alert**. Each service shows its own steps, and **Send a test** works before you save. You can add up to 20, for example Discord for everything and a phone for failures only.

| Service | What you need | Good to know |
|---|---|---|
| Discord | A channel's webhook address | Can notify @here or @everyone on a failure |
| Slack | An incoming webhook address | Can notify @here or the whole channel on a failure |
| Microsoft Teams | An address from the Workflows app | Microsoft retired the older Incoming Webhook connector in 2026 |
| Google Chat | A space's webhook address | Needs Google Workspace |
| Mattermost | An incoming webhook address | |
| Matrix | Homeserver, internal room ID, access token | Messages arrive unencrypted, also in an encrypted room |
| Telegram | A bot's token | **Find my chats** fills in the chat ID |
| ntfy | A topic, and a token if your server asks for one | On ntfy.sh anyone who knows the topic can read it |
| Pushover | User key and API token | A failure arrives with high priority |
| Gotify | Server address and app token | |
| PagerDuty | An Events API V2 integration key | The incident closes by itself when the backup works again |
| Email | A mail server | Port 465, or 587 and others with STARTTLS |
| Something else | Any address that takes a webhook | Home Assistant, n8n and others |

## What is sent

- **Failures and warnings** from backups, checks, clean-ups, offsite copies, guest agents and moves to storage, with the machines concerned and the reason.
- **Works again**, once, when the next run of the same job succeeds.
- **Successes**, if you choose *Everything*.
- **The backup server itself**: its own disk is nearly full, or its memory has been short for ten minutes. You hear once, and once more when it is over.
- **The summary**, every day or on Mondays: what is protected, what failed, which backups are late and how much space is left.

Restores are not reported, because somebody is watching them. Moving a started VM to storage is, because it goes on in the background.

**An email can look the way you want.** Its subject can hold `{title}` (what happened), `{status}`, `{server}`, `{date}` and `{time}`, for example `{status}: {title}`. The email itself is HTML with colors and tables, plain text, or one short line for a phone or an address that turns email into text messages.

An email about a backup starts with one sentence that says how it went, on green, yellow or red. Below it are:

1. The numbers: machines backed up, time taken, data read and new data stored.
2. **Needs attention**: what failed and why, and when each of those machines had its last good backup. Machines with the same problem are together.
3. Every machine with its result, type, sizes and time, failures first. At most 100, because Gmail cuts off longer emails. The CSV file has all of them.
4. The start and end, the average speed, the free space and the next run.

Every other email has the same look. An offsite copy says how much was copied and how much space is left there, a check says which backups are damaged, and a warning about the server, the internet line or the vCenter password says what to do.

The summary looks the same, with your repositories, offsite copies and the newest backup of each machine. The button **Open the console** uses the name under which you opened the console when you last added or tested an alert. If that was a bare IP address there is no button, because mail filters distrust such links.

HTML and plain text can come with **the details as a CSV file**, for a spreadsheet or a ticket system. After a backup it has a row for each VM: result, reason, full or incremental, consistency, size, newly stored data and duration. With the summary it has the newest backup of each VM. *Leave out names and details* leaves them out of the file too.

If a service does not answer, the server tries twice more within about half a minute. The page shows when each alert last worked, and the reason if it did not. An alert that fails never holds up a backup or the other alerts.

If this server itself is down it cannot tell you. For that, use **Uptime monitor** on the same page.

## A NAS that is switched off at night

A program that switches your NAS off to save power, such as nas-power 1.11.0 or newer, can ask this server first. Connect it under **Settings > NAS shutdown**: tick the storage it switches off, and paste the code into the program. In nas-power that is **Settings, Backup server**.

- **A backup, a restore or a VM that runs from a backup** keeps the NAS on until it is finished.
- **An offsite copy or comparison** does not. It stops when the program says that the NAS goes off. A copy keeps what is already there and carries on when the NAS is back. The program can also wait for copies, if you prefer.
- **While the NAS is off** nothing starts that needs it. Jobs and copies that are due start when it is back.
- If nobody says that the NAS is back, this server stops holding back after 14 hours. **It is back** in that tab does so right away.

The code holds a key that can ask what runs on that storage and say when it goes off and comes back, and nothing else. This server keeps only a hash of it. The code also holds the fingerprint of this server's certificate, so a new certificate needs a new code.

For your own script: `GET /nas-power` with `Authorization: Bearer KEY` returns `busy`, a list with `what`, `percent` and `yields` (true: it stops when told). `POST` the JSON `{"nas": "off"}` before the shutdown, wait until `busy` is empty, and `{"nas": "on"}` afterwards.

## Security

- Webhook addresses and tokens are encrypted on this server and never shown again. Whoever has a webhook address can post to it.
- If you change the server of an alert, its token has to be entered again, so that it never goes to another server.
- Messages hold machine names and error texts. **Leave out names and details** sends only that something failed.
- Adding, changing and removing alerts needs your password, and is in the audit log.

## The webhook

A POST with JSON:

```json
{"title": "Nightly failed", "status": "failed", "text": "Nightly failed\n- web-01: ...", "content": "the same, up to 2000 characters"}
```

`status` is `failed`, `warning`, `cancelled`, `recovered`, `success`, `summary` or `test`.
