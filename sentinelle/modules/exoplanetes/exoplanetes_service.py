"""
🪐 SENTINELLE SPATIALE — Module EXOPLANÈTES (4.1)

Source officielle : NASA Exoplanet Archive, table TAP `ps` (paramètres
par défaut par planète). `rowupdate` est la date de dernière mise à jour
de la ligne, pas une date de découverte ni de confirmation. Volume
observé : 30-70 nouvelles lignes PAR MOIS → impossible d'alerter une par
une : les nouvelles fiches sont regroupées avec un "Top 3-5" détaillé.

Scoring de pertinence (taille, température d'équilibre, proximité) :
  - Rayon ~terrestre (0.8-1.6 R⊕)            +30
  - Température d'équilibre tempérée 240-320 K +30 (simple priorité
    d'affichage : ce n'est ni une température de surface ni une preuve
    d'habitabilité)
  - Masse ~terrestre (0.5-5 M⊕)               +15
  - Proximité (< 50 al)                       +15
  - Super-Terre / proche-tempérée / Transit   bonus moyens

Un seul message par cycle : lignes courtes pour toutes, bloc ⭐ TOP
détaillé pour le/les meilleures. Anti-doublon via source_state
(mémoire des noms déjà annoncés — 1.5.5). Signal : 📶📶 (fiches
documentaires dont les paramètres sont encore affinés par la communauté).
"""

import json
import logging
from datetime import datetime, timedelta, timezone

import requests

from sentinelle.core import database as db
from sentinelle.core.discord_sender import discord_sender
from sentinelle.core.embed_templates import exoplanet_embed
from sentinelle.core.ref_generator import ref_evenement, slug_discriminant

logger = logging.getLogger(__name__)

TAP_URL = "https://exoplanetarchive.ipac.caltech.edu/TAP/sync"
CHAMPS = (
    "pl_name,hostname,disc_year,discoverymethod,"
    "pl_rade,pl_radeerr1,pl_radeerr2,"
    "pl_bmasse,pl_bmasseerr1,pl_bmasseerr2,pl_bmassprov,"
    "pl_msinie,pl_msinieerr1,pl_msinieerr2,"
    "pl_orbper,pl_eqt,pl_eqterr1,pl_eqterr2,"
    "pl_insol,pl_insolerr1,pl_insolerr2,"
    "st_teff,st_tefferr1,st_tefferr2,pl_orbsmax,sy_dist,"
    "pl_pubdate,releasedate,rowupdate"
)

FENETRE_JOURS = 2          # releasedate a un décalage de latence (~3 j)
MEMOIRE_MAX = 3000         # noms gardés en source_state

METHODES_FR = {
    "Transit": "Transit",
    "Radial Velocity": "Vitesse radiale",
    "Microlensing": "Microlentille gravitationnelle",
    "Imaging": "Imagerie directe",
    "Eclipse Timing Variations": "Variation de timing d'éclipse",
    "Transit Timing Variations": "Variation de timing de transit",
    "Astrometry": "Astrométrie",
    "Disk Kinematics": "Cinématique de disque",
    "Orbital Brightness Modulation": "Modulation orbitale",
    "Pulsation Timing Variations": "Variation de pulsation",
}


def fetch_nouvelles(depuis_iso: str | None = None) -> list[dict]:
    """Les lignes `ps` modifiées dans l'archive depuis une date (sans clé).

    05/10 : interrogation par `rowupdate` (date de DERNIÈRE modification
    de la ligne) et plus par `releasedate` — cette colonne est gelée au
    21/05/2026 côté archive (vérifié : aucun `releasedate` plus récent,
    alors que ~170 lignes ont été créées/mises à jour depuis, dont des
    annonces press réelles comme Elias 2-24 b). Le module était donc
    structurellement muet depuis mai. Une ligne déjà annoncée reste
    filtrée par la mémoire des noms (1.5.5).

    Sans `depuis_iso` : fenêtre par défaut de FENETRE_JOURS. Avec une
    date (dernier lot déjà annoncé) : rattrapage SANS TROU même si le
    bot est resté éteint une semaine (PC non 24/7 → VM 5.3 plus tard).
    """
    if not depuis_iso:
        depuis_iso = (datetime.now(timezone.utc) - timedelta(days=FENETRE_JOURS)).strftime("%Y-%m-%d")
    q = (
        f"select {CHAMPS} from ps where default_flag = 1 "
        f"and rowupdate >= '{depuis_iso}' order by rowupdate desc"
    )
    r = requests.get(TAP_URL, params={"query": q, "format": "json"}, timeout=60)
    r.raise_for_status()
    return [row for row in r.json() if row.get("pl_name")]


# ══════════════════════════════════════════════════════════════════
# Scoring specs 4.1.3
# ══════════════════════════════════════════════════════════════════

def score_exoplanete(p: dict) -> int:
    """Score de pertinence (0-100) : tempéré > terrestre > proche.

    Ce score choisit une planète à mettre en avant ; il ne qualifie jamais
    la planète d'habitée ou d'habitable.
    """
    s = 0
    rade = p.get("pl_rade")
    eqt = p.get("pl_eqt")
    masse = p.get("pl_bmasse")
    dist = p.get("sy_dist")

    if rade is not None:
        if 0.8 <= rade <= 1.6:
            s += 30  # taille terrestre
        elif 1.6 < rade <= 2.5:
            s += 15  # super-Terre
        elif rade < 0.8:
            s += 10  # sous-Terre
    if eqt is not None:
        if 240 <= eqt <= 320:
            s += 30  # température d'équilibre tempérée (priorité d'affichage)
        elif 200 <= eqt < 240 or 320 < eqt <= 400:
            s += 10  # proche-tempérée
    if masse is not None:
        if 0.5 <= masse <= 5:
            s += 15
        elif 5 < masse <= 10:
            s += 7
    if dist is not None:
        if dist < 50:
            s += 15
        elif dist < 200:
            s += 7
    if p.get("discoverymethod") == "Transit":
        s += 5  # atmosphère étudiable (JWST)
    return s


def _nombre_ou_none(valeur) -> float | None:
    """Convertit une valeur TAP en float, sans confondre 0 et absent."""
    if valeur is None or valeur == "":
        return None
    try:
        return float(valeur)
    except (TypeError, ValueError):
        return None


def _format_incertitude(
    p: dict, cle: str, err1: str, err2: str, unite: str, decimales: int = 2,
) -> str:
    """Valeur + incertitudes asymétriques Documentées par l'Archive.

    `pl_*err1` est la borne positive, `pl_*err2` la borne négative. On
    n'invente jamais la borne manquante : elle est signalée par « ? ».
    """
    valeur = _nombre_ou_none(p.get(cle))
    if valeur is None:
        return "non disponible"
    texte = f"{valeur:.{decimales}f} {unite}".replace(".", ",")
    haut = _nombre_ou_none(p.get(err1))
    bas = _nombre_ou_none(p.get(err2))
    if haut is None and bas is None:
        return texte
    if haut is not None and bas is not None:
        return (
            f"{texte} (+{haut:.{decimales}f}/−{bas:.{decimales}f})"
            .replace(".", ",")
        )
    if haut is not None:
        return f"{texte} (+{haut:.{decimales}f}/−?)".replace(".", ",")
    return f"{texte} (+?/−{bas:.{decimales}f})".replace(".", ",")


PROVENANCES_MASSE = {
    "Mass": "Masse",
    "M*sin(i)": "Masse minimale M sin i",
    "M*sini": "Masse minimale M sin i",
    "M*sin(i)/sin(i)": "Masse M sin i / sin i",
}


def _libelle_masse(p: dict) -> str:
    """Qualifie la provenance de `pl_bmasse` sans la surestimer.

    `pl_bmasse` est la « meilleure estimation » de l'Archive : masse,
    masse corrigée de l'inclinaison, ou masse minimale M sin i. La
    provenance est indispensable pour ne pas présenter M sin i comme une
    masse vraie. Une provenance absente reste explicitement non renseignée.
    """
    provenance = str(p.get("pl_bmassprov") or "").strip()
    return PROVENANCES_MASSE.get(provenance, "Masse (provenance non renseignée)")


def note_temperature_equilibre(p: dict) -> str:
    """Décrit `pl_eqt` comme un modèle, jamais comme une mesure de surface.

    L'Archive définit `pl_eqt` comme la température d'équilibre d'un corps
    noir chauffé par son étoile. Le modèle suppose notamment l'absence
    d'atmosphère et d'effets radiatifs ; la température réelle de surface
    peut donc être très différente. La conversion Celsius est un simple
    changement d'unité.
    """
    eqt = _nombre_ou_none(p.get("pl_eqt"))
    if eqt is None:
        return "Température d'équilibre non déterminée (valeur absente)."
    mesure = _format_incertitude(p, "pl_eqt", "pl_eqterr1", "pl_eqterr2", "K", 0)
    celsius = eqt - 273.15
    texte = (
        f"Température d'équilibre estimée : {mesure} "
        f"(environ {celsius:.0f} °C). "
        "C'est une estimation issue d'un modèle simplifié de corps noir "
        "chauffé par l'étoile, qui suppose notamment l'absence d'atmosphère "
        "et d'effets radiatifs. Elle ne décrit pas nécessairement la "
        "température réelle de surface et ne permet pas de conclure à "
        "l'habitabilité."
    )
    return texte


def _ligne(p: dict) -> str:
    """Ligne courte pour le message groupé."""
    nom = p["pl_name"]
    bits = []
    if _nombre_ou_none(p.get("pl_rade")) is not None:
        bits.append(_format_incertitude(p, "pl_rade", "pl_radeerr1", "pl_radeerr2", "R⊕", 1))
    if _nombre_ou_none(p.get("pl_bmasse")) is not None:
        bits.append(
            f"{_libelle_masse(p)} "
            + _format_incertitude(
                p, "pl_bmasse", "pl_bmasseerr1", "pl_bmasseerr2", "M⊕", 1
            )
        )
    if _nombre_ou_none(p.get("sy_dist")) is not None:
        bits.append(f"{float(p['sy_dist']):.0f} al")
    if _nombre_ou_none(p.get("pl_eqt")) is not None:
        bits.append(
            "T° équilibre " + _format_incertitude(p, "pl_eqt", "pl_eqterr1", "pl_eqterr2", "K", 0)
        )
    return f"• **{nom}** ({p.get('hostname', '?')}) — {' · '.join(bits) if bits else 'paramètres à venir'}"


def _libelle_paquet(nb: int) -> str:
    """Titre du paquet : fiches ajoutées ou actualisées, sans découverte.

    Une ligne peut être ajoutée ou mise à jour dans l'Archive sans qu'une
    nouvelle planète ait été découverte ce jour-là. Le titre ne doit donc
    pas transformer `rowupdate` en annonce de découverte.
    """
    s = "s" if nb > 1 else ""
    accord = "ajoutées ou actualisées" if nb > 1 else "ajoutée ou actualisée"
    return f"{nb} fiche{s} planétaire{s} {accord}"


def _bloc_vedette(p: dict) -> tuple[str, str, str]:
    """Le bloc COMPACT d'une planète en vedette.

    Redesign 09/10 (retour utilisateur : paquet de 70 planètes = message
    interminable) : identité (étoile · méthode), mesures avec incertitudes,
    puis dates documentaires distinctes. Aucune conclusion d'habitabilité.
    Format contractuel des fields : (emoji, label, valeur).
    """
    bits = []
    if _nombre_ou_none(p.get("pl_rade")) is not None:
        bits.append(_format_incertitude(p, "pl_rade", "pl_radeerr1", "pl_radeerr2", "R⊕", 2))
    if _nombre_ou_none(p.get("pl_bmasse")) is not None:
        bits.append(
            f"{_libelle_masse(p)} "
            + _format_incertitude(
                p, "pl_bmasse", "pl_bmasseerr1", "pl_bmasseerr2", "M⊕", 2
            )
        )
    if _nombre_ou_none(p.get("pl_msinie")) is not None:
        bits.append(
            "M sin i "
            + _format_incertitude(
                p, "pl_msinie", "pl_msinieerr1", "pl_msinieerr2", "M⊕", 2
            )
        )
    if _nombre_ou_none(p.get("pl_orbper")) is not None:
        bits.append(f"{float(p['pl_orbper']):.1f} j".replace(".", ","))
    if _nombre_ou_none(p.get("pl_eqt")) is not None:
        bits.append(
            "T° équilibre " + _format_incertitude(p, "pl_eqt", "pl_eqterr1", "pl_eqterr2", "K", 0)
        )
    if _nombre_ou_none(p.get("pl_insol")) is not None:
        bits.append(
            "flux " + _format_incertitude(p, "pl_insol", "pl_insolerr1", "pl_insolerr2", "S⊕", 2)
        )
    if _nombre_ou_none(p.get("st_teff")) is not None:
        bits.append(
            "étoile " + _format_incertitude(p, "st_teff", "st_tefferr1", "st_tefferr2", "K", 0)
        )
    if _nombre_ou_none(p.get("pl_orbsmax")) is not None:
        bits.append(f"a = {float(p['pl_orbsmax']):.3f} UA".replace(".", ","))
    if _nombre_ou_none(p.get("sy_dist")) is not None:
        bits.append(f"{float(p['sy_dist']):.0f} al")
    methode = METHODES_FR.get(p.get("discoverymethod"), p.get("discoverymethod") or "?")
    valeur = f"{p.get('hostname', '?')} · {methode}"
    if bits:
        valeur += "\n" + " · ".join(bits)
    # Dates documentaires distinctes : `disc_year` n'est pas une date de
    # confirmation, et `rowupdate` n'est qu'une actualisation de fiche.
    dates = []
    if p.get("disc_year"):
        dates.append(f"découverte annoncée : {p['disc_year']}")
    if p.get("pl_pubdate"):
        dates.append(f"paramètres publiés : {p['pl_pubdate']}")
    if p.get("rowupdate"):
        dates.append(f"fiche mise à jour : {p['rowupdate']}")
    if dates:
        valeur += "\n" + " · ".join(dates)
    return ("⭐", p["pl_name"], valeur)


def _ref_paquet(planets: list[dict]) -> str:
    """Réf CLÉ PRIMAIRE du paquet (retour 09/10) : EXO-jour-HHMM-NOM.

    Ancre = le jour de la DERNIÈRE ligne du lot à 12h UTC (les paquets
    sont journaliers ; deux paquets du même jour = le même paquet, la
    mémoire des noms 1.5.5 empêche les re-post) ; le discriminant porte
    le nom de la planète au TOP du scoring + la taille du lot.
    """
    dernier_jour = max(
        (p.get("rowupdate") or p.get("releasedate") or "") for p in planets
    )
    ancre = None
    if dernier_jour:
        try:
            ancre = datetime.strptime(dernier_jour, "%Y-%m-%d").replace(
                hour=12, tzinfo=timezone.utc
            )
        except ValueError:
            ancre = None
    if ancre is None:
        ancre = datetime.now(timezone.utc)
    top = max(planets, key=score_exoplanete)
    slug = slug_discriminant(top.get("pl_name") or "EXO", max_len=8)
    return ref_evenement("exoplanetes", ancre, f"{slug}{len(planets)}")


def construire_embed(planets: list[dict]) -> dict:
    """Message groupé (specs 4.3, redessiné 29/09 puis 09/10) : le MAX
    de 4 fiches ⭐ compactes, et SANS liste détaillée des autres
    nouvelles fiches (une ligne compteur, c'est tout). Le message
    tient sur une page — retour utilisateur : « trop long et pas beau »."""
    triees = sorted(planets, key=score_exoplanete, reverse=True)
    nb_top = 4 if len(triees) > 4 else len(triees)
    top = triees[:nb_top]
    autres = triees[nb_top:]

    narratif = ["🛰️ **Fiches ajoutées ou actualisées du NASA Exoplanet Archive**"]
    for p in top:
        # Fiche 1-ligne dans le narratif aussi : NÉcessaire pour suivre
        # les 4 noms sans répéter les blocs ⭐ du dessous.
        bits = []
        if _nombre_ou_none(p.get("pl_rade")) is not None:
            bits.append(_format_incertitude(p, "pl_rade", "pl_radeerr1", "pl_radeerr2", "R⊕", 1))
        if _nombre_ou_none(p.get("pl_eqt")) is not None:
            bits.append(
                "T° équilibre " + _format_incertitude(p, "pl_eqt", "pl_eqterr1", "pl_eqterr2", "K", 0)
            )
        if _nombre_ou_none(p.get("sy_dist")) is not None:
            bits.append(f"{float(p['sy_dist']):.0f} al")
        resume = " · ".join(bits) if bits else "paramètres à venir"
        narratif.append(f"⭐ **{p['pl_name']}** — {resume}")
    if autres:
        distances = [
            p["sy_dist"] for p in autres if p.get("sy_dist") is not None
        ]
        resumee = f" (dist. {min(map(float, distances)):.0f}–{max(map(float, distances)):.0f} al)" if distances else ""
        narratif.append("")
        narratif.append(
            f"+ {len(autres)} autres fiches ajoutées ou actualisées{resumee} (archive)"
        )

    temperees = [
        p for p in triees
        if (_nombre_ou_none(p.get("pl_eqt")) is not None
            and 240 <= float(p["pl_eqt"]) <= 320)
    ]
    # Paquet groupé : PAS d'infos "de la première planète" en champs globaux
    # (retour utilisateur 29/09) — les méthodes du paquet en résumé, et les
    # détails vivent dans les blocs ⭐ par planète vedette.
    methodes = sorted({
        METHODES_FR.get(p.get("discoverymethod"), p.get("discoverymethod"))
        for p in triees if p.get("discoverymethod")
    })
    builder = exoplanet_embed(
        planet_name=_libelle_paquet(len(triees)),
        star_name=None,
        distance_ly=None,
        discovery_method=" + ".join(m for m in methodes if m) or None,
        # Le nom d'argument est conservé pour les appelants existants ; le
        # contenu ne parle plus de zone habitable mais d'une température
        # d'équilibre sous hypothèse corps noir.
        habitability_note=(
            f"{len(temperees)} température(s) d'équilibre tempérée(s) "
            "(hypothèse corps noir)"
            if temperees else "Aucune température d'équilibre tempérée cette fois"
        ),
        narrative="\n".join(narratif),
        subcategory="autre",
        signal_level="📶📶",
        ref_id=_ref_paquet(planets),
    )
    # Les blocs détaillés PAR planète vedette (remplacent l'ancien champ
    # rayon/masse/période de la seule première planète)
    for bloc in (_bloc_vedette(p) for p in top):
        builder.fields.insert(
            len(builder.fields) - 2,  # avant la barre de clôture + horodatage
            bloc,
        )
    return builder.to_dict()


# ══════════════════════════════════════════════════════════════════
# Cycle
# ══════════════════════════════════════════════════════════════════

def run_exoplanetes(dry_run: bool = False) -> int:
    """Nouvelles lignes ou actualisations → 1 message groupé (specs 4.3)."""
    etat = db.charger_state("exoplanetes") or {}
    deja = set(etat.get("donnees_etat", {}).get("planetes", []))
    dernier_lot = etat.get("dernier_id_traite")  # date du dernier lot annoncé
    if dernier_lot:
        # Reprise à J-1 du dernier lot : les mises à jour du même jour
        # sont filtrées par la mémoire des noms (1.5.5)
        base = datetime.fromisoformat(dernier_lot) - timedelta(days=1)
        depuis = base.strftime("%Y-%m-%d")
    else:
        depuis = None  # fenêtre par défaut (premier lancement)

    try:
        toutes = fetch_nouvelles(depuis)
    except requests.RequestException as exc:
        # Fix 01/10 : un échec d'archive se NOTAIT « ok » (indistinguable
        # d'un ciel calme) — silence total si l'API tombait. Le module se
        # note lui-même « echec » : le superviseur alerte et replanifie un
        # retry auto dans 15 min (le cron 3h/15h reprenrait sinon au
        # prochain créneau, jusqu'à 12 h de données manquées sans un mot).
        logger.error("Archive NASA injoignable : %s", exc)
        from sentinelle.core import superviseur

        superviseur.noter_execution("exoplanetes", "echec")
        return 0

    if dernier_lot is None and not deja:
        # 05/10 : bascule releasedate → rowupdate. Au PREMIER cycle sans
        # état, les lignes déjà présentes dans l'archive sont mises en
        # mémoire SANS être postées : interroger rowupdate ramène des mois
        # d'historique (~170 lignes au 05/10) et une rafale dans le salon
        # serait pire que le silence. Les VRAIES nouveautés (rowupdate >
        # jour d'amorçage) partiront aux cycles suivants.
        jours_connus = {p.get("rowupdate") or "" for p in toutes}
        jour_max = (
            max(jours_connus)
            if jours_connus and any(jours_connus)
            else datetime.now(timezone.utc).strftime("%Y-%m-%d")
        )
        logger.info(
            "Amorçage rowupdate : %d planète(s) déjà connue(s) mise(s) en "
            "mémoire (aucun rattrapage massif)",
            len(toutes),
        )
        db.sauvegarder_state(
            module="exoplanetes",
            dernier_id_traite=jour_max,
            donnees_etat={"planetes": sorted(p["pl_name"] for p in toutes)[-MEMOIRE_MAX:]},
        )
        return 0

    nouveaux = [p for p in toutes if p["pl_name"] not in deja]
    if not nouveaux:
        return 0

    payload = construire_embed(nouveaux)
    if dry_run:
        logger.info(
            "[DRY-RUN] %d exoplanète(s) groupée(s) — top : %s (score %d)",
            len(nouveaux), nouveaux[0]["pl_name"], score_exoplanete(nouveaux[0]),
        )
        return 1

    # Curseur sur rowupdate (05/10) : releasedate est gelée côté archive —
    # l'utiliser ferait RECULER le curseur après chaque envoi.
    dernier_jour = max(
        (p.get("rowupdate") or p.get("releasedate") or "") for p in nouveaux
    )
    event_id = db.creer_event(
        categorie="exoplanetes",
        titre=f"Fiches ajoutées ou actualisées — {len(nouveaux)} planète(s)",
        sous_categorie="autre",
        description=json.dumps([p["pl_name"] for p in nouveaux]),
        date_evenement=dernier_jour,
        statut="termine",  # un paquet est publié d'un bloc, pas de suivi
        donnees_brutes={"planetes": nouveaux},
        source="nasa_tap",
        external_id=f"paquet-{dernier_jour}-{len(nouveaux)}",
    )

    import asyncio

    message_id = asyncio.run(
        discord_sender.send_embed("exoplanetes", payload, subcategory=None)
    )
    if not message_id:
        logger.error("Échec envoi exoplanètes (retry au prochain cycle)")
        return 0
    db.enregistrer_message_discord(event_id, "paquet", message_id, "exoplanetes")

    # Mémoire (1.5.5) : noms annoncés, plafonnée
    memoire = sorted(deja | {p["pl_name"] for p in nouveaux})
    if len(memoire) > MEMOIRE_MAX:
        memoire = memoire[-MEMOIRE_MAX:]
    db.sauvegarder_state(
        module="exoplanetes",
        dernier_id_traite=dernier_jour,
        donnees_etat={"planetes": memoire},
    )
    logger.info("Paquet exoplanètes envoyé : %d planète(s)", len(nouveaux))
    return 1
