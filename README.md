# Sentinelle Spatiale

Sentinelle Spatiale is a self-hosted Python service that monitors space
weather, near-Earth objects, launches, re-entries and astronomical events, and
publishes structured reports to Discord through webhooks. It computes local
observing circumstances with Skyfield and the JPL DE421 ephemeris, stores its
state in SQLite, and schedules each module with cron-style rules.

The project has been operated as a single-node private deployment since
October 2026. This repository is a controlled public export of that codebase:
it contains the application, its synthetic tests, an example configuration and
the public documentation. It contains no production configuration, no private
history, no webhook URL, no API key and no real community identifier.

> **Status: public open-source release (December 2026).** There is no tagged
> release yet. The service is operated as a single-node private deployment;
> this repository is the public source, documentation and issue tracker.

## Objectives

- Publish timely, sourced reports about events that are observable or relevant
  to a general audience: aurora, eclipses, meteor showers, comets, planetary and
  station transits, close approaches, re-entries, launches and mission news.
- Compute local circumstances rather than copying a global forecast: rise and
  set times, altitude above the horizon, solar elevation, transit central paths
  and visibility windows for configured observer sites.
- Avoid duplicate or stale alerts through persistent identifiers, reminder
  schedules and per-source state.
- Degrade explicitly when an external service is unavailable: report the
  failure, retry within a declared budget, and never invent missing data.
- Keep the scientific method auditable: formulas, units, assumptions, sources
  and uncertainties are documented in `documentation/`.

## Features

The table distinguishes what is implemented and operated in the private
deployment from what is only planned. "Optional" means the module exists but is
disabled unless its configuration and credentials are provided.

| Area | What it does | Status |
| --- | --- | --- |
| Astronomy picture of the day | Fetches NASA APOD, keeps a local history, optionally translates the explanation, handles media and retries | Implemented |
| Launches | Tracks the Launch Library 2 schedule, announces new launches, sends reminders, records outcomes | Implemented |
| Near-Earth objects | Reports close approaches below a configurable lunar-distance threshold | Implemented |
| Atmosphere | Reports JPL CNEOS Scout impact candidates and Fireball bolides | Implemented |
| Re-entries | Reports Space-Track TIP re-entry predictions with explicit uncertainty wording | Implemented, credentials required |
| Space weather / aurora | Reads NOAA SWPC Kp, GOES X-ray, proton and solar-wind products; alerts on episodes | Implemented |
| Eclipses | Computes lunar and solar eclipses locally, plus local circumstances for configured sites | Implemented |
| Meteor showers | Uses a built-in IMO shower calendar and computes radiant altitude | Implemented |
| Comets | Screens the JPL SBDB catalogue, computes visibility windows and reminders | Implemented |
| Planetary transits | Computes Mercury and Venus transits locally | Implemented |
| Station transits | Computes ISS and Tiangong solar/lunar transit candidates from TLEs | Implemented |
| Tonight's sky | Selects a few notable objects for the coming night | Implemented |
| Exoplanets | Reads the NASA Exoplanet Archive and reports new or updated planets | Implemented |
| Multimessenger events | Reads GraceDB superevents and transient notices | Implemented |
| Mission and space news | Aggregates configurable RSS feeds and optional X accounts | Implemented, optional credentials |
| Community features | Levels, quests, seasons, quizzes, anecdotes and weekly recaps on an optional Discord server | Implemented, optional |
| Slash commands and components | Discord gateway commands and interactive components | Implemented, optional |
| Operational supervision | Per-module health, API budget accounting, heartbeat and error reporting | Implemented |
| Web dashboard or hosted API | Browser interface or multi-user service | Planned, not implemented |
| Automated data redistribution | Public dataset or API for third-party reuse | Not planned |

Output messages are written in French. The code, identifiers, comments and
public documentation are in English or French as noted in each file.

## Architecture

```text
sentinelle/
  main.py              CLI entry point and module registry
  core/
    config.py          YAML configuration and environment secrets
    scheduler.py       cron-style scheduling and one-shot reminders
    database.py        SQLite connection, migrations and CRUD helpers
    migrations/        numbered SQL migrations
    alert_engine.py    alert state, thresholds and anti-duplicate guards
    discord_sender.py  webhook delivery and retry policy
    skyfield_engine.py DE421 ephemeris and topocentric calculations
    budget_api.py      declared external-API budgets
    superviseur.py     per-module health and error reporting
  modules/             one package per scientific or editorial domain
  models/              shared data structures
  utils/               time, text and formatting helpers
tests/                 synthetic tests with temporary databases
config.example.yaml    example configuration with fictitious sites
.env.example           supported environment variable names, no values
documentation/         public architecture, methods, data model and guides
```

**Execution flow.** `python -m sentinelle.main` starts an APScheduler instance.
Each enabled module has a cron rule in `config.yaml`. A cycle collects data from
its source, normalizes it, applies filters and thresholds, computes local
circumstances when relevant, writes state to SQLite, builds Discord embeds and
delivers them through webhooks. Reminders are scheduled as one-shot jobs at the
exact due time and are guarded against duplicate delivery.

**Delivery.** The nominal mode is webhook-only: the service does not read
messages and does not need a bot token. An optional `discord.py` gateway
provides slash commands and interactive components when explicitly enabled;
it is designed not to read member messages.

**Persistence.** A single SQLite database stores events, reminder schedules,
posted-message fingerprints, per-source state, APOD history and optional
community data. Migrations are numbered SQL files applied in order and recorded
in `schema_migrations`. The database is never committed.

**Time.** All internal calculations and stored instants use UTC with explicit
offsets. Conversion to Europe/Paris happens only for display. Event dates and
instants are stored in distinct formats.

Detailed component descriptions, data flows, formulas and invariants are in
[`documentation/`](documentation/).

## Scientific sources

The service consumes public or account-gated services and does not bundle their
data. The main sources are:

- **JPL DE421** (NAIF) for local ephemerides, through Skyfield.
- **JPL SBDB** for comet orbital elements and **JPL CNEOS** for close
  approaches, Scout and Fireball.
- **NOAA SWPC** for Kp forecasts, GOES X-rays, proton flux and solar wind.
- **NASA APOD** and the **NASA Exoplanet Archive**.
- **CelesTrak** for TLEs and **Space-Track** for re-entry predictions.
- **Launch Library 2** (The Space Devs) for launch schedules.
- **GraceDB** for gravitational-wave candidates, **IAU TNS/ATel** for
  transients, **IMO** for the shower calendar.
- **OpenStreetMap** tiles for optional transit maps.
- **Discord** for delivery.

Access to a service is not permission to redistribute its data. See
[`DATA_LICENSES.md`](DATA_LICENSES.md) for the status of each source and
[`documentation/`](documentation/) for provenance, assumptions and
uncertainties.

## Requirements

- Python 3.10–3.12. The private deployment runs 3.10.12 and development is
  validated on 3.12.10; Python 3.11 is expected to work but is not part of the
  validation matrix. Python 3.14 is not supported by the pinned NumPy version.
- 64 pinned runtime packages, installed from wheels.
- Network access for the modules that call external services. Modules whose
  credentials are absent report a configuration error and stay idle.
- A writable local directory for `config.yaml`, `.env`, the SQLite database and
  the DE421 ephemeris (about 17 MB, downloaded on first use).

## Installation

```bash
git clone https://github.com/example-org/sentinelle-space.git sentinelle-space
cd sentinelle-space

python -m venv .venv
# Linux/macOS
source .venv/bin/activate
# Windows (PowerShell)
# .venv\Scripts\Activate.ps1

python -m pip install --only-binary=:all: -r requirements.txt
```

Copy the example configuration and environment files:

```bash
cp config.example.yaml config.yaml
cp .env.example .env
```

`config.yaml` and `.env` are ignored by Git. The example observer sites
(`Site Alpha`, `Site Beta`) are **fictitious placeholders with European
coordinates used only as examples**. Replace their names, coordinates and radii
with your own before enabling modules that compute local circumstances.

Create the database and apply the 18 migrations once:

```bash
SENTINELLE_INIT_DB=1 python -m sentinelle.core.database
```

The opt-in is only needed for the first creation; it never overrides the
production guard that refuses to recreate a database that disappeared.

Set only the credentials you need in `.env`. Empty values disable the
corresponding integration; the service never falls back to a hard-coded secret.
The webhook variables are delivery destinations, not public identifiers.

Validate the configuration without sending anything:

```bash
python -m sentinelle.main --autocheck
```

## Configuration

`config.yaml` has the following sections:

| Section | Purpose |
| --- | --- |
| `lieux` | Observer sites: display name, latitude, longitude and radius. Two-site comparisons use the configured sites; the example declares two. |
| `seuils` | Alert thresholds: Kp, fast solar wind, lunar-distance limit, limiting magnitude and object count. |
| `paliers` | Reminder offsets for launches, eclipses/transits and meteors/comets. |
| `horaires` | Local times of recurring daily and weekly messages. |
| `rentrees_alertes` | Operational thresholds and lifecycle limits for re-entry reports. These are compatibility criteria, not physical constants. |
| `categories` | Per-domain enablement, labels, colours, emojis and filters. |
| `filtres` | Mission and launch filters. |
| `avatars` | Optional webhook avatar URLs. These are deployment-specific and are cleared in the public example. |
| `emojis_publics` | Optional custom emoji mentions for a public server. |
| `scheduler` | Cron rule and enablement for each module. |

Environment variables are documented by name in `.env.example`. They cover
scientific APIs, Discord webhook destinations, optional community identifiers
and an optional heartbeat URL. Never commit real values.

## Usage

```bash
# Run the persistent scheduler
python -m sentinelle.main

# Run one module once and exit
python -m sentinelle.main --once apod

# Build a report for a specific date without sending it
python -m sentinelle.main --once apod --date 2026-05-06 --dry-run

# Check that the test delivery mode is configured as expected
python -m sentinelle.main --mode-test
```

`--dry-run` builds the embeds, writes nothing to Discord and does not mark an
event as sent. It is the recommended way to inspect a module before enabling
its cron rule.

A module returns success when its cycle completed, even if there was nothing to
publish. An empty cycle is a normal outcome, not an error.

## Tests

Tests use temporary SQLite databases, fake webhook URLs and mocked network
calls. They never contact Discord or use a production database.

```bash
python -m pip install --only-binary=:all: -r requirements-dev.txt
pytest tests/test_p10b_fiabilite.py
pytest tests/test_cometes.py tests/test_eclipses.py
```

The repository deliberately avoids promising that every optional integration
can be exercised offline. Tests that require a live service, a private fixture
or a deployment script are excluded from the public export rather than weakened.
The public CI runs installation, byte-compilation, a secret scan and a focused
test subset. The full private suite is not part of the public quick start.

## Limitations

- **Single-node design.** SQLite and in-process scheduling target one host.
  There is no horizontal scaling, distributed lock or multi-tenant isolation.
- **Webhook delivery.** Discord webhooks are the supported output. There is no
  email, RSS or generic webhook adapter.
- **External dependencies.** A source outage, quota exhaustion or changed API
  schema can delay a module. Retries are bounded; the service reports the
  failure instead of inventing data.
- **Scientific scope.** Calculations are topocentric and use DE421. They are
  suitable for observation planning and public communication, not for
  operational navigation, collision avoidance or official ephemerides.
- **Re-entry and impact language.** Space-Track TIP positions are predictions at
  a reference altitude, not impact points. Scout candidates are preliminary.
  The messages state these limits; do not strip that wording.
- **Language.** Published messages are French.
- **Third-party rights.** The repository does not grant rights over external
  data, images, ephemerides or APIs. Some source terms remain to be verified;
  see `DATA_LICENSES.md`.
- **No legal clearance.** Licence statements describe the project's choices and
  the authors' understanding; they are not a legal opinion.

Known gaps and planned work are listed in [`documentation/`](documentation/).

## Contributing

The public contribution process is part of the publication lot. The rules it
will apply are:

1. Open an issue describing the problem, the observed behaviour and the source
   of the data involved.
2. Keep changes minimal and preserve the scientific guards documented in the
   code and in `documentation/`.
3. Add or update a focused test for every behavioural change. Do not weaken an
   assertion to make a test pass.
4. Use Conventional Commits in English and keep each commit atomic.
5. Never include a secret, a personal coordinate, a webhook URL, a production
   database or a private report in a contribution.

Security reports must not be filed as public issues. Use the private security
advisory channel of the hosting platform once it is available.

## Licences

- Original source code: **Apache License 2.0** (`LICENSE`, `NOTICE`).
- Original documentation: **Creative Commons Attribution 4.0 International**
  (CC BY 4.0).
- Third-party libraries: installed by the user, not vendored; each keeps its own
  licence. The declared set and its licences are listed in
  `documentation/dependencies.md`.
- Third-party data, ephemerides, catalogues, images and APIs: their own terms
  prevail. See `DATA_LICENSES.md`.

No third-party component is relicensed by this project. Attribution requirements
for external data must be honoured by anyone deploying the service.

## Citation

If you use this software or its documentation, cite the project as:

```text
The Sentinelle Spatiale contributors. Sentinelle Spatiale: space-weather,
orbital and astronomical event monitoring. 2026.
```

A machine-readable citation file and a permanent identifier will be added when
the public repository is published. Do not cite this pre-publication candidate
as a scientific reference for the underlying data sources; cite those sources
directly.
