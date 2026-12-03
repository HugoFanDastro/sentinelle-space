# Security

Sentinelle Spatiale is a passive publisher. Its security model is
deliberately small: protect the credentials that let it post, keep the
local database and its backups private, and never read community
messages.

## Secrets

The following values are secrets. They live in `.env` (ignored by Git) or
in the deployment's secret store, never in a tracked file, a log, a test,
a screenshot or a documentation example:

- Discord webhook URLs (the token is in the URL);
- the Discord bot token and any channel identifier used by the optional
  community gateway;
- `NASA_API_KEY`, `GEMINI_API_KEY`, `TNS_API_KEY`, `X_BEARER_TOKEN`; <!-- pragma: allowlist secret -->
- Space-Track identity and password;
- `SANTE_PING_URL` (anyone with it can simulate heartbeats);
- any SSH key or access token used to deploy.

`.env.example` contains only names and empty values. It never contains a
real value. A module with an empty credential is disabled or reports the
missing configuration; it never falls back to a hard-coded secret.

## Webhook credentials

A Discord webhook URL is a bearer credential: anyone who has it can post
to the channel, and the webhook that owns a message is the only one that
can edit it.

Consequences, accepted and documented:

- A leaked webhook must be revoked by its owner. Revocation is immediate
  and irreversible: the old URL stops working, and old messages remain.
- Rotating a webhook does not migrate the messages it posted. Only the
  new webhook can post new messages; old messages can be deleted by the
  bot but not edited by the new webhook.
- A revoked webhook, URL or token is never restored, even during a code
  rollback. Rolling back code does not restore credentials.

Rotation is a manual, reviewed operation, in small batches, with a test
message in a controlled channel and the old webhook kept until the new
one is proven. It is never automated by a cron.

## Least privilege

- The bot needs only the permissions required to post to the configured
  webhooks. The optional community gateway needs **Manage Roles** to create
  subscription roles, and the bot's own role must be above the roles it
  creates.
- The optional slash commands are read-only and are registered only when
  explicitly enabled.
- No message-content intent is requested. Community features use the
  author, the server and the timestamp only.
- The service opens no inbound port. A dead-man's switch is outgoing
  only.
- The deployment account is not an administrator of the Discord server,
  and the database file is readable only by the service account.

## Data protection

- The local database contains events, delivery history and optional
  community data (XP, quests, seasons, moderation trail).
- It contains no message content and no token. The moderation trail
  stores identifiers, type, period, reason, result and dates only.
- Backups contain the same data and are protected with restrictive
  permissions. They are never committed, never exported and never
  attached to a public issue.
- Test mode uses a separate environment and separate counters. Test data
  can be reset without touching real rankings.
- Logs name the file, the line and the rule for a refused pattern, never
  the matched value.

## Repository hygiene

- `.env`, `config.yaml`, databases, backups, keys, archives and local
  reports are ignored by Git.
- The public export is fail-closed: an unclassified tracked file blocks
  the export, and a known secret pattern blocks it after redaction.
- Redactions are deterministic and reviewed. A new personal datum must be
  added to the export policy before it can leak into a candidate.
- Never commit a real observation site, a personal coordinate, a Discord
  identifier or a personal path. The example configuration uses
  fictitious sites.
- Never disable a secret scan to make a candidate build pass. Fix the
  candidate or the policy instead.

## Reporting a vulnerability

Report a security issue privately, using the private security advisory
channel of the hosting platform. Do not open a public issue with a secret,
a webhook URL or a reproduction against a live instance.

A useful report includes the affected version, the component, the impact
and a minimal reproduction with fictitious credentials. Never include a
real token: revoke it first if it was exposed.

## Incident response, in outline

1. Stop the affected delivery path or disable the affected module.
2. Revoke the exposed credential at its provider.
3. Replace it with a new value in the deployment's secret store.
4. Restart the service only after the new value is in place.
5. Check the logs for unauthorized use and the database for unexpected
   changes.
6. Restore a verified backup if data was damaged.
7. Document the incident privately, without reproducing the secret.

A code rollback does not restore credentials. A credential that was
revoked stays revoked.
