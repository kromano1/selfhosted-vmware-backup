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
- **The summary**, every day or on Mondays: what is protected, what failed, which backups are late and how much space is left.

Restores are not reported, because somebody is watching them. Moving a started VM to storage is, because it goes on in the background.

If a service does not answer, the server tries twice more within about half a minute. The page shows when each alert last worked, and the reason if it did not. An alert that fails never holds up a backup or the other alerts.

If this server itself is down it cannot tell you. For that, use **Uptime monitor** on the same page.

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
