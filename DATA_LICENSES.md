# Third-party components and data sources

This file records what the repository contains and what it fetches at runtime.
It is a status register, not a legal opinion. An entry marked **to verify** has
not been cleared for redistribution.

## Original material

| Material | Licence | Notes |
| --- | --- | --- |
| Original source code | Apache-2.0 | See `LICENSE` and `NOTICE`. |
| Original documentation | CC BY 4.0 | Applies only to text written by the project contributors. |

No third-party code, image, catalogue or data file is relicensed by these
choices.

## Python dependencies

Dependencies are declared in `requirements.txt` and `requirements-dev.txt` and
installed by the user; they are not vendored in this repository. Each package
keeps its own licence. A complete licence report for the installed set is part
of the publication review (to verify).

## Data fetched at runtime

The table below distinguishes access to a service from permission to
redistribute its data. None of these datasets is bundled in this candidate.

| Source | Used for | Access / redistribution status |
| --- | --- | --- |
| JPL DE421 ephemeris (NAIF) | Local astronomical calculations | Downloaded at runtime into `data/ephemerides/`; redistribution terms to verify. |
| NASA APOD (science.nasa.gov / api.nasa.gov) | Astronomy picture of the day | API/feed access; images are not stored in the repository; NASA media guidelines and attribution to verify. |
| CelesTrak | Satellite TLEs | Runtime download; terms and attribution to verify. |
| Space-Track | Conjunction and re-entry data | Account-gated service; no redistribution assumed; terms to verify. |
| Launch Library 2 | Launch schedule | Runtime API access; terms to verify. |
| NOAA SWPC | Space-weather indices and alerts | Public data service; attribution and redistribution terms to verify. |
| USGS | Earthquake feeds | Public data service; terms to verify. |
| IAU TNS / ATel | Transient and supernova notices | Runtime access; citation and redistribution conditions to verify. |
| OpenStreetMap tiles | Optional transit maps | Fetched at runtime; OpenStreetMap attribution and ODbL terms apply; tiles are not bundled. |
| Discord | Delivery of reports to webhooks | Service terms apply; webhook URLs are secrets and are never committed. |

## Assets

The candidate intentionally contains no image, icon, font or audio asset.
If an asset is added later, its provenance, author, licence and attribution
must be recorded here before inclusion.

## Required actions before publication

1. Produce a complete installed-dependency licence report.
2. Verify the redistribution terms of every runtime dataset actually used.
3. Record attribution requirements in the public documentation.
4. Remove or replace any element whose rights cannot be established.
