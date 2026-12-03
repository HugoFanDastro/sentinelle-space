# Installation

This guide installs a self-hosted instance from the public candidate. It
uses only public files and fictitious example sites. Never paste a real
webhook URL, token or API key into a file that is tracked by Git.

## Requirements

- Python 3.10 is the production runtime validated for this project;
  Python 3.12 is the validated development and test runtime. Other
  versions are not claimed as supported.
- No C toolchain is required for the default installation: the pinned
  requirements have binary wheels for the validated versions.
- Network access is needed only by modules that call an external service.
  A module with a missing credential reports the missing configuration
  instead of using a hard-coded value.
- Disk space for the virtual environment, the local database and the
  DE421 ephemeris (about 17 MB, downloaded on first use).

## Create the environment

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# Linux/macOS: source .venv/bin/activate

python -m pip install --upgrade pip
python -m pip install --only-binary=:all: -r requirements.txt
```

`requirements.txt` is the pinned runtime lock (64 packages).
`requirements-dev.txt` adds the test tools and includes the runtime lock;
install it only if you intend to run the tests.

## Configure

```bash
cp config.example.yaml config.yaml
cp .env.example .env
```

- `config.example.yaml` contains **fictitious** observer sites. Replace
  the names, latitudes and longitudes with your own. Keep two sites if
  you want the same behaviour as the reference instance.
- `.env` lists the supported variables. Fill only the integrations you
  use: an empty value disables the corresponding module or delivery.
- `config.yaml` and `.env` are ignored by Git. Keep them that way.

The `lieux` keys are internal identifiers used by the code. Changing a
key changes the identifiers stored in the database; renaming a site label
does not.

## Initialise the database

The database is created and migrated when the application starts. On a
**first installation**, the production-safety guard refuses to create the
root `sentinelle.db` silently, so ask for it explicitly once:

```bash
SENTINELLE_INIT_DB=1 python -m sentinelle.core.database
```

Windows PowerShell:

```powershell
$env:SENTINELLE_INIT_DB=1; python -m sentinelle.core.database; Remove-Item Env:SENTINELLE_INIT_DB
```

The variable is a one-shot opt-in; do not leave it set on a production
instance. Once the file exists, later starts apply pending migrations
normally.

The database file is `sentinelle.db` at the project root. Tests use a
disposable `data/sentinelle.db`; never point a test run at the
production file.

If the production database is missing, the application refuses to
recreate it silently. Restore a backup instead; see
[operations.md](operations.md).

## Check the configuration

```bash
python -m sentinelle.main --autocheck
```

The autocheck verifies the configuration file, the observer sites, the
scheduler entries and the required environment. It exits with a non-zero
status when the configuration is unusable.

```bash
python -m sentinelle.main --mode-test
```

This only reports whether test mode is configured. It does not start the
scheduler.

## Run one module

```bash
# Build the payloads without sending or marking anything
python -m sentinelle.main --once aurores --dry-run

# Run one module once
python -m sentinelle.main --once meteores
```

`--dry-run` still fetches the source data: it suppresses the Discord
delivery and the database marks, not the network call. A module whose API
is unavailable reports the failure; it does not produce a fake payload.

## Run the scheduler

```bash
python -m sentinelle.main
```

The scheduler starts the autocheck, seeds a default season and event when
the community database is empty, registers the enabled modules and runs
until it is stopped. A process manager should restart it if it exits.

## Tests

Run a focused file while developing:

```bash
pytest tests/test_p10b_fiabilite.py
```

The complete suite is intentionally not part of the quick-start path:
some tests cover optional integrations and need local fixtures. The
public test suite never uses a production database or a real webhook.

## Offline demo

A complete offline run is not possible: every module either fetches a
source API or needs the DE421 ephemeris once. The rendering layer can be
exercised without network, database or webhook:

```bash
python - <<'PY'
from sentinelle.core.embed_templates import comet_embed

payload = comet_embed(
    comet_name="C/2026 Demo",
    magnitude="8.1",
    altitude="Site Alpha 34 deg",
    visibility_period="21:00-23:00",
).to_dict()
print(payload["title"])
PY
```

This builds a real embed payload from fixed values; it proves that the
rendering stack imports and runs on the installed environment. It never
contacts Discord.

Local astronomical calculations need DE421 once; after it is present,
modules that only use local calculations do not need the network. Modules
that fetch a source API still need that API, even in `--dry-run`.

## Troubleshooting

| Symptom | Likely cause | Action |
| --- | --- | --- |
| `config.yaml introuvable` | Example not copied. | Copy `config.example.yaml` to `config.yaml`. |
| `aucune section 'lieux'` | Sites missing or misindented. | Add at least one site under `lieux`. |
| DE421 download fails | No network on first run. | Allow one download into `data/ephemerides/`, then retry. |
| Webhook `401`/`404` | Webhook revoked or wrong URL. | Create a new webhook and update `.env`. |
| Webhook `429` | Discord rate limit. | The sender waits for a bounded `Retry-After`; the next cycle resumes. |
| `database is locked` | Another writer holds the file. | Check for a second process on the same database. |
| `ALARME : la base ... N'EXISTE PLUS` | Production database missing, or first install without the opt-in. | Restore from `backups/`; on a genuine first install use `SENTINELLE_INIT_DB=1 python -m sentinelle.core.database`. |
| No message posted | Nothing new, calm sky, duplicate guard or explicit failure. | Run `--once <module> --dry-run` and read the logs. |
| Module ignored at startup | Enabled but not implemented. | Check the module name in the log; remove or implement it. |
| `MODE TEST ACTIF` in logs | `MODE_TEST=1` is set. | Set `MODE_TEST=0` and restart for normal delivery. |

## Uninstall

Stop the service, remove the virtual environment, and keep `config.yaml`,
`.env` and `sentinelle.db` if you want to reinstall later. Remove the
database only after taking a backup.
