"""Analyse locale d'une rentrée TIP — SGP4, sans probabilité.

Ce module sépare cinq questions :

1. le point TIP est-il proche d'un site configuré (compatibilité indicative) ;
2. un passage orbital nominal existe-t-il dans la fenêtre TIP ;
3. ce passage est-il au-dessus de l'horizon du site ;
4. le satellite encore en orbite est-il éclairé et le ciel assez sombre ;
5. la rentrée lumineuse et sa fragmentation sont-elles visibles ?

La réponse à la question 5 est **toujours** « non prédite » : SGP4 ne
modélise ni l'aérodynamique de la désintégration, ni la fragmentation, ni la
brillance. Aucune probabilité n'est calculée.

Le module est volontairement sans réseau et sans Discord. Il reçoit un TIP
normalisé et une entrée GP (TLE ou OMM) et rend un dictionnaire JSON-compatible.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

import numpy as np


@dataclass(frozen=True)
class Seuils:
    """Seuils opérationnels provisoires, tous configurables."""

    corridor_km: float = 300.0
    elevation_min_deg: float = 10.0
    hauteur_soleil_max_deg: float = -6.0
    altitude_min_km: float = 80.0
    age_gp_max_h: float = 24.0
    pas_s: float = 10.0
    fenetre_max_min: float = 240.0
    max_passages: int = 6


def _parse_datetime(valeur: Any) -> datetime | None:
    if isinstance(valeur, datetime):
        return valeur if valeur.tzinfo else valeur.replace(tzinfo=timezone.utc)
    if not valeur:
        return None
    try:
        texte = str(valeur).replace("Z", "+00:00")
        date = datetime.fromisoformat(texte)
    except (TypeError, ValueError):
        return None
    return date if date.tzinfo else date.replace(tzinfo=timezone.utc)


def _iso(valeur: datetime | None) -> str | None:
    return valeur.astimezone(timezone.utc).isoformat() if valeur else None


def distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Distance de grand cercle (haversine), en kilomètres."""
    rayon = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * rayon * math.asin(min(1.0, math.sqrt(a)))


def _sites_normalises(
    sites: dict[str, Any] | None,
) -> dict[str, dict[str, Any]]:
    resultat: dict[str, dict[str, Any]] = {}
    for cle, fiche in (sites or {}).items():
        if isinstance(fiche, dict):
            lat, lon = fiche.get("latitude"), fiche.get("longitude")
            nom = fiche.get("nom") or cle
        elif isinstance(fiche, (tuple, list)) and len(fiche) >= 2:
            lat, lon = fiche[0], fiche[1]
            nom = cle
        else:
            continue
        try:
            resultat[str(cle)] = {
                "nom": str(nom),
                "latitude": float(lat),
                "longitude": float(lon),
            }
        except (TypeError, ValueError):
            continue
    return resultat


def _runs(masque: np.ndarray) -> list[tuple[int, int]]:
    """Intervalles contigus d'un masque booléen, bornes incluses."""
    indices = np.flatnonzero(np.asarray(masque, dtype=bool))
    if indices.size == 0:
        return []
    runs: list[tuple[int, int]] = []
    debut = precedent = int(indices[0])
    for valeur in indices[1:]:
        courant = int(valeur)
        if courant == precedent + 1:
            precedent = courant
            continue
        runs.append((debut, precedent))
        debut = precedent = courant
    runs.append((debut, precedent))
    return runs


def extraire_passages(
    instants: list[datetime],
    elevations: np.ndarray,
    azimuts: np.ndarray,
    altitudes: np.ndarray,
    soleils: np.ndarray,
    eclaires: np.ndarray,
    seuils: Seuils,
) -> list[dict]:
    """Extrait les passages géométriques et leurs intervalles optiques.

    Ne retient pas seulement le maximum : chaque passage au-dessus du seuil
    d'élévation est conservé, avec les sous-intervalles où le Soleil est sous
    le seuil de nuit **et** le satellite est éclairé. Ces conditions peuvent
    être satisfaites loin du maximum d'élévation.
    """
    elevations = np.asarray(elevations, dtype=float)
    azimuts = np.asarray(azimuts, dtype=float)
    altitudes = np.asarray(altitudes, dtype=float)
    soleils = np.asarray(soleils, dtype=float)
    eclaires = np.asarray(eclaires, dtype=bool)
    if elevations.size != len(instants):
        return []

    fini = np.isfinite(elevations) & np.isfinite(azimuts) & np.isfinite(altitudes)
    geometrique = fini & (elevations >= seuils.elevation_min_deg)
    passages: list[dict] = []
    for debut_i, fin_i in _runs(geometrique)[: seuils.max_passages]:
        segment = slice(debut_i, fin_i + 1)
        elevations_seg = elevations[segment]
        if elevations_seg.size == 0:
            continue
        sommet_rel = int(np.argmax(elevations_seg))
        sommet_i = debut_i + sommet_rel
        optique = (
            geometrique
            & np.isfinite(soleils)
            & (soleils <= seuils.hauteur_soleil_max_deg)
            & eclaires
        )
        intervalles = []
        for debut_o, fin_o in _runs(optique[segment]):
            debut_abs = debut_i + debut_o
            fin_abs = debut_i + fin_o
            if fin_abs < debut_i or debut_abs > fin_i:
                continue
            intervalles.append({
                "debut": _iso(instants[debut_abs]),
                "fin": _iso(instants[fin_abs]),
                "duree_s": max(
                    0, int((instants[fin_abs] - instants[debut_abs]).total_seconds())
                ),
            })
        passages.append({
            "debut": _iso(instants[debut_i]),
            "fin": _iso(instants[fin_i]),
            "sommet": _iso(instants[sommet_i]),
            "duree_s": max(
                0, int((instants[fin_i] - instants[debut_i]).total_seconds())
            ),
            "elevation_max_deg": round(float(elevations[sommet_i]), 1),
            "azimut_deg": round(float(azimuts[sommet_i]), 1),
            "altitude_km": round(float(altitudes[sommet_i]), 1),
            "hauteur_soleil_deg": (
                round(float(soleils[sommet_i]), 1)
                if math.isfinite(float(soleils[sommet_i])) else None
            ),
            "satellite_eclaire": bool(eclaires[sommet_i]),
            "optique": bool(intervalles),
            "intervalles_optiques": intervalles,
        })
    return passages


def _charger_satellite(gp: dict, ts):
    from skyfield.api import EarthSatellite

    if not isinstance(gp, dict) or gp.get("absent"):
        raise ValueError("GP absent")
    l1, l2 = gp.get("l1"), gp.get("l2")
    if l1 and l2:
        if len(str(l1).strip()) < 60 or len(str(l2).strip()) < 60:
            raise ValueError("TLE trop court")
        return EarthSatellite(str(l1), str(l2), ts=ts)
    omm = gp.get("omm")
    if isinstance(omm, dict) and omm:
        return EarthSatellite.from_omm(ts, omm)
    raise ValueError("GP sans TLE ni OMM exploitable")


def _verifier_norad(satellite, norad: str) -> bool:
    satnum = getattr(getattr(satellite, "model", None), "satnum", None)
    if satnum in (None, ""):
        return True
    try:
        return int(satnum) == int(str(norad).strip())
    except (TypeError, ValueError):
        return False


def _hauteur_soleil_vecteur(eph, ts, site, instants: list[datetime]):
    observateur = eph["earth"] + site
    temps = ts.from_datetimes(instants)
    altitude, _azimut, _distance = (
        observateur.at(temps).observe(eph["sun"]).apparent().altaz()
    )
    return np.asarray(altitude.degrees, dtype=float)


def analyser_rentree(
    tip: dict,
    gp: dict | None = None,
    sites: dict[str, Any] | None = None,
    maintenant: datetime | None = None,
    seuils: Seuils | None = None,
) -> dict:
    """Analyse une TIP avec ou sans GP, sans jamais inventer de probabilité."""
    seuils = seuils or Seuils()
    maintenant = maintenant or datetime.now(timezone.utc)
    decay = _parse_datetime(tip.get("decay_epoch"))
    lat = tip.get("lat")
    lon = tip.get("lon")
    fenetre_source: float | None
    try:
        fenetre_source = float(tip.get("window"))
        if fenetre_source < 0:
            fenetre_source = None
    except (TypeError, ValueError):
        fenetre_source = None

    resultat: dict[str, Any] = {
        "statut": "donnees_insuffisantes",
        "gp_statut": "absent",
        "fenetre_source_min": fenetre_source,
        "fenetre_analysee_min": 0.0,
        "fenetre_tronquee": False,
        "passage_local_pertinent": False,
        "visibilite_optique": False,
        "sites": {},
        "passages": [],
        "meilleur_passage": None,
        "motifs_geographiques": [],
        "raisons": [],
        "avertissements": [
            "La compatibilité géographique n'est pas une probabilité de visibilité.",
            "Un passage orbital nominal n'est pas une rentrée locale certaine.",
            "SGP4 ne prédit ni la fragmentation ni la luminosité de la rentrée.",
            "Aucune probabilité n'est calculée.",
        ],
    }
    if decay is None:
        resultat["raisons"] = ["DECAY_EPOCH absent ou illisible."]
        return resultat
    if lat is None or lon is None:
        resultat["raisons"] = ["Coordonnées TIP absentes : géographie non évaluable."]
        return resultat

    sites_normalises = _sites_normalises(sites)
    if not sites_normalises:
        resultat["raisons"] = ["Aucun site d'observation configuré."]
        return resultat

    # La géographie est calculée même sans GP : c'est le seul niveau honnête
    # disponible, et il ne prétend jamais qu'un passage existe.
    distances: dict[str, float] = {}
    for cle, site in sites_normalises.items():
        distances[cle] = distance_km(
            float(lat), float(lon), site["latitude"], site["longitude"]
        )
        resultat["sites"][cle] = {
            "site": cle,
            "nom": site["nom"],
            "distance_tip_km": round(distances[cle], 1),
            "compatible_geographique": distances[cle] <= seuils.corridor_km,
            "passages": [],
            "statut": (
                "geographie_seulement"
                if distances[cle] <= seuils.corridor_km
                else "aucune_compatibilite_geographique"
            ),
            "raisons": [],
        }
        if distances[cle] <= seuils.corridor_km:
            resultat["motifs_geographiques"].append(site["nom"])

    if not gp or gp.get("absent"):
        resultat["statut"] = (
            "geographie_seulement"
            if resultat["motifs_geographiques"]
            else "aucune_compatibilite_geographique"
        )
        resultat["raisons"] = [
            "Aucun GP disponible : impossible de calculer un passage orbital. "
            "Le point TIP est un passage prévu à 10 km, pas un impact."
        ]
        return resultat

    try:
        from skyfield.api import wgs84

        from sentinelle.core.skyfield_engine import _get_ephemerides, _get_ts

        ts = _get_ts()
        eph = _get_ephemerides()
        satellite = _charger_satellite(gp, ts)
        if not _verifier_norad(satellite, str(tip.get("norad") or "")):
            resultat["gp_statut"] = "incoherent"
            resultat["statut"] = "donnees_insuffisantes"
            resultat["raisons"] = [
                "Le NORAD du GP ne correspond pas à celui du TIP : analyse refusée."
            ]
            return resultat

        # Fenêtre : la source peut dépasser notre plafond opérationnel. On
        # analyse la partie bornée et on le dit explicitement.
        fenetre = min(
            max(0.0, fenetre_source if fenetre_source is not None else 0.0),
            seuils.fenetre_max_min,
        )
        tronquee = fenetre_source is None or fenetre_source > seuils.fenetre_max_min
        resultat["fenetre_analysee_min"] = fenetre
        resultat["fenetre_tronquee"] = bool(tronquee)
        if tronquee:
            resultat["avertissements"].append(
                "Fenêtre partiellement analysée : une absence de passage dans "
                "la partie bornée ne prouve rien au-delà."
            )

        debut = decay - timedelta(minutes=fenetre)
        fin = decay + timedelta(minutes=fenetre)
        pas = max(1.0, float(seuils.pas_s))
        nombre = int((fin - debut).total_seconds() // pas) + 1
        instants = [debut + timedelta(seconds=pas * i) for i in range(nombre)]
        if not instants or instants[-1] < fin:
            instants.append(fin)

        try:
            epoque = satellite.epoch.utc_datetime()
        except Exception:
            epoque = None
        if epoque is None:
            resultat["gp_statut"] = "invalide"
            resultat["statut"] = "donnees_insuffisantes"
            resultat["raisons"] = ["Époque GP illisible : propagation refusée."]
            return resultat

        ages = [
            (instant - epoque).total_seconds() / 3600.0 for instant in (debut, decay, fin)
        ]
        if max(ages) > seuils.age_gp_max_h or min(ages) < -1.0:
            resultat["gp_statut"] = "perime"
            resultat["statut"] = "donnees_insuffisantes"
            resultat["raisons"] = [
                f"GP âgé de {max(ages):.1f} h à la fenêtre (seuil "
                f"{seuils.age_gp_max_h:g} h) : propagation non exploitable."
            ]
            return resultat

        try:
            positions = satellite.at(ts.from_datetimes(instants))
            altitudes = np.asarray(
                positions.subpoint().elevation.km, dtype=float
            )
            if not np.all(np.isfinite(altitudes)):
                raise ValueError("altitude non finie")
        except Exception as exc:
            resultat["gp_statut"] = "invalide"
            resultat["statut"] = "donnees_insuffisantes"
            resultat["raisons"] = [
                f"Propagation SGP4 impossible : {type(exc).__name__}."
            ]
            return resultat

        altitude_decay = float(
            satellite.at(ts.from_datetime(decay)).subpoint().elevation.km
        )
        if altitude_decay < seuils.altitude_min_km or np.nanmin(altitudes) < seuils.altitude_min_km:
            resultat["gp_statut"] = "non_modelisable"
            resultat["statut"] = "non_modelisable"
            resultat["raisons"] = [
                f"Altitude minimale {min(altitude_decay, float(np.nanmin(altitudes))):.1f} km "
                f"sous le seuil {seuils.altitude_min_km:g} km : SGP4 ne décrit "
                "plus la descente atmosphérique."
            ]
            return resultat

        resultat["gp_statut"] = "ok"
        resultat["gp_age_h"] = round(max(0.0, ages[1]), 1)
        statuts_sites: list[str] = []
        for cle, site in sites_normalises.items():
            site_sky = wgs84.latlon(site["latitude"], site["longitude"])
            try:
                temps = ts.from_datetimes(instants)
                topocentrique = (satellite - site_sky).at(temps)
                elevation, azimut, _distance = topocentrique.altaz()
                elevations = np.asarray(elevation.degrees, dtype=float)
                azimuts = np.asarray(azimut.degrees, dtype=float)
                soleils = _hauteur_soleil_vecteur(eph, ts, site_sky, instants)
                eclaires = np.asarray(positions.is_sunlit(eph), dtype=bool)
            except Exception as exc:
                resultat["sites"][cle]["statut"] = "indisponible"
                resultat["sites"][cle]["raisons"] = [
                    f"Propagation locale impossible : {type(exc).__name__}."
                ]
                statuts_sites.append("indisponible")
                continue

            if not (
                np.any(np.isfinite(elevations))
                and np.all(np.isfinite(azimuts))
            ):
                resultat["sites"][cle]["statut"] = "indisponible"
                resultat["sites"][cle]["raisons"] = [
                    "Résultats SGP4 non finis : passage non interprété."
                ]
                statuts_sites.append("indisponible")
                continue

            passages = extraire_passages(
                instants, elevations, azimuts, altitudes, soleils, eclaires, seuils
            )
            optiques = [p for p in passages if p["optique"]]
            if passages and optiques:
                statut = "visibilite_optique_potentielle"
                raisons = [
                    "Passage orbital avec au moins un intervalle où le "
                    "satellite est éclairé et le Soleil sous le seuil de nuit."
                ]
            elif passages:
                statut = "passage_non_visible"
                raisons = [
                    "Passage orbital nominal, mais aucune période ne réunit "
                    "simultanément ciel sombre et satellite éclairé."
                ]
            elif tronquee:
                statut = "aucun_passage_sur_fenetre_analysee"
                raisons = [
                    "Aucun passage dans la fenêtre bornée ; l'absence au-delà "
                    "n'est pas démontrée."
                ]
            else:
                statut = "aucun_passage_geometrique"
                raisons = [
                    "Aucun passage au-dessus du seuil d'élévation dans la "
                    "fenêtre analysée."
                ]
            if distances[cle] > seuils.corridor_km:
                raisons.append(
                    f"Site à {distances[cle]:.0f} km du point TIP : "
                    "compatibilité géographique non acquise."
                )
            resultat["sites"][cle].update({
                "passages": passages,
                "statut": statut,
                "raisons": raisons,
                "compatible_geographique": distances[cle] <= seuils.corridor_km,
            })
            statuts_sites.append(statut)
            resultat["passages"].extend(
                [{**passage, "site": cle, "site_nom": site["nom"]} for passage in passages]
            )

        priorite = {
            "visibilite_optique_potentielle": 7,
            "passage_non_visible": 6,
            "aucun_passage_sur_fenetre_analysee": 5,
            "aucun_passage_geometrique": 4,
            "geographie_seulement": 2,
            "aucune_compatibilite_geographique": 1,
            "indisponible": 0,
        }
        resultat["statut"] = max(
            statuts_sites, key=lambda s: priorite.get(s, 0), default="indisponible"
        )
        resultat["passage_local_pertinent"] = bool(resultat["passages"])
        resultat["visibilite_optique"] = any(
            passage["optique"] for passage in resultat["passages"]
        )
        if resultat["passages"]:
            meilleurs = [
                passage for passage in resultat["passages"] if passage["optique"]
            ] or resultat["passages"]
            resultat["meilleur_passage"] = max(
                meilleurs, key=lambda p: p["elevation_max_deg"]
            )
        return resultat
    except Exception as exc:
        resultat["gp_statut"] = "invalide"
        resultat["statut"] = "donnees_insuffisantes"
        resultat["raisons"] = [
            f"Analyse orbitale indisponible : {type(exc).__name__}."
        ]
        return resultat


def seuils_depuis_config(brut: dict | None) -> Seuils:
    """Construit des seuils depuis `config.yaml`, avec repli sûr."""
    brut = brut or {}

    def _valeur(cle: str, defaut: float) -> float:
        try:
            return float(brut.get(cle, defaut))
        except (TypeError, ValueError):
            return defaut

    return Seuils(
        corridor_km=_valeur("corridor_km", 300.0),
        elevation_min_deg=_valeur("elevation_min_deg", 10.0),
        hauteur_soleil_max_deg=_valeur("hauteur_soleil_max_deg", -6.0),
        altitude_min_km=_valeur("altitude_min_km", 80.0),
        age_gp_max_h=_valeur("age_gp_max_h", 24.0),
        pas_s=_valeur("pas_s", 10.0),
        fenetre_max_min=_valeur("fenetre_max_min", 240.0),
        max_passages=int(_valeur("max_passages", 6)),
    )


def vers_json(resultat: dict) -> dict:
    """Copie JSON-compatible (les dataclasses éventuelles sont converties)."""
    return {cle: (asdict(v) if hasattr(v, "__dataclass_fields__") else v)
            for cle, v in resultat.items()}
