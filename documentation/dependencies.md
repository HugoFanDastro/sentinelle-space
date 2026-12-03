# Dependency licences

This report lists the packages declared in `requirements.txt` (64 runtime
packages) and `requirements-dev.txt` (6 additional development tools). It
was produced on 2026-12-03 from the installed package metadata of a local
virtual environment (`.venv`), without network access. It is a metadata
inventory, not a legal opinion and not a clearance to redistribute.

Licence values come from the `License-Expression` metadata field when the
package provides one, and from its `License` field otherwise. Free-text values
are normalized to their SPDX identifier where that identifier is unambiguous
(for example `Apache 2.0` becomes `Apache-2.0`). Each package
also ships its own licence text in its distribution; that text prevails over
this summary. Components under multiple licences are marked with `OR` or
`AND`: the maintainers must choose and honour the applicable terms when
they distribute a build.

## Declared packages

| Package | Declared version | Licence (metadata) | Scope |
| --- | --- | --- | --- |
| `aiohappyeyeballs` | `2.7.1` | PSF-2.0 | runtime |
| `aiohttp` | `3.14.3` | Apache-2.0 AND MIT | runtime |
| `aiosignal` | `1.4.0` | Apache-2.0 | runtime |
| `annotated-types` | `0.8.0` | MIT | runtime |
| `anyio` | `4.15.1` | MIT | runtime |
| `APScheduler` | `3.11.3` | MIT | runtime |
| `async-timeout` | `5.0.1` | Apache-2.0 | runtime |
| `attrs` | `26.1.0` | MIT | runtime |
| `certifi` | `2026.7.22` | MPL-2.0 | runtime |
| `cffi` | `2.1.1` | MIT-0 | runtime |
| `charset-normalizer` | `3.5.1` | MIT | runtime |
| `croniter` | `6.2.4` | MIT | dev |
| `cryptography` | `50.0.1` | Apache-2.0 OR BSD-3-Clause | runtime |
| `discord.py` | `2.7.1` | MIT | runtime |
| `distro` | `1.9.0` | Apache-2.0 | runtime |
| `exceptiongroup` | `1.3.1` | not declared in metadata (verify) | runtime |
| `frozenlist` | `1.8.0` | Apache-2.0 | runtime |
| `google-ai-generativelanguage` | `0.6.15` | Apache-2.0 | runtime |
| `google-api-core` | `2.25.2` | Apache-2.0 | runtime |
| `google-auth` | `2.58.1` | Apache-2.0 | runtime |
| `google-auth-httplib2` | `0.4.2` | Apache-2.0 | runtime |
| `google-genai` | `2.25.0` | Apache-2.0 | runtime |
| `googleapis-common-protos` | `1.75.0` | Apache-2.0 | runtime |
| `greenlet` | `3.5.6` | MIT AND PSF-2.0 | runtime |
| `grpcio` | `1.84.0` | Apache-2.0 | runtime |
| `grpcio-status` | `1.71.2` | Apache-2.0 | runtime |
| `h11` | `0.16.0` | MIT | runtime |
| `httpcore` | `1.0.9` | BSD-3-Clause | runtime |
| `httplib2` | `0.32.0` | MIT | runtime |
| `httpx` | `0.28.1` | BSD-3-Clause | runtime |
| `idna` | `3.20` | BSD-3-Clause | runtime |
| `iniconfig` | `2.3.0` | MIT | dev |
| `jplephem` | `2.24` | MIT | runtime |
| `multidict` | `6.9.1` | Apache-2.0 | runtime |
| `numpy` | `2.2.6` | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 | runtime |
| `packaging` | `26.3` | Apache-2.0 OR BSD-2-Clause | runtime |
| `Pillow` | `12.3.0` | MIT-CMU | runtime |
| `pluggy` | `1.6.0` | MIT | dev |
| `propcache` | `0.5.4` | Apache-2.0 | runtime |
| `proto-plus` | `1.28.2` | Apache-2.0 | runtime |
| `protobuf` | `5.29.6` | BSD-3-Clause | runtime |
| `pyasn1` | `0.6.4` | BSD-2-Clause | runtime |
| `pyasn1_modules` | `0.4.2` | BSD | runtime |
| `pycparser` | `3.0` | BSD-3-Clause | runtime |
| `pydantic` | `2.13.5` | MIT | runtime |
| `pydantic_core` | `2.46.5` | MIT | runtime |
| `Pygments` | `2.21.0` | BSD-2-Clause | dev |
| `pyparsing` | `3.3.3` | MIT | runtime |
| `pytest` | `9.1.1` | MIT | dev |
| `python-dateutil` | `2.9.0.post0` | BSD-3-Clause OR Apache-2.0 | runtime |
| `python-dotenv` | `1.2.3` | BSD-3-Clause | runtime |
| `pytz` | `2026.4` | MIT | runtime |
| `PyYAML` | `6.0.3` | MIT | runtime |
| `requests` | `2.34.2` | Apache-2.0 | runtime |
| `sgp4` | `2.24` | MIT | runtime |
| `six` | `1.17.0` | MIT | runtime |
| `skyfield` | `1.55` | MIT | runtime |
| `sniffio` | `1.3.1` | MIT OR Apache-2.0 | runtime |
| `SQLAlchemy` | `2.0.54` | MIT | runtime |
| `tenacity` | `9.1.4` | Apache-2.0 | runtime |
| `tomli` | `2.4.1` | MIT | dev |
| `tqdm` | `4.70.1` | MPL-2.0 AND MIT | runtime |
| `typing-inspection` | `0.4.4` | MIT | runtime |
| `typing_extensions` | `4.16.0` | PSF-2.0 | runtime |
| `tzdata` | `2026.4` | Apache-2.0 | runtime |
| `tzlocal` | `5.4.4` | MIT | runtime |
| `uritemplate` | `4.2.0` | BSD 3-Clause OR Apache-2.0 | runtime |
| `urllib3` | `2.8.0` | MIT | runtime |
| `websockets` | `16.1.1` | BSD-3-Clause | runtime |
| `yarl` | `1.25.1` | Apache-2.0 | runtime |

## Notes

- The 64 runtime pins are the single source of truth in `requirements.txt`.
  `requirements-dev.txt` includes that file and adds six test tools.
- Licences marked `OR` are alternatives; `AND` means several licences apply
  simultaneously. For `cryptography` (Apache-2.0 OR BSD-3-Clause) and
  `python-dateutil` (dual licence), the distributed build must state which
  terms it relies on.
- `tqdm` is MPL-2.0 AND MIT; `greenlet` is MIT AND PSF-2.0. Weak-copyleft
  obligations such as MPL-2.0 apply to modified files of that component, not
  to the project as a whole.
- `exceptiongroup` 1.3.1 declares no licence in its installed metadata. Its
  upstream project is widely documented as MIT, but that was not verified from
  the distribution in this lot: treat it as **to verify** before a release.
- `cffi` is MIT-0, which requires no attribution notice. This does not remove
  the need to keep the package metadata intact.
- The local environment used for this report had NumPy 2.5.3 installed while
  `requirements.txt` pins 2.2.6. The licence value above reflects the
  installed metadata; NumPy 2.2.6 is distributed under BSD-3-Clause. A final
  report must be regenerated from the exact pinned set.
- Licence values were not independently verified against the upstream licence
  files in this lot. Any package whose metadata is missing or contradictory
  must be checked before a release, and its licence text and attribution
  requirements recorded.
- No dependency is vendored in this repository. No third-party licence is
  relicensed by the project.

## Relationship to the data sources

The packages above provide algorithms and clients. The scientific data they
fetch (ephemerides, catalogues, images, APIs) is governed separately; see
`DATA_LICENSES.md` and the public documentation for the access and
redistribution status of each source.
