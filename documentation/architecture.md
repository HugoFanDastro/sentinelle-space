# Architecture

Sentinelle Spatiale is a single Python process. It schedules independent
modules, each of which fetches public data, builds one or more Discord
embeds, and hands them to a webhook delivery layer. A local SQLite
database stores events, scheduled reminder levels, delivered messages and
per-module cursors.

## Entry point

The process starts in `sentinelle/main.py`:

- `python -m sentinelle.main` starts the long-running scheduler.
- `python -m sentinelle.main --once <module>` runs one module once and
  exits. `--date` selects a target date for date-aware modules;
  `--dry-run` builds the payloads without sending or marking anything.
- `--mode-test` only inspects whether test mode is configured.
- `--autocheck` runs the configuration checks and exits with a non-zero
  status if the configuration is unusable.

At startup the scheduler performs an autocheck, optionally sends a test-mode
banner, seeds a default season/event when the community database is empty
(`sentinelle/core/amorcage.py`), then registers every enabled module from
the `scheduler` section of `config.yaml`.

The historical inauguration path is not wired: the process always starts
nominally.

## Module registry

`MODULES` in `sentinelle/main.py` maps a module name to its runner. The
registry currently contains the following families:

| Family | Modules |
| --- | --- |
| Space weather | `aurores`, `atmosphere`, `surveillance_flux` |
| Launches and missions | `lancements`, `missions` |
| Orbital objects | `geocroiseurs`, `rentrees`, `transits` |
| Small bodies | `cometes`, `meteores` |
| Eclipses | `eclipses` |
| Astronomy of the day | `apod`, `ciel_du_jour`, `exoplanetes`, `cosmos_violent` |
| Media and news | `actus`, `veille`, `anecdotes` |
| Community | `anecdotes_notes`, `quiz`, `diffusion_publique`, `recap_changements`, `diffusion_temps_reel`, `anecdotes_public`, `niveaux_hebdo`, `journal_public` |

The registry is the only place where module names are bound to code. A
module that is configured but absent from the registry is ignored, with a
log line, instead of crashing the scheduler.

## Execution wrapper

Every module run goes through `executer_module`:

1. A per-module lock from `sentinelle/core/verrous_cycle.py` serialises
   runs, including the one-shot wake-ups scheduled for reminder levels.
   The lock lives in a dedicated module so that `__main__` and
   `sentinelle.main` share one lock instance rather than two.
2. `superviseur.debut_cycle_module` records the start.
3. The module runner is called. A raised exception is caught, logged with
   its traceback, recorded as a crash in the supervisor, and does not
   propagate to the scheduler.
4. `journal_cycle.journaliser` compares the database before and after the
   cycle and posts a compact summary of silent movements to `#logs`.
5. The supervisor records `ok`, `echec`, `dry_run` or `plantage`, without
   overwriting an explicit failure reported by the module itself.

Module runners return a boolean: `True` when a payload was delivered (or a
dry-run payload was built), `False` when there was nothing to send. The
return value is used by `--once` to set the exit status.

## Delivery path

`executer_module` → module builds an embed → `sentinelle/core/discord_sender.py`:

- The destination webhook is selected from the environment by category.
  Test mode redirects every destination to `WEBHOOK_TEST`.
- The sender applies a per-subcategory identity (display name and avatar)
  through `sentinelle/core/identity.py`.
- Delivery is reserved in `posted_messages` before the network call. An
  uncertain delivery (timeout, ambiguous 5xx, unreadable 200) blocks an
  automatic replay for a bounded interval, and the reservation is also
  persisted in `source_state` so that a restart cannot reopen a blind
  replay.
- `429` responses respect `Retry-After` up to a bounded delay; a longer
  delay is an explicit abandonment, and the next natural cycle resumes.
- `sentinelle/core/continuite_discord.py` enforces message continuity
  (ordering and references between successive messages of a category).

The sender never reads messages. It is a writer only.

## Data flow

```
config.yaml + .env
        │
        ▼
  config loader ──► modules ──► local calculations (Skyfield / SGP4)
        │                        │
        │                        ▼
        │                 embed builder
        │                        │
        ▼                        ▼
   SQLite store ◄──── events, alert_schedule, posted_messages
        │                        │
        ▼                        ▼
  supervisor / journals     Discord webhooks
```

- `events` stores one normalised event per source record.
- `alert_schedule` stores the reminder levels computed for an event.
- `posted_messages` stores what was actually delivered, per event and per
  level.
- `source_state` stores module cursors, delivery guards and the supervisor
  state as JSON values.

The database is the only shared state between modules. There is no
in-process message bus.

## Scientific layer

`sentinelle/core/skyfield_engine.py` loads JPL DE421 once per process and
exposes topocentric observers for the configured sites. Module code calls
it for rise/set, lunar phase, meteor radiants, comet and transit
geometry. Orbital propagation for re-entries and satellite transits uses
SGP4 with public TLEs.

The reference frames, formulas and thresholds are documented in
[scientific-methods.md](scientific-methods.md).

## Dependency direction

```
main.py ──► scheduler ──► modules ──► core (database, config, science, sender)
                          │
                          └────────► utils
```

Rules enforced by review:

- `core` never imports `modules` or `main`.
- `modules` never import `main`.
- The scheduler calls modules through the registry, never by importing a
  module implementation directly.
- Heavy network calls are made inside a module cycle, never at import time.

This keeps a module crash local and makes `--once` behave like the
scheduler for a single module.

## Concurrency

- APScheduler runs a bounded thread pool; a module cycle never holds the
  pool indefinitely because network calls have timeouts.
- Per-module locks prevent two runs of the same module at the same instant,
  including the cron and a scheduled one-shot wake-up.
- The supervisor and `source_state` writes are guarded by a dedicated lock
  so that modules sharing a cron tick cannot overwrite each other's records.
- A module's state write is a load-modify-save sequence under that lock;
  network deliveries happen outside it.

## Failure isolation

| Failure | Behaviour |
| --- | --- |
| One module raises | Traceback logged, recorded as a crash, other modules continue. |
| External API down | Module returns `False` or records an explicit failure; retries are bounded. |
| Discord 429 | Bounded `Retry-After` respect, otherwise the next cycle resumes. |
| Database locked | Guarded connection reports the error; the cycle is recorded as failed. |
| Configuration invalid | Autocheck refuses to start the scheduler. |
| Restart during a cycle | Locks are recreated; persisted cursors prevent duplicate reminders. |

The design is deliberately conservative: losing one cycle is acceptable,
posting a duplicate or a fabricated alert is not.
