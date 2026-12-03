# Data model

Sentinelle Spatiale stores its state in a single SQLite database. The
database is local to the instance; there is no external database server.

## Location and safety guards

- The production database is `sentinelle.db` at the project root.
- A disposable database used by tests is `data/sentinelle.db`. The test
  suite must never point at the production file.
- `get_connection` refuses to open a production database that has
  disappeared: recreating it silently would start from an empty file.
  Restoring from a backup is the documented recovery path.
- A connection wrapper refuses `DROP TABLE` on the critical tables, and
  refuses `DELETE` or `UPDATE` without a `WHERE` clause on them. The
  critical tables are `events`, `source_state`, `posted_messages` and
  `alert_schedule`.
- Every SQLite error increments a consecutive-error counter. Three
  consecutive errors raise one alarm in `#logs`, with at most one alarm
  per 15 minutes. A successful query resets the counter.

These guards make an accidental global wipe structurally impossible, not
just discouraged.

## Migrations

- Migrations are plain SQL files in
  `sentinelle/core/migrations/`, named `NNN_description.sql` and applied
  in filename order.
- The list currently contains 18 migrations, from `001_init.sql` to
  `018_fiabilite_communautaire.sql`.
- Applied migrations are recorded in `schema_migrations(nom, date_application)`.
  A migration already recorded is never replayed.
- Each file is executed, then its name is inserted and the transaction is
  committed. A failed migration raises and must be fixed, not skipped.
- Migrations are additive: columns, indexes and tables. They are applied
  when the application initialises its database, and can also be applied
  manually with `python -m sentinelle.core.database`.

The schema currently contains 31 application tables, plus the internal
`schema_migrations` table. The application table list is:

```
events, alert_schedule, posted_messages, source_state,
apod_history, anecdote_notes, apod_media,
membres_niveaux, membres_niveaux_hebdo, xp_journal,
quiz_reponses, quetes_recompensees, boutique_achats,
saisons, saison_paliers, badges_catalogue, badges_membres,
saison_recompenses,
evenements, evenements_recompenses, evenements_roles,
quetes_selections, anecdote_images,
quiz_questions, quiz_etats, quiz_sessions,
quetes_catalogues, saisons_catalogues, saisons_selections,
annonces_niveaux, journal_suppressions
```

## Core delivery tables

### `events`

One row per normalised event. Columns include `id`, `categorie`,
`sous_categorie`, `titre`, `description`, `date_evenement` (ISO 8601 UTC
or `NULL` when the date is unknown), `statut` (`a_venir`, `reporte`,
`termine`, `annule`), `donnees_brutes` (JSON as received), `source`,
`external_id`, `date_creation` and `date_maj`.

Deduplication is enforced by a unique index on `(source, external_id)`.
A module re-reading the same source record cannot create a second event.
An event whose date is updated keeps the same row, so reminder levels and
posted messages remain attached to it.

### `alert_schedule`

One row per reminder level of an event: `palier` (for example `7j`,
`1j`, `T-15min`), `date_prevue_envoi` (ISO 8601 UTC), `envoye`,
`date_envoi_reel`. A unique index on `(event_id, palier)` prevents a
level from being scheduled twice.

The `envoye` flag and the actual send time are the durable record used
by the supervisor and by the reminder catch-up logic. A reminder that was
due while the service was down can be replayed once, and a duplicate is
blocked by the unique index rather than by an in-memory flag.

### `posted_messages`

One row per delivered Discord message: `event_id`, `palier`,
`message_id_discord`, `webhook_utilise`, `date_envoi`. This is what makes
later edits possible without re-posting, and what proves a delivery
actually happened.

Delivery guards are also persisted in `source_state`, so that a restart
cannot reopen an automatic replay after an uncertain delivery.

### `source_state`

A key/value store per module: `module`, `dernier_id_traite`,
`derniere_execution`, `donnees_etat` (free JSON). It holds module
cursors, the delivery guards, the supervisor state (`_supervision`) and
the retry bookkeeping. A module restarts from its persisted cursor
instead of reprocessing its whole source.

## Community tables

The community layer uses separate tables so that a moderation or a
community failure cannot damage the delivery history:

- `membres_niveaux`, `membres_niveaux_hebdo`, `xp_journal` for XP,
  levels and weekly aggregates.
- `quiz_reponses`, `quiz_questions`, `quiz_etats`, `quiz_sessions` for
  the quiz bank and answers.
- `quetes_recompensees`, `quetes_selections`, `quetes_catalogues` for
  quests, selections and rewards.
- `saisons`, `saison_paliers`, `saison_recompenses`,
  `saisons_catalogues`, `saisons_selections` for seasons.
- `badges_catalogue`, `badges_membres`, `boutique_achats` for badges
  and purchases.
- `evenements`, `evenements_recompenses`, `evenements_roles` for
  community events.
- `anecdote_notes`, `anecdote_images`, `apod_history`, `apod_media` for
  community content attached to APOD and anecdotes.
- `annonces_niveaux` for persistent level-up announcements. Its unique
  key is `(environnement, user_id, niveau)`; a level is announced once,
  even across a restart or a retry.
- `journal_suppressions` for a minimal moderation trail: message and
  channel identifiers, type, period, origin, reason, result and dates.
  It stores no message content and no token.

Rewards are idempotent: a season reward has a unique key on
`(saison, membre, palier, environnement)`, and every credited XP entry
has a unique reference. Re-running a closure cannot double a reward.

## Continuity and deduplication

Three layers protect continuity:

1. **Unique keys** in the database (`events` source/external id,
   `alert_schedule` event/level, `annonces_niveaux` environment/member/
   level, season rewards).
2. **Persisted guards** in `source_state` (delivery reservations,
   uncertain-delivery windows, supervisor and retry state).
3. **Per-module locks** in `sentinelle/core/verrous_cycle.py`, so that a
   cron cycle and a one-shot wake-up cannot run the same module at the
   same time.

The priority is explicit: missing one cycle is acceptable, posting a
duplicate or a false alert is not.

## Backups and retention

- An offline backup uses SQLite's backup API, which is safe while the
  service is writing.
- Default retention is 14 days, in the `backups/` directory of the
  instance.
- A backup smaller than 100 KB triggers a red alarm in `#logs`: a healthy
  database is about 1 MB, and a tiny archive is almost certainly an
  emptied database.
- A missing database at backup time triggers a red alarm and creates no
  backup, rather than producing an empty one.
- Archives contain community data and are protected with restrictive
  permissions. They are never committed and never exported.

Restoration is documented in [operations.md](operations.md).
