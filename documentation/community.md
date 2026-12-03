# Community layer

The community layer is optional. It runs on a public Discord server and
uses only the author, the server and the timestamp of an interaction. It
never reads message content and never requires the message-content intent.

All community state lives in the local SQLite database, in tables separate
from the delivery tables. A community failure cannot damage the alert
delivery history.

## Levels and XP

`sentinelle/core/niveaux.py` defines 30 levels with an XP threshold per
level. XP comes from real activity:

| Action | XP |
| --- | --- |
| Eligible message | 2 |
| Interaction with the bot (command or button) | 5 |

A daily cap is persistent: it is recomputed from `xp_journal`, so a
restart does not refund 200 XP to a member.

- From 0 to 150 XP in a day, 100 % of the gain is credited.
- From 150 to 200 XP, 50 % is credited.
- Above 200 XP, nothing is credited.

Quest rewards can be exempted from the cap through an explicit flag.

A season can apply a multiplier between 1.0 and 5.0. The multiplier is
applied to the requested gain, and the ranking only reads credited
gains.

Level-up announcements are persistent: `annonces_niveaux` has a unique key
on `(environnement, user_id, niveau)`, so a level is announced once,
even after a restart or a retry. The table starts empty; no history is
invented for existing members.

Test mode uses separate counters and a `test` environment. Activity in
the test channel never pollutes the real ranking, and test data can be
reset.

## Quests

`quetes.py` manages weekly and monthly quests. Each period has one
active quest, selected deterministically from the ISO week or the month.
Admins can choose the next period's quest during the 24 hours before the
switch; the selection is stored in `quetes_selections`, opened during
that window and locked at the switch. Without a choice, a deterministic
fallback rotation applies.

Each period has a catalogue of three quests with distinct metrics:

| Difficulty | Weekly reward (XP, Éclats) | Monthly reward (XP, Éclats) |
| --- | --- | --- |
| Easy | 60, 10 | 160, 25 |
| Medium | 120, 18 | 320, 45 |
| Hard | 240, 30 | 600, 80 |

Every four ISO weeks, an extra "extreme" bonus is added: 400 XP and 60
Éclats. It is never imposed on staff; it does not appear in the
selection buttons.

Objectives are validated against bounds before a period starts, never
during it. A frozen catalogue whose objectives no longer respect the
bounds is recomputed before the next period. A Gemini failure falls back
to a diversified static catalogue.

Quest rewards are idempotent: `quetes_recompensees` has a unique
reference, so a restart cannot double a reward.

## Seasons

`saisons.py` manages one active season per environment, enforced by a
partial SQLite index. A season has a name, a theme, start and end dates,
a multiplier, a badge and reward tiers.

Default tiers are:

| Tier | Seasonal XP threshold | XP reward | Éclats |
| --- | --- | --- | --- |
| 1 | 100 | 20 | 10 |
| 2 | 300 | 40 | 25 |
| 3 | 600 | 75 | 50 |

Seasonal ranking only reads credited XP. Closing a season is idempotent:
`saison_recompenses` has a unique key on
`(saison, membre, palier, environnement)`, so a restart or a second call
cannot double a reward.

## Community events and badges

- `evenements`, `evenements_recompenses` and `evenements_roles` support
  community events, their rewards and their roles.
- `badges_catalogue` and `badges_membres` support badges, including a
  badge attached to a season.
- `boutique_achats` records purchases with Éclats. The community shop
  is present in the database; the public candidate does not claim a
  completed shop experience beyond what the code implements.
- `anecdote_notes` stores star reactions to community anecdotes, and
  `moyenne_note` computes an average. Notes are reset only through an
  explicit function.

## Public commands

The bot's slash commands are read-only from the Discord point of view.
They are registered only when `COMMANDES_PUBLIQUES` is enabled, so a
private instance does not expose them.

Public commands answer questions such as "when is the next launch",
"next events", "next eclipse", "next meteor shower", "next comet" and
"next near-Earth object". They read the local database; they do not call
an external API at request time.

Commands are throttled per user so that a member cannot flood the bot.
Staff-only commands check the member's roles and refuse politely.

A public command never creates an event, never sends a reminder and
never changes a subscription on its own.

## Subscriptions and roles

The bot can create subscription roles for public channels, and members
subscribe with persistent buttons. This uses no reaction intent and no
message reading.

The bot needs the **Manage Roles** permission, and its own role must be
above the roles it creates; otherwise Discord returns `403`. Native
onboarding and rule screening are handled by Discord itself.

## What the community layer never does

- It never reads message content.
- It never stores a token, a webhook URL or personal data beyond the
  identifiers needed for levels, rewards and moderation.
- It never invents XP, a reward, a level or a quest history.
- It never rewards the same level, quest or season tier twice.

## Enabling it

The community layer is configured in `config.yaml` and `.env` like the
rest of the project. It can be left disabled: the alert modules run
without it, and the database tables remain empty.
