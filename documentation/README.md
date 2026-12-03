# Sentinelle Spatiale — public documentation

Sentinelle Spatiale is a passive Python service that watches public
scientific sources (space weather, launches, orbital objects, transient
events, eclipse and meteor calendars) and publishes structured reports to
Discord through webhooks. It also ships an optional community layer
(levels, quests, seasons) and a local SQLite store.

This directory is the **public** documentation set: it is maintained in the
private development repository and exported, together with the code, into
the independent public candidate. Everything here is meant to be read by
someone who self-hosts the project.

> **Status.** This tree is a pre-publication candidate, not a released
> project. The features described here are the ones present in the code at
> the time of the export. Anything that is designed but not implemented is
> listed in [limitations.md](limitations.md) and never presented as
> available.

## What is public and what is not

| Material | Visibility |
| --- | --- |
| Application code (`sentinelle/`) | Public (Apache-2.0) |
| Synthetic tests (`tests/`) | Public (Apache-2.0) |
| This documentation set | Public (CC BY 4.0) |
| `config.example.yaml`, `.env.example` | Public examples with fictitious sites |
| Internal reports, audits and operational runbooks | Private, never exported |
| Production configuration, backups, databases | Private, never exported |
| Personal observer coordinates, webhook URLs, tokens | Never committed and never exported |

The export is fail-closed: a tracked file that is not classified by the
export policy blocks the build. See [security.md](security.md).

## Documentation map

| Document | Contents |
| --- | --- |
| [architecture.md](architecture.md) | Entry points, scheduler, module registry, delivery path, data flow, dependency direction. |
| [scientific-methods.md](scientific-methods.md) | Astronomical methods, formulas, units, thresholds, assumptions, sources and uncertainties. |
| [data-model.md](data-model.md) | SQLite schema, migrations, tables, deduplication and continuity guards. |
| [operations.md](operations.md) | Cron cycles, retries, API budgets, supervision, logging, health and backups. |
| [community.md](community.md) | Levels, XP caps, quests, seasons, selections and public commands. |
| [installation.md](installation.md) | Reproducible installation, configuration, database initialisation, CLI and troubleshooting. |
| [security.md](security.md) | Secret handling, webhook credentials, least privilege, reporting. |
| [limitations.md](limitations.md) | Verified limitations, scientific uncertainties, API constraints and status. |
| [dependencies.md](dependencies.md) | Direct dependencies and their licences, and the status of runtime data sources. |

## Conventions used throughout

- All computations are performed in **UTC**. Conversion to
  `Europe/Paris` happens only when a message is rendered.
- Dates and instants are serialised as ISO 8601 strings with an explicit
  offset (`+00:00` for UTC). Stored instants are never naive datetimes.
- A "threshold" in this project is an **editorial** criterion used to
  decide whether something is worth publishing. It is not a physical
  limit and not a probability. This distinction is repeated in every
  scientific document on purpose.
- No module reads message content: delivery is webhook-only, and the
  optional community layer uses only the author, the server and the
  timestamp of an interaction.

## Licence

Original source code is licensed under Apache-2.0 (`LICENSE`, `NOTICE`).
Original documentation is licensed under CC BY 4.0. Third-party libraries,
ephemerides, catalogues, images and APIs keep their own terms; see
[dependencies.md](dependencies.md) and `DATA_LICENSES.md`.

## Getting started

See [installation.md](installation.md). The short version is: create a
virtual environment, install the pinned requirements, copy the example
configuration, fill only the integrations you use, then run
`python -m sentinelle.main --autocheck` before starting the scheduler.
