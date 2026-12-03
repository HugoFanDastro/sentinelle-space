"""Cycle de vie P09-C2 des fiches de rentrée.

Trois états distincts, volontairement séparés :

- `instantane` : l'état scientifique courant (TIP + analyse locale) ;
- `derniere_fiche` : ce que le message Discord affiche réellement ;
- `derniere_notification` : le dernier état ayant déclenché un nouveau POST.

Une évolution importante se compare à `derniere_notification`, jamais à la
seule révision précédente : trois petits décalages de 10 min doivent finir par
franchir le seuil cumulé de 30 min.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from sentinelle.core.embed_builder import EmbedBuilder
from sentinelle.utils.time_utils import PARIS_TZ, formater_date_fr_long

from .visibilite import Seuils, distance_km

QUALIFICATIONS_CLOTURE = frozenset({"confirmee", "fenetre_depassee"})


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


def _minutes_entre(a: Any, b: Any) -> float | None:
    da, db = _parse_datetime(a), _parse_datetime(b)
    if da is None or db is None:
        return None
    return (db - da).total_seconds() / 60.0


def _heure_paris(valeur: Any) -> str:
    date = _parse_datetime(valeur)
    if date is None:
        return "heure non disponible"
    locale = date.astimezone(PARIS_TZ)
    return f"{locale.hour:02d}h{locale.minute:02d}"


def _tronquer(texte: str, limite: int) -> str:
    texte = " ".join(str(texte or "").split())
    return texte if len(texte) <= limite else texte[: limite - 1].rstrip() + "…"


def instantane(
    tip: dict, analyse: dict, seuils: Seuils,
    maintenant: datetime | None = None,
) -> dict:
    """État scientifique compact, sérialisable, utilisé pour les comparaisons."""
    decay = _parse_datetime(tip.get("decay_epoch"))
    maintenant = maintenant or datetime.now(timezone.utc)
    meilleur = analyse.get("meilleur_passage") or {}
    passages = analyse.get("passages") or []
    return {
        "norad": str(tip.get("norad") or ""),
        "decay_epoch": decay.astimezone(timezone.utc).isoformat() if decay else None,
        "window_min": analyse.get("fenetre_source_min"),
        "lat": tip.get("lat"),
        "lon": tip.get("lon"),
        "high_interest": bool(tip.get("high_interest")),
        "qualification": analyse.get("qualification", "prevue"),
        "statut_local": analyse.get("statut", "donnees_insuffisantes"),
        "gp_statut": analyse.get("gp_statut", "absent"),
        "gp_age_h": analyse.get("gp_age_h"),
        "passage_local": bool(analyse.get("passage_local_pertinent")),
        "visibilite_optique": bool(analyse.get("visibilite_optique")),
        "fenetre_tronquee": bool(analyse.get("fenetre_tronquee")),
        "site": meilleur.get("site_nom") or meilleur.get("site"),
        "site_cle": meilleur.get("site"),
        "elevation_max_deg": meilleur.get("elevation_max_deg"),
        "azimut_deg": meilleur.get("azimut_deg"),
        "heure_passage": meilleur.get("sommet"),
        "intervalles_optiques": (
            meilleur.get("intervalles_optiques") or []
        ),
        "nb_passages": len(passages),
        "delai_h": (
            round((decay - maintenant).total_seconds() / 3600.0, 2)
            if decay else None
        ),
        "qualification_txt": analyse.get("qualification_txt", ""),
        "motifs": list(analyse.get("motifs_publication") or []),
    }


def est_cloture(snapshot: dict) -> bool:
    return str(snapshot.get("qualification") or "") in QUALIFICATIONS_CLOTURE


def comparer(
    ancien: dict | None,
    nouveau: dict,
    seuils: Seuils | None = None,
) -> dict:
    """Compare l'état courant à la dernière version NOTIFIÉE.

    Retourne `important`, `critique` et une liste de raisons lisibles. Aucun
    seuil n'est une probabilité : ce sont des règles de communication.
    """
    seuils = seuils or Seuils()
    if not ancien:
        return {
            "important": True,
            "critique": True,
            "raisons": ["Première fiche de suivi."],
        }
    raisons: list[str] = []
    critique = False

    minutes = _minutes_entre(ancien.get("decay_epoch"), nouveau.get("decay_epoch"))
    if minutes is not None and abs(minutes) >= 30:
        raisons.append(f"Décalage temporel {minutes:+.0f} min")
        if abs(minutes) >= 60 and (nouveau.get("delai_h") or 99) <= 6:
            critique = True

    ancienne_fenetre = ancien.get("window_min")
    nouvelle_fenetre = nouveau.get("window_min")
    if ancienne_fenetre is not None and nouvelle_fenetre is not None:
        ecart = abs(float(nouvelle_fenetre) - float(ancienne_fenetre))
        base = max(abs(float(ancienne_fenetre)), 1.0)
        if ecart >= 30 and ecart / base >= 0.25:
            raisons.append(
                f"Fenêtre {ancienne_fenetre:g} → {nouvelle_fenetre:g} min"
            )

    try:
        deplacement = distance_km(
            float(ancien["lat"]), float(ancien["lon"]),
            float(nouveau["lat"]), float(nouveau["lon"]),
        )
    except (KeyError, TypeError, ValueError):
        deplacement = 0.0
    if deplacement >= 300:
        raisons.append(f"Point TIP déplacé de {deplacement:.0f} km")

    if bool(ancien.get("passage_local")) != bool(nouveau.get("passage_local")):
        raisons.append(
            "Passage local apparu" if nouveau.get("passage_local")
            else "Passage local disparu"
        )
        if nouveau.get("passage_local"):
            critique = True
    if bool(ancien.get("visibilite_optique")) != bool(nouveau.get("visibilite_optique")):
        raisons.append(
            "Visibilité optique potentielle apparue"
            if nouveau.get("visibilite_optique")
            else "Visibilité optique potentielle perdue"
        )
        if nouveau.get("visibilite_optique"):
            critique = True
    if ancien.get("qualification") != nouveau.get("qualification"):
        raisons.append(
            f"Qualification {ancien.get('qualification')} → "
            f"{nouveau.get('qualification')}"
        )
        if str(nouveau.get("qualification")) in {
            "confirmee", "termine", "annule",
        }:
            critique = True
    if bool(ancien.get("high_interest")) != bool(nouveau.get("high_interest")):
        raisons.append(
            "Objet signalé HIGH_INTEREST" if nouveau.get("high_interest")
            else "Mention HIGH_INTEREST retirée"
        )
        if nouveau.get("high_interest"):
            critique = True

    return {
        "important": bool(raisons),
        "critique": critique,
        "raisons": raisons,
    }


def age_message_h(message: dict | None, maintenant: datetime | None = None) -> float | None:
    if not isinstance(message, dict):
        return None
    cree = _parse_datetime(message.get("created_at") or message.get("at"))
    if cree is None:
        return None
    maintenant = maintenant or datetime.now(timezone.utc)
    return max(0.0, (maintenant - cree).total_seconds() / 3600.0)


def message_trop_eloigne(
    message: dict | None,
    messages_apres: int,
    maintenant: datetime | None = None,
    age_max_h: float = 12.0,
    flux_max: int = 30,
) -> bool:
    """Filet de sécurité d'accessibilité, pas le seul critère de republication."""
    age = age_message_h(message, maintenant)
    return bool(
        (age is not None and age >= age_max_h)
        or (messages_apres is not None and messages_apres >= flux_max)
    )


def _texte_local(analyse: dict, snapshot: dict) -> str:
    passages = analyse.get("passages") or []
    if snapshot.get("gp_statut") in {"absent", "perime", "invalide", "incoherent"}:
        return (
            "Analyse orbitale indisponible (GP absent, périmé ou incohérent) : "
            "aucune conclusion locale. La compatibilité géographique seule ne "
            "prouve pas un passage."
        )
    if analyse.get("statut") == "non_modelisable":
        return (
            "Analyse locale refusée sous le seuil d'altitude : SGP4 ne décrit "
            "plus la descente atmosphérique."
        )
    if not passages:
        suffixe = (
            " Fenêtre partiellement analysée : l'absence au-delà n'est pas démontrée."
            if snapshot.get("fenetre_tronquee") else
            " Une absence de passage calculé ne garantit pas l'absence de rentrée visible."
        )
        return (
            "Aucun passage orbital au-dessus du seuil d'élévation dans la "
            f"fenêtre analysée.{suffixe}"
        )
    meilleur = max(
        [p for p in passages if p.get("optique")] or passages,
        key=lambda p: p.get("elevation_max_deg") or 0,
    )
    nom_site = meilleur.get("site_nom") or meilleur.get("site") or "site"
    phrase = (
        f"{len(passages)} passage(s) orbital(aux) calculé(s). Le plus haut : "
        f"{meilleur.get('elevation_max_deg')}° au "
        f"{_cardinal(meilleur.get('azimut_deg'))} à "
        f"{_heure_paris(meilleur.get('sommet'))} au-dessus de {nom_site}."
    )
    if meilleur.get("optique"):
        intervalles = meilleur.get("intervalles_optiques") or []
        if intervalles:
            phrase += (
                " Visibilité optique potentielle du satellite encore en orbite "
                f"entre {_heure_paris(intervalles[0].get('debut'))} et "
                f"{_heure_paris(intervalles[-1].get('fin'))}."
            )
    else:
        phrase += (
            " Passage géométrique seulement : aucune période avec ciel sombre "
            "et satellite éclairé."
        )
    phrase += " La rentrée lumineuse et sa fragmentation ne sont pas prédites."
    if snapshot.get("fenetre_tronquee"):
        phrase += " Fenêtre partiellement analysée."
    return phrase


def _cardinal(azimut: Any) -> str:
    try:
        valeur = float(azimut) % 360.0
    except (TypeError, ValueError):
        return "azimut inconnu"
    cardinaux = ("N", "NE", "E", "SE", "S", "SO", "O", "NO")
    return cardinaux[int((valeur + 22.5) // 45.0) % 8]


def _resume_evolution(diff: dict) -> str:
    raisons = diff.get("raisons") or []
    return " · ".join(raisons[:4]) if raisons else "Mise à jour de la fiche."


def _fraicheur_tip(tip: dict) -> str:
    """Date de publication de la prévision TIP, en heure de Paris."""
    publie = _parse_datetime(tip.get("msg_epoch") or tip.get("insert_epoch"))
    if publie is None:
        return "date de publication TIP non disponible"
    return "TIP publié le " + publie.astimezone(PARIS_TZ).strftime("%d/%m/%Y %H:%M")


def payload_fiche(
    tip: dict,
    satcat: dict,
    analyse: dict,
    snapshot: dict,
    *,
    maintenant: datetime,
    lien: str | None = None,
    diff: dict | None = None,
    revision: int = 1,
    motif: str = "",
    closure: bool = False,
) -> dict:
    """Carte compacte, sans barres décoratives ni narration générique."""
    nom = str(satcat.get("nom") or "Objet non catalogué").strip()
    nom_court = _tronquer(nom, 58)
    norad = str(tip.get("norad") or "?")
    decay = _parse_datetime(tip.get("decay_epoch"))
    fenetre = snapshot.get("window_min")
    fenetre_txt = (
        f"± {float(fenetre):g} min" if fenetre is not None else "incertitude non communiquée"
    )
    qualification = snapshot.get("qualification")
    qualification_txt = snapshot.get("qualification_txt") or (
        "Prévision TIP, non confirmée."
    )
    if closure:
        if qualification == "confirmee":
            description = (
                "Rentrée renseignée au catalogue SATCAT. Inscription "
                "documentaire, pas une observation physique indépendante."
            )
        else:
            description = (
                "Fenêtre prévisionnelle dépassée sans confirmation. Une date "
                "dépassée ne prouve pas une rentrée effective."
            )
    else:
        description = (
            "Prévision de rentrée atmosphérique. Le point TIP est un passage "
            "prévu à 10 km d'altitude, pas un point d'impact."
        )

    champs: list[tuple[str, str, str]] = [
        # Le nom est déjà dans le titre : ne pas le répéter ici.
        ("", "Objet", f"NORAD {norad}"),
        (
            "",
            "Horaire",
            (
                f"{formater_date_fr_long(decay)} (Paris) · {fenetre_txt}"
                if decay else "Horaire indisponible"
            ),
        ),
        ("", "Qualification", qualification_txt),
        ("", "Intérêt local", _texte_local(analyse, snapshot)),
    ]
    if diff and diff.get("important"):
        champs.append(("", "Évolution", _resume_evolution(diff)))
    if motif:
        champs.append(("", "Motif de publication", motif))
    source_gp = (
        f"GP âgé de {snapshot.get('gp_age_h'):g} h"
        if snapshot.get("gp_age_h") is not None else "GP non exploitable"
    )
    champs.append((
        "",
        "Source",
        f"Space-Track TIP · {_fraicheur_tip(tip)} · {source_gp} · "
        "analyse SGP4 locale, sans probabilité d'impact",
    ))
    if lien:
        champs.append(("", "Fiche", f"[Ouvrir la fiche]({lien})"))

    payload = EmbedBuilder(
        category="geocroiseurs",
        subcategory="rentree_atmospherique",
        signal_label="RENTRÉE",
        event_title=f"🛬 {nom_court} · RENTRÉE",
        narrative=description,
        fields=champs,
        signal_level="📶📶",
        timestamp_text=f"{formater_date_fr_long(maintenant)} (heure de Paris)",
        ref_id=f"TIP{norad}",
        attention=0,
        couleur=0xFB923C,
        decorations=False,
        bandeau=False,
    ).to_dict()
    payload["footer"]["text"] = (
        f"SENTINELLE SPATIALE · Space-Track TIP · Réf. TIP{norad} · rév. {revision}"
    )
    payload["timestamp"] = maintenant.isoformat()
    if lien:
        payload["url"] = lien
    return payload


def payload_notification(
    nom: str,
    norad: str,
    diff: dict,
    snapshot: dict,
    lien: str | None,
    *,
    maintenant: datetime,
) -> dict:
    """Petit message synthétique : une notification, pas une seconde fiche."""
    quand = _heure_paris(snapshot.get("decay_epoch"))
    titre = _tronquer(f"Mise à jour — {nom}", 90)
    description = _resume_evolution(diff)
    champs = [
        ("", "Objet", f"NORAD {norad}"),
        ("", "Horaire", f"{quand} (Paris) · ± {snapshot.get('window_min') or '?'} min"),
    ]
    if lien:
        champs.append(("", "Fiche", f"[Voir la fiche]({lien})"))
    payload = EmbedBuilder(
        category="geocroiseurs",
        subcategory="rentree_atmospherique",
        signal_label="MISE À JOUR",
        event_title=titre,
        narrative=description,
        fields=champs,
        signal_level="📶",
        timestamp_text=f"{formater_date_fr_long(maintenant)} (heure de Paris)",
        ref_id=f"TIP{norad}",
        attention=0,
        couleur=0xFB923C,
        decorations=False,
        bandeau=False,
    ).to_dict()
    payload["timestamp"] = maintenant.isoformat()
    if lien:
        payload["url"] = lien
    return payload
