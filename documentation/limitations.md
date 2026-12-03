# Limitations and status

This page lists the limitations that the code and the public candidate
actually have. It is deliberately conservative: a feature is described as
available only when it is present in the code, and a limitation is
described as fixed only when it has been verified.

## Publication status

This tree is a **pre-publication candidate**. It has its own independent
Git history and contains no private history, no production configuration
and no real community identifiers. Publication requires a separate review
and an explicit maintainer authorisation.

The candidate is not a release and does not promise a release date.

## Verified limitations

### Delivery

- Delivery is webhook-only. The bot does not read messages, does not
  require the message-content intent, and does not answer in real time.
- A webhook URL is a credential. A revoked webhook cannot edit its past
  messages; only the webhook that posted a message can modify it. A bot
  can delete such a message but not edit it.
- Delivery can be lost when Discord is unavailable for longer than the
  bounded retry window. The next cycle resumes; the lost message is not
  fabricated.
- There is no inbound port and no HTTP API. Liveness depends on an
  optional external dead-man's switch.

### Scientific scope

- No probability is computed for a re-entry, a fragmentation, a
  conjunction or a local aurora sighting.
- A luminous re-entry and its fragmentation are never predicted.
- SGP4 does not model manoeuvres, drag variations or atmospheric
  break-up. An element set older than the GP age threshold is refused.
- Local contacts are sampled (30 seconds for eclipses, 10 seconds for
  re-entry passes, 30 seconds for Mercury/Venus contacts). A shorter
  contact can be missed; a truncated window is flagged.
- Thresholds are editorial. They are not physical limits and not
  probabilities. Weather, light pollution and the instrument are not
  modelled.
- DE421 covers 1900–2050 and is downloaded at runtime. Computations
  outside that range are not supported.
- The observer altitude is the WGS84 ellipsoid surface, not the real site
  altitude.

### External services

- Public APIs can change, rate-limit or disappear without notice. The
  declared budgets are operational assumptions, not provider guarantees.
- A quota exhaustion (for example a translation quota) can delay a
  publication. The fallback is a localized message with a delay note, or
  the original-language message where documented.
- Space-Track is account-gated. No redistribution of its data is assumed.
- The redistribution terms of several runtime datasets still need a
  verified review; see `DATA_LICENSES.md` and
  [dependencies.md](dependencies.md).

### Tests and continuous integration

- The public test suite is a synthetic subset. It does not use a
  production database or a real webhook.
- Some tests are excluded because they depend on private operational
  scripts, a production database or personal observation coordinates.
  Their exclusion is documented and does not weaken the private suite.
- A complete run of the public suite is not part of the quick-start path
  and is not claimed as passed in this documentation.
- Six tests in `tests/test_aurores.py` are known to fail because they exercise
  live NOAA/network paths without a full mock. They are excluded from the
  targeted CI selection and listed here rather than hidden; they do not block
  the publication checks, but they are not evidence that every aurora path is
  correct.
- Continuous integration runs the targeted checks on GitHub Actions. A green
  run is not evidence that every optional integration works.

### Community layer

- The community layer is optional and disabled without configuration.
- XP, quests and seasons depend on real activity in a public server.
  Nothing is invented for existing members.
- The shop and badge experience is present in the database and in the
  code to the extent described in [community.md](community.md); it is not
  a finished storefront.
- Community data is local to the instance. There is no hosted service and
  no account migration tool.

### Operational

- A restart can lose the current in-flight cycle; the persisted cursors
  prevent duplicates, not the loss of one cycle.
- A backup smaller than 100 KB raises an alarm; a backup is not a
  guarantee that the database was consistent at a given instant beyond
  the SQLite backup API's guarantees.
- The service runs on a single small virtual machine in the reference
  deployment. Calculations are bounded and cached; a much larger
  catalogue would need a different design.

## Fixed and verified

These items were found, fixed and verified in the development repository:

- Visibility windows for comets were persisted as raw `datetime` objects
  and could not be serialized to JSON. They are now ISO 8601 UTC
  strings, and the persistence boundary serializes only JSON-compatible
  data. The fix was reproduced by a failing test before the correction.
- Duplicate reminders caused by two module instances holding separate
  locks. The locks now live in a shared module.
- Duplicate reminders caused by a cron and a one-shot wake-up running at
  the same instant. A per-module lock serializes them, and the database
  keys are the durable guard.
- The lunar age was derived from a linear fraction of the synodic month
  and could be wrong by many days. It is now measured from the previous
  new moon.
- A database emptied by an accidental global write could be silently
  recreated. The code now refuses to recreate a missing production
  database and refuses global destructive SQL on critical tables.
- A backup of an emptied database could be stored silently. A backup
  smaller than 100 KB now raises an alarm.

Each of these fixes is covered by targeted tests in the development
repository. The public documentation does not claim that the full private
suite passed.

## Out of scope

The following work is explicitly outside this candidate:

- new functional modules beyond those listed in
  [architecture.md](architecture.md);
- a probability model for re-entry visibility or fragmentation;
- a full contact engine for eclipses;
- a bidirectional automatic synchronization between the private and
  public repositories;
- a hosted community service or an account system;
- a redesign of the visual identity.

Listing an item here is not a commitment to implement it. The roadmap is
maintained in the private repository and is not a promise.

## Reporting a limitation

If you find a case where this documentation claims more than the code
does, treat the code as the reference and report the discrepancy
privately to the maintainers. See [security.md](security.md) for the
reporting channel.
