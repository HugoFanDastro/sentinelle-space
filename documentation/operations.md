# Operations

This document describes how a running instance behaves: schedules,
retries, budgets, supervision, logging, health and backups. It describes
the code, not a specific deployment.

## Scheduling

The scheduler is APScheduler, started by `python -m sentinelle.main`. Each
enabled module in the `scheduler` section of `config.yaml` is registered
with its cron expression. Cron expressions are written in
**Europe/Paris** time; the scheduler converts them, so a machine in another
timezone does not shift the cycles.

The public configuration enables these cycles:

| Module | Cron (Europe/Paris) |
| --- | --- |
| `lancements` | every 10 minutes |
| `missions` | every 3 hours |
| `exoplanetes` | 03:00 and 15:00 |
| `cosmos_violent` | 06:00 and 18:00 |
| `cometes` | every 3 hours |
| `meteores` | 08:00 and 21:00 |
| `eclipses` | every 3 hours |
| `transits` | every 2 hours |
| `aurores` | every 5 minutes |
| `geocroiseurs` | every 30 minutes |
| `atmosphere` | every 5 minutes |
| `rentrees` | hourly, plus a 10-minute one-shot inside a 12-hour re-entry window |
| `apod` | 07:30 |
| `ciel_du_jour` | 00:00 |
| `actus` | 20:00 |
| `surveillance_flux` | every 6 hours, plus a check at boot |
| `veille` | 10:00 and 22:00 |
| `anecdotes` | 07:00 |
| `anecdotes_notes` | 06:45 |
| `quiz` | 06:30 |
| `diffusion_publique` | Sunday 20:00 |
| `recap_changements` | hourly |
| `diffusion_temps_reel` | every minute |
| `journal_public` | 22:05 |
| `anecdotes_public` | Monday 07:00 |
| `niveaux_hebdo` | Monday 09:00 |

A module may be enabled without being implemented: it is ignored with a
log line rather than registered as a failing job. If no module can be
registered at all, the scheduler refuses to start.

The scheduler also registers a supervision heartbeat every 15 minutes.

## Reminder levels

A module that publishes a reminder for an event (`7j`, `1j`,
`T-15min`, ...) creates one row per level in `alert_schedule` and
programs a one-shot wake-up at the exact deadline, with a small margin.
The cycle cron is only a safety net: the reminder does not depend on the
next poll.

A reminder level already marked as sent is never sent twice. The unique
key `(event_id, palier)` and the persisted `posted_messages` row are the
durable guards. A wake-up and a cron tick that overlap cannot both deliver:
the per-module lock serialises them.

After a restart, overdue levels are replayed once by the catch-up logic
for the modules that opt in. A level already sent stays sent.

## Retries

- Generic modules use 10-minute retries, up to 4 attempts per request.
  Beyond that, the next natural cycle resumes normally.
- The APOD translation chain has its own schedule (45 minutes, about
  20 hours in total) so that the French text is published later rather
  than omitted, with a visible delay note.
- `lancements` keeps a slow retry because the Launch Library 2 throttle
  is the real limiter.
- `aurores` retries are bounded and the episode state machine prevents
  repeating the same alert.

A retry never weakens an alert: the original problem is posted in
`#logs`, each missed retry is posted with its next attempt time, and a
single message is posted when the service recovers.

## API budgets

The project declares, for each external API, the expected request load
and an operational ceiling, and computes a worst case including retries.
`python -m sentinelle.main` prints the budget summary at boot and logs an
error when a module exceeds its safety margin. A test enforces the
declarations; a module that calls an API absent from the table fails the
test rather than passing silently.

Cache lifetimes are declared per module so that a cron interval is covered
by the cache. Examples: a 3-hour TLE cache for a cycle that runs every
2 hours, and a 3-hour cache for the 3-hour comet cycle.

The exact ceilings depend on each provider and are documented in the code
(`sentinelle/core/budget_api.py` and the comments in `config.yaml`). They
are operational assumptions, not provider guarantees, and can change
without notice.

## Supervision

The supervisor records every module run in `source_state` under
`_supervision`: the timestamp and the issue (`ok`, `echec`, `dry_run`,
`plantage`), plus active late alerts.

Every 15 minutes it checks that each enabled module ran within 1.5 times
its cron interval. A module that is late raises one alert in `#logs`,
and the alert is cleared when the module runs again. The clock starts at
process boot, so a deployment does not immediately report a false late
alert for a cycle that fell during the restart.

A module can report its own failure (`echec`). The supervisor keeps that
record instead of overwriting it with `ok`, otherwise retry counters and
failure streaks would reset at every cycle.

## Logging

- Standard logs go to the process output, collected by the service
  manager in a real deployment.
- `#logs` receives operational summaries: late modules, crash reports,
  database alarms, backup alarms, API budget overruns, and a compact
  summary of silent database movements.
- Suppressions and delivery failures are kept in SQLite with a bounded
  trail; no message content and no token is stored.
- A daily heartbeat proves the service is alive: silence must mean
  something.

Logs never contain a webhook URL, a token or an API key. Diagnostics
name the file, the line and the rule, never the matched value.

## Health

The service is passive: it opens no inbound port. A dead-man's switch is
the only way to detect a silent machine. When `SANTE_PING_URL` is set,
the process sends an outgoing heartbeat every 5 minutes; the external
service alerts when the heartbeats stop. The URL is a secret: anyone who
has it can simulate heartbeats.

When `SANTE_PING_URL` is empty, the feature is disabled, no request is
made, and the logs stay quiet. A heartbeat failure is logged at debug
level and never stops the watch loop.

## Backups

An offline maintenance job creates a compressed SQLite backup using the
SQLite backup API, which remains consistent while the service writes.
Default retention is 14 days.

Safety checks:

- A missing production database raises an alarm and creates no backup.
- A backup smaller than 100 KB raises an alarm: a healthy database is
  about 1 MB, and a tiny archive is almost certainly emptied.
- Archives are protected by restrictive permissions because they contain
  community data, XP and history.

Restoration, in outline:

1. Stop the service.
2. Decompress the chosen archive into a temporary file.
3. Check `PRAGMA integrity_check` and the table count.
4. Move the current database aside, then move the restored file into
   place.
5. Start the service and check the logs, the schema migrations table and
   a known event count.

Never restore an old configuration or an old webhook that was revoked:
the code may be rolled back, the credentials may not.

## Deployment expectations

The service is deployed from a versioned source tree and restarted by the
service manager. A deployment is not a Git push of the development
history: a public candidate has its own independent history.

After a restart, the operator checks:

- the expected commit is checked out;
- the service is active and did not restart in a loop;
- the startup logs show the scheduler, the autocheck and no traceback;
- `PRAGMA integrity_check` returns `ok` and foreign keys are clean;
- the next natural cycle completes and creates its expected records;
- no critical error appears in the logs.

A deployment that only changes documentation does not need a production
restart, but a deployment that changes code does.
