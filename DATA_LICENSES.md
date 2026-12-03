# Third-party components and data sources

This register records what the repository contains, what it fetches at runtime
and which rights are established. It is a **status document, not a legal
opinion** and not a clearance to redistribute any third-party element. An entry
marked **to verify** has not been cleared.

Three different questions are kept separate:

- **Access**: can the service reach the source and use the results locally?
- **Use**: may a deployment publish derived messages that quote or summarize
  the data?
- **Redistribution**: may the raw data, files or images be redistributed or
  bundled by this project?

A service that allows access does not automatically allow redistribution.

## Original material

| Material | Licence | Notes |
| --- | --- | --- |
| Original source code | Apache-2.0 | See `LICENSE` and `NOTICE`. Applies only to code written by the project contributors. |
| Original documentation | CC BY 4.0 | Applies only to text written by the project contributors. Attribution: "The Sentinelle Spatiale contributors". |

No third-party code, image, catalogue, ephemeris or data file is relicensed by
these choices.

## Python dependencies

Dependencies are declared in `requirements.txt` (64 runtime packages) and
`requirements-dev.txt` (6 additional test tools). They are installed by the
user from package indexes; **none is vendored** in this repository. Each
package keeps its own licence and attribution requirements.

`documentation/dependencies.md` lists the declared packages with the licence
metadata of a local installation. It is a metadata inventory: the licence text
shipped with each package prevails, and the report must be regenerated from the
exact pinned set before a release. No dependency licence has been reviewed by
counsel.

## Data fetched at runtime

None of these datasets is bundled in this repository. The table describes the
current understanding of each service; terms can change and must be rechecked
before a release.

| Source | Used for | Access | Redistribution status |
| --- | --- | --- | --- |
| JPL DE421 ephemeris (NAIF) | Local topocentric calculations through Skyfield | Downloaded at runtime into `data/ephemerides/` (about 17 MB); not committed | **To verify.** Do not bundle the ephemeris in a release without checking NAIF terms and attribution. |
| JPL SBDB and CNEOS APIs (close approaches, Scout, Fireball) | Comets, near-Earth objects, impact candidates | Public JSON APIs | **To verify.** Derived messages may quote values with attribution; raw catalogue redistribution is not assumed. |
| NASA APOD (api.nasa.gov / science.nasa.gov) | Astronomy picture of the day | API and feed access; optional API key | **To verify.** Images are not stored in the repository. NASA media guidelines, third-party credits and endorsement rules apply. |
| NASA Exoplanet Archive (TAP) | Exoplanet records | Public API | **To verify.** Attribution and redistribution terms must be checked. |
| CelesTrak | Satellite TLEs | Runtime download | **To verify.** TLE data is fetched, not bundled; attribution and redistribution terms apply. |
| Space-Track | Conjunction and re-entry predictions (TIP) | Account-gated service | **To verify.** No redistribution is assumed. Credentials are user-supplied secrets. |
| Launch Library 2 (The Space Devs) | Launch schedule | Runtime API access | **To verify.** Attribution and rate conditions apply. |
| NOAA SWPC | Kp, X-ray, proton and solar-wind products | Public data service | **To verify.** Public access does not by itself grant redistribution rights. |
| GraceDB (LIGO/Virgo/KAGRA) | Gravitational-wave candidates | Public API | **To verify.** Event notices and derived values have their own citation policy. |
| IAU TNS and ATel | Transient and supernova notices | Runtime access, optional TNS key | **To verify.** Citation and redistribution conditions apply. |
| IMO meteor shower calendar | Shower dates and ZHR | Built-in table transcribed from public IMO material | **To verify.** The table is bundled as factual data; check IMO attribution requirements before release. |
| OpenStreetMap | Optional transit map tiles | Fetched at runtime | **ODbL and attribution apply.** Tiles are not bundled. Any map display must credit OpenStreetMap and its contributors. |
| Discord | Delivery of reports to webhooks | Service terms | Webhook URLs are secrets and are never committed. Message content remains the deployer's responsibility. |

## Assets

This candidate intentionally contains **no image, icon, font, audio or map
asset**. If an asset is added later, its author, provenance, licence,
attribution and redistribution status must be recorded here **before** it is
included. An asset whose rights are not established must not be exported.

## Required actions before publication

1. Regenerate the dependency report from the exact pinned versions and confirm
   every declared licence against the package's own licence file.
2. Recheck the terms of each runtime data source actually used, and record the
   attribution required in the public documentation and in generated messages.
3. Keep JPL, NASA, NOAA, CelesTrak, Space-Track, IMO and OpenStreetMap credits
   visible wherever their data or tiles are shown.
4. Remove or replace any element whose rights cannot be established.
5. Do not describe this register as a legal validation. A qualified review, if
   required, is a separate decision.
