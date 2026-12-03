# Sentinelle Spatiale

Sentinelle Spatiale is a Python service that watches space-weather, orbital,
launch and astronomical events and publishes structured reports to Discord
webhooks. It also provides optional community features (levels, quests,
subscriptions) and a local SQLite store.

> **Pre-publication candidate.** This tree is a controlled export, not a
> released project. The scientific documentation, complete configuration
> reference, contribution guide and third-party licence audit are completed in
> the next publication lot. Do not treat this README as a scientific reference.

## Repository layout

| Path | Purpose |
| --- | --- |
| `sentinelle/` | Application code: core services, scientific modules, Discord delivery and local database. |
| `tests/` | Synthetic test suite. Tests never use a production database or real webhooks. |
| `config.example.yaml` | Example configuration with **fictitious** observer sites. |
| `.env.example` | Names of supported environment variables; no secret values. |
| `DATA_LICENSES.md` | Status of third-party components and data sources. |
| `NOTICE` | Copyright and licence notice for original material. |

## Requirements

- Python 3.12
- A C toolchain is not required for the default installation.
- Network access is needed only for modules that call external services.

## Quick start

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt

cp config.example.yaml config.yaml
cp .env.example .env
# Edit config.yaml and .env. Leave secrets empty to disable optional modules.

python -m sentinelle.main --help
```

`config.yaml` and `.env` are ignored by Git. The example observer sites are
fictitious: replace their names and coordinates with your own. A module that
needs an unavailable credential reports the missing configuration instead of
using a hard-coded value.

## Tests

The suite uses temporary SQLite databases and mocked network calls where
needed. Run a focused file while developing:

```bash
pytest tests/test_p10b_fiabilite.py
```

The complete suite is intentionally not part of the quick-start path: some
tests cover optional integrations and can require local fixtures. See the test
docstrings for their assumptions.

## Data sources and licences

Original source code is licensed under Apache-2.0. Original documentation is
licensed under CC BY 4.0. Third-party libraries, ephemerides, catalogues,
images and APIs keep their own terms; `DATA_LICENSES.md` records what is
bundled, what is fetched at runtime and what still needs verification. No
third-party asset is relicensed by this project.

## Security

Never commit a real webhook URL, bot token, API key, SSH key or production
database. Use `.env` for local secrets and keep it out of version control.
Security reports should be sent privately to the maintainers once a public
contact channel is published.

## Status

This candidate targets an independent public Git history. It contains no
private history, no production configuration and no real community
identifiers. Publication requires a separate review and explicit maintainer
authorisation.
