# Scientific methods

This document describes the calculations and editorial criteria that the
public code actually implements. It is a reference for readers and for
maintainers, not a scientific publication. Where the code relies on a
library, the library's model and horizon are stated. Where a number is an
editorial choice, it is named as such.

Two conventions first:

- **All computations are done in UTC.** `Europe/Paris` is used only to
  render times for readers (`sentinelle/core/skyfield_engine.py`,
  `formater_heure_paris`).
- **A threshold is an editorial criterion, not a physical limit and not a
  probability.** A value below a threshold can still be physically
  observable; a value above it can still be unobservable in practice
  because of weather, light pollution or instrument.

## Ephemerides and frames

- Local astronomical computations use the JPL DE421 ephemeris through
  Skyfield (`sentinelle/core/skyfield_engine.py`). DE421 covers 1900–2050
  and is downloaded at runtime into `data/ephemerides/`; it is not stored
  in the repository.
- Observers are topocentric positions on the WGS84 ellipsoid, built from
  the `lieux` section of `config.yaml` (`get_lieu`). The observer altitude
  is the ellipsoid surface, not the site's real altitude.
- Apparent positions (`apparent()`) include light-time and aberration as
  implemented by Skyfield. The project does not add its own corrections.
- Keplerian propagation for comets uses the elements returned by the JPL
  Small-Body Database (`sentinelle/modules/cometes/cometes_service.py`).
  Elliptic orbits are solved with Newton's method on Kepler's equation;
  hyperbolic orbits use the hyperbolic form.
- Satellite propagation uses SGP4 with public TLEs
  (`sentinelle/modules/transits/transits_service.py`,
  `sentinelle/modules/rentrees/visibilite.py`). SGP4 is a simplified
  analytical model: it does not model manoeuvres, atmospheric drag
  variations, fragmentation or re-entry aerodynamics.

## Rise, set and lunar phase

`lever_coucher(corps, lieu_key, jour)` uses Skyfield's almanac functions
for the Sun and the Moon over one UTC day. The returned times are Paris
local times, or `—` when the body does not rise or set that day.

Lunar phase (`phase_lunaire`):

- The phase angle is the apparent ecliptic elongation between the Moon and
  the Sun as seen from the Earth's centre.
- Illumination is `(1 − cos(elongation)) / 2 × 100`, in percent.
- Phase names are assigned by fixed fractions of the elongation:
  new moon below 0.03 or above 0.97, first quarter between 0.22 and 0.28,
  full moon between 0.47 and 0.53, and so on. These are naming bands,
  not physical instants.
- The lunar age is the time since the previous new moon, found by scanning
  the almanac backwards over 35 days. The synodic month varies between
  about 29.18 and 29.93 days, so `fraction × 29.53` is not used as an age.

## Meteor showers

The shower calendar is the IMO list of major showers
(`sentinelle/modules/meteores/meteores_service.py`): radiant
right ascension and declination, parent body, activity window and a base
ZHR.

- The peak date is anchored at 02:00 UTC on the calendar date. This is a
  **technical anchor**, not the predicted maximum: the real maximum varies
  by several hours, and the published card says so.
- A shower is announced when its base ZHR is at least 5, with exceptions
  documented for showers whose ZHR is low but variable (Draconids,
  Taurids).
- The radiant altitude is computed topocentrically for the configured
  observer. The "optimal window" requires a radiant at or above 30° and a
  Sun at or below −12° (nautical night).
- Lunar interference is classified from the lunar illumination at the peak:
  below 10 % is ideal, then low, medium, high and very high.

## Comets

Comets are fetched from the JPL Small-Body Database query API
(`fetch_catalogue`). The predicted magnitude uses the standard cometary
formula

```
m = M1 + 5 · log10(Δ) + K1 · log10(r)
```

where `Δ` is the geocentric distance in au, `r` the heliocentric distance
in au, and `M1`/`K1` the SBDB magnitude parameters. When `K1` is missing,
a fallback slope of 4.5 is used and explicitly labelled as an assumption
in the card; it is never presented as a measured value.

Orbital freshness is checked from `last_obs`: elements older than three
years are treated as a lost comet, and the position is not published as a
real prediction.

Local visibility (`fenetres_visibilite`) samples 24 hours in 10-minute
steps for each configured site and classifies each sample:

| Condition | Comet altitude | Sun altitude |
| --- | --- | --- |
| Favorable at night | ≥ 20° | ≤ −18° |
| Favorable at twilight | ≥ 20° | ≤ −12° |
| Marginal | ≥ 10° | ≤ −12° |
| Marginal | ≥ 20° | between −12° and −6° |
| No window | otherwise | otherwise |

Contiguous samples form windows. A window that touches the edge of the
24-hour horizon is flagged as truncated. These values are editorial
criteria for observation advice, not physical limits: a comet can remain
observable outside them depending on its actual brightness, the
instrument and the site.

Publication thresholds: magnitude 15 for an "observable comet" alert,
magnitude 6 for a naked-eye alert, and magnitude 9 as a public-priority
mirror so that a binocular comet is not kept private by a stricter public
threshold.

## Eclipses

Solar eclipses (`sentinelle/modules/eclipses/eclipse_service.py`):

- Global eclipse detection uses Skyfield's eclipse search over a bounded
  number of years.
- Local circumstances compute the **obscuration**, the fraction of the
  solar disc area that is covered. This is not the eclipse magnitude:
  magnitude is a ratio of angular diameters and is not bounded by 1;
  obscuration is used for the editorial threshold because it matches what
  an observer sees.
- The editorial threshold is an obscuration of 0.005 (0.5 % of the solar
  disc). A contact with an obscuration below that value is reported as
  "visible under threshold", never as invisible.
- Local scanning uses a 30-second step. A contact shorter than the step
  can be missed: this is a documented sampling limit, not a proof of
  absence.
- A geometric contact below the observer's horizon is "not visible"; a
  missing value is "undetermined", not "not visible".

Lunar eclipses report the penumbral and umbral magnitudes as returned by
the library, in fractions of the lunar diameter.

## Mercury and Venus transits

Transit detection (`sentinelle/modules/transits/mercure_service.py`) scans
the topocentric Sun–planet separation over several years, requires the
Sun to be above −6° and a separation at or below the sum of the apparent
radii. Contacts are refined with a 30-second step.

For satellite transits across the Sun or the Moon
(`transits_service.py`), the project uses the **50 km rule**: a transit is
announced only when the central band passes within 50 km of at least one
configured site. This is a deliberate locality criterion, not a physical
visibility limit. The optimal spot is also reported.

## Aurora and space weather

The aurora module (`sentinelle/modules/aurores/aurores_service.py`)
combines several public NOAA SWPC products:

| Signal | Criterion |
| --- | --- |
| Forecast Kp | ≥ 7 (configured as `aurores_kp_min`) |
| Observed Kp (1-minute) | ≥ 6 (configured as `aurores_kp_min_observe`) |
| NOAA G scale | Kp 5 → G1, 6 → G2, 7 → G3, 8 → G4, 9 → G5 |
| Episode state | alert on the first 3-hour bucket ≥ 5, follow hourly, close after 1 hour below 5 |
| Fast solar wind | ≥ 600 km/s, rearm after 30 min below 550 km/s |
| Coincidence | observed Kp ≥ 6 **and** Bz ≤ −10 nT **and** wind ≥ 600 km/s |
| X-ray class | C from 1e-6 W/m², M from 1e-5, X from 1e-4 |
| X-ray alert floor | C5, i.e. 5e-6 W/m² |
| Proton event | ≥ 10 pfu at ≥ 10 MeV, close after 30 min below 5 pfu |

The local visibility itself is not derived from Kp: OVATION is the
empirical model used for that, and Kp is never converted into a local
visibility probability. Kp is a 3-hour planetary index but the 1-minute
product is read in 3-hour buckets for episode tracking.

## Re-entry analysis (P09)

The re-entry module (`sentinelle/modules/rentrees/`) consumes Space-Track
TIP messages and propagates the object with SGP4. It separates five
questions instead of merging them into one probability:

1. Is the TIP point near a configured site (indicative compatibility)?
2. Does a nominal orbital pass exist inside the TIP window?
3. Is that pass above the site horizon?
4. Is the object sunlit while the sky is dark enough?
5. Is the luminous re-entry and its fragmentation visible?

The answer to question 5 is always "not predicted": SGP4 models neither
the aerodynamics of disintegration, nor fragmentation, nor brightness. No
probability is computed.

The editorial thresholds (`visibilite.Seuils`, all configurable) are:

| Criterion | Default |
| --- | --- |
| Site corridor | 300 km |
| Minimum elevation | 10° |
| Maximum Sun altitude | −6° |
| Minimum orbital altitude | 80 km |
| Maximum GP age | 24 h |
| Propagation step | 10 s |
| Maximum TIP window | 240 min |
| Maximum passes | 6 |

A TIP window longer than 240 minutes is truncated and flagged. A GP older
than 24 hours is refused as not exploitable, rather than propagated
blindly. A pass below 80 km is outside SGP4's validity.

## Sources

The code uses these public sources. Their terms are recorded in
`DATA_LICENSES.md` and [dependencies.md](dependencies.md); a source's
availability does not imply a right to redistribute its data.

| Source | Used for |
| --- | --- |
| JPL DE421 (NAIF) | Local ephemerides |
| JPL Small-Body Database | Comet elements and magnitude parameters |
| Space-Track | TIP re-entry messages, SATCAT, GP elements |
| CelesTrak | Public TLEs |
| NOAA SWPC | Kp, X-rays, protons, solar wind, alerts, OVATION |
| IMO | Meteor shower calendar |
| NASA APOD | Astronomy picture of the day |
| Launch Library 2 | Launch schedule |
| IAU TNS / ATel | Transient notices |
| NASA eclipse glossary | Obscuration versus magnitude definition |

The scientific catalogue `sentinelle/core/scientific_sources.py` stores
short institutional excerpts with a URL, a retrieval date and a locator,
so that a fact used in a community post can be checked. The generative
model receives one fact and a constrained list of values; it cannot invent
a source or a number (`scientific_content.py`).

## Uncertainties and observability criteria

The project states its uncertainties explicitly rather than quantifying
them:

- No probability is attached to a re-entry visibility, a fragmentation or
  a conjunction.
- Ephemeris precision is not quantified in the cards. DE421 is a
  long-term ephemeris; local circumstances remain geometric.
- SGP4 precision degrades with the age of the element set and around
  manoeuvres; the GP age threshold bounds that degradation rather than
  correcting it.
- A sampling step can miss short contacts; a truncated window is flagged.
- Weather, light pollution and instrument are not modelled.
- Thresholds are editorial: crossing one means "worth publishing",
  not "physically visible".

Observability criteria, in one table:

| Object | Criterion | Source of the number |
| --- | --- | --- |
| Comet | altitude ≥ 20°, Sun ≤ −18° | editorial |
| Comet | magnitude ≤ 15 / ≤ 9 / ≤ 6 | editorial |
| Meteor shower | ZHR ≥ 5, radiant ≥ 30°, Sun ≤ −12° | IMO + editorial |
| Solar eclipse | obscuration ≥ 0.5 % | editorial |
| Satellite transit | central band within 50 km | project rule |
| Aurora | forecast Kp ≥ 7, observed Kp ≥ 6 | NOAA + project thresholds |
| Re-entry | five separated questions, no probability | project rule |
