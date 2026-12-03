"""
🌠 SENTINELLE SPATIALE — Module MÉTÉORES (3.3)

Calendrier : les dates/ZHR des essaims majeurs de l'IMO (International
Meteor Organization) sont intégrées ci-dessous — l'IMO ne fournit pas
d'API, et ce calendrier est stable d'une année sur l'autre (les pics
ne bougent que de quelques heures).

Calculs locaux (socle Skyfield 3.1) :
  - Gêne lunaire : illumination de la Lune au pic (nouvelle = nulle →
    parfait ; pleine = 100 % → nuit dégradée) + hauteur du radiant
  - Nuit d'observation : le pic s'annonce « dans la nuit du J au J+1 »,
    JAMAIS à une heure précise (retour 05/11 : le maximum varie de
    plusieurs heures selon le modèle, et une pluie se regarde toute la
    nuit — annoncer « 2h00 » était à la fois faux et inutile)

Moteur alertes (1.5) : création silencieuse + UNE annonce à 09:00 Paris
le matin du jour J (la pluie se déroule dans la nuit à venir), via
alert_schedule ; anti-doublon par édition du pic (essaim + année), réf
figée MET-YYYYMMDD-MET.
"""

import logging
from datetime import datetime, timedelta, timezone

from sentinelle.core import database as db
from sentinelle.core.embed_templates import meteor_embed
from sentinelle.core.discord_sender import discord_sender
from sentinelle.core.ref_generator import ref_evenement, slug_discriminant
from sentinelle.core.sites import cle_principale
from sentinelle.core.skyfield_engine import (
    PARIS,
    _get_ephemerides,
    _get_ts,
    get_lieu,
    phase_lunaire,
)

logger = logging.getLogger(__name__)

# ── Calendrier IMO — essaims majeurs ──────────────────────────
# Retour 11/10 : les Draconides (pic 8-9 oct) n'existaient PAS dans le
# calendrier : aucune annonce à la pluie d'hier — le tableau a été
# RESYNCHRONISÉ sur le calendrier IMO officiel (Wikipedia/IMO 2026 —
# « List of meteor showers », 13 pluies « bright/medium » majeures).
# radiant = (ascension droite en heures, déclinaison en degrés) au pic
# zhr = Zenithal Hourly Rate de référence (conditions parfaites)
ESSAIMS = [
    {"nom": "Quadrantides", "pic": (1, 3), "zhr": 80,
     "radiant": (15.3, 49.0), "parent": "Astéroïde (196256) 2003 EH1", "fenetre": "28/12 → 12/01"},
    {"nom": "Lyrides", "pic": (4, 22), "zhr": 18,
     "radiant": (18.1, 34.0), "parent": "Comète Thatcher (C/1861 G1)", "fenetre": "14 → 30 avril"},
    {"nom": "Eta Aquarides", "pic": (5, 6), "zhr": 50,
     "radiant": (22.5, -1.0), "parent": "Comète de Halley (1P)", "fenetre": "19 avril → 28 mai"},
    {"nom": "Delta Aquarides du Sud", "pic": (7, 31), "zhr": 25,
     "radiant": (22.7, -16.0), "parent": "Comète P/2008 Y12 (SOHO)", "fenetre": "12 juillet → 23 août"},
    {"nom": "Alpha Capricornides", "pic": (7, 31), "zhr": 5,
     "radiant": (20.5, -10.0), "parent": "Comète 169P/NEAT", "fenetre": "3 juillet → 15 août"},
    {"nom": "Perséides", "pic": (8, 13), "zhr": 100,
     "radiant": (3.2, 58.0), "parent": "Comète Swift-Tuttle (109P)", "fenetre": "17 juillet → 24 août"},
    {"nom": "Draconides", "pic": (10, 9), "zhr": 5,
     # Retour 11/10 : absent d'origine — pluie du 8-9 oct, radiant HAUT
     # (Draco, bien visible depuis la France, pic en SOIRÉE pas tard nuit).
     # Outbursts historiques (1933, 1946, 1998, 2005, 2011, 2025) : à
     # suivre chaque année — ZHR de base faible mais VARIABLE.
     "radiant": (17.5, 54.0), "parent": "Comète 21P/Giacobini-Zinner", "fenetre": "6 → 10 octobre"},
    {"nom": "Orionides", "pic": (10, 21), "zhr": 20,
     "radiant": (6.3, 16.0), "parent": "Comète de Halley (1P)", "fenetre": "2 octobre → 7 novembre"},
    {"nom": "Taurides du Sud", "pic": (11, 5), "zhr": 7,
     "radiant": (3.5, 15.0), "parent": "Comète 2P/Encke", "fenetre": "20 septembre → 20 novembre"},
    {"nom": "Taurides du Nord", "pic": (11, 12), "zhr": 5,
     "radiant": (3.9, 22.0), "parent": "Astéroïde 2004 TG10", "fenetre": "20 octobre → 10 décembre"},
    {"nom": "Léonides", "pic": (11, 17), "zhr": 15,
     "radiant": (10.1, 22.0), "parent": "Comète Tempel-Tuttle (55P)", "fenetre": "6 → 30 novembre"},
    {"nom": "Géminides", "pic": (12, 14), "zhr": 150,
     "radiant": (7.5, 33.0), "parent": "Astéroïde (3200) Phaéthon", "fenetre": "4 → 20 décembre"},
    {"nom": "Ursides", "pic": (12, 22), "zhr": 10,
     "radiant": (14.5, 76.0), "parent": "Comète Tuttle (8P)", "fenetre": "17 → 26 décembre"},
]

# Demande 16/11 : UNE seule annonce, le matin du jour J à 09:00 (Paris).
# Plus de J-30/J-7 ni de J-1 à 03:00 : le lecteur doit lire « CETTE NUIT »
# le matin, pas découvrir un « SIGNAL IMMINENT » au milieu de la nuit.
PALIERS_METEORES = [("matin", None)]

# En dessous de ce ZHR, pas d'alerte (flood inutile) — sauf pluies de
# « spécialistes » à radiant haut et outbursts historiques (Draconides,
# Taurides : ZHR de base faible mais VARIABLE — les Draconides 2025 ont
# atteint ZHR 400 quelques heures, retour 11/10 : elles sont annoncées).
ZHR_MIN_ALERTE = 5


def pic_de_lannee(essaim: dict, annee: int) -> datetime:
    """Ancre technique du pic à 02h00 UTC, jamais affichée comme heure exacte.

    Les calendriers IMO donnent une date de maximum, pas une heure précise :
    le maximum réel varie de plusieurs heures. Cette ancre sert uniquement
    à dater la nuit et à calculer la Lune/le radiant ; les cartes disent
    explicitement que l'heure exacte n'est pas connue.
    """
    mois, jour = essaim["pic"]
    return datetime(annee, mois, jour, 2, 0, tzinfo=timezone.utc)


def prochains_pics(nb_jours: int = 35) -> list[dict]:
    """Les pics à venir dans la fenêtre (année courante + suivante)."""
    now = datetime.now(timezone.utc)
    resultats = []
    for annee in (now.year, now.year + 1):
        for essaim in ESSAIMS:
            pic = pic_de_lannee(essaim, annee)
            if 0 <= (pic - now).total_seconds() / 86400 <= nb_jours:
                resultats.append({"essaim": essaim, "pic": pic})
    return sorted(resultats, key=lambda r: r["pic"])


# ══════════════════════════════════════════════════════════════════
# 3.3.2 — Gêne lunaire + heure optimale (calculs Skyfield)
# ══════════════════════════════════════════════════════════════════

def gene_lunaire(pic_utc: datetime) -> dict:
    """Illumination de la Lune au pic → verdict FR."""
    phase = phase_lunaire(pic_utc)
    illum = phase["illumination_pct"]
    if illum < 10:
        verdict = "Nulle — conditions idéales"
    elif illum < 35:
        verdict = "Faible"
    elif illum < 65:
        verdict = "Moyenne — privilégier les heures sans Lune"
    elif illum < 90:
        verdict = "Forte — ciel dégradé"
    else:
        verdict = "Très forte (Lune quasi pleine) — nuit très dégradée"
    return {
        "illumination_pct": illum,
        "phase": phase["nom"],
        "verdict": verdict,
    }


def _hauteur_radiant(essaim: dict, quand_utc: datetime) -> float:
    """Hauteur (deg) du radiant vu du site principal, à un instant donné."""
    from skyfield.api import Star

    eph, ts = _get_ephemerides(), _get_ts()
    ad_h, dec_deg = essaim["radiant"]
    etoile = Star(ra_hours=ad_h, dec_degrees=dec_deg)
    obs = (eph["earth"] + get_lieu(cle_principale())).at(ts.from_datetime(quand_utc))
    alt, _az, _d = obs.observe(etoile).apparent().altaz()
    return float(alt.degrees)


def _fenetre_optimale(essaim: dict, pic_utc: datetime) -> list[datetime] | None:
    """Plus longue plage où radiant ≥ 30° ET Soleil ≤ −12° (nuit noire).

    Balayage de 18h (veille du pic) à 10h (lendemain), pas 30 min.
    """
    eph, ts = _get_ephemerides(), _get_ts()
    soleil = eph["sun"]
    obs_base = eph["earth"] + get_lieu(cle_principale())
    debut = (pic_utc - timedelta(days=1)).replace(hour=18, minute=0)

    points = []
    for i in range(33):  # 18h J-1 → 10h J+1
        dt = debut + timedelta(minutes=30 * i)
        t = ts.from_datetime(dt)
        alt_soleil = obs_base.at(t).observe(soleil).apparent().altaz()[0].degrees
        alt_radiant = _hauteur_radiant(essaim, dt)
        points.append((dt, alt_radiant >= 30.0 and alt_soleil <= -12.0))

    meilleure, courante = [], []
    for dt, ok in points:
        if ok:
            courante.append(dt)
        else:
            if len(courante) > len(meilleure):
                meilleure = courante
            courante = []
    if len(courante) > len(meilleure):
        meilleure = courante

    if not meilleure:
        return None
    return [meilleure[0], meilleure[-1]]


def heure_optimale(essaim: dict, pic_utc: datetime) -> str:
    """Fenêtre d'observation en heure de Paris, ou verdict si aucune."""
    fenetre = _fenetre_optimale(essaim, pic_utc)
    if not fenetre:
        return "Radiant bas ou aube — observer en fin de nuit quand même"
    debut = fenetre[0].astimezone(PARIS)
    fin = fenetre[-1].astimezone(PARIS)
    fmt = lambda dt: f"{dt.hour}h{dt.minute:02d}"
    if fenetre[-1].day != fenetre[0].day:
        return f"nuit du {fenetre[0].day} au {fenetre[-1].day}, {fmt(debut)} → {fmt(fin)}"
    return f"{fmt(debut)} → {fmt(fin)}"


_MOIS_FR = (
    "janvier", "février", "mars", "avril", "mai", "juin",
    "juillet", "août", "septembre", "octobre", "novembre", "décembre",
)


def _debut_nuit_du_pic(pic: datetime) -> datetime:
    """Jour civil (Paris) où commence la nuit du maximum."""
    local = pic.astimezone(PARIS)
    return local if local.hour >= 12 else local - timedelta(days=1)


def _echeance_annonce_matin(pic: datetime) -> datetime:
    """09:00 Paris le matin du jour où commence la nuit du pic.

    Pour un maximum à 02:00 UTC (03:00 Paris), c'est donc le matin de la
    veille civile : le message annonce la nuit À VENIR, pas la nuit passée.
    """
    return _debut_nuit_du_pic(pic).replace(
        hour=9, minute=0, second=0, microsecond=0
    )


def _nuit_du_pic(pic: datetime) -> str:
    """« du 12 au 13 août » — la nuit, jamais l'heure (demande 05/11).

    Le pic est daté en UTC ; on raisonne en heure de Paris. Un maximum
    après midi ouvre la nuit du jour même, un maximum du matin appartient
    à la nuit qui a commencé la veille (04h00 Paris le 13 = nuit du 12).
    """
    debut = _debut_nuit_du_pic(pic)
    fin = debut + timedelta(days=1)

    def jour(dt: datetime) -> str:
        return f"{dt.day}er" if dt.day == 1 else str(dt.day)

    if debut.month == fin.month:
        return f"du {jour(debut)} au {jour(fin)} {_MOIS_FR[debut.month - 1]}"
    return (
        f"du {jour(debut)} {_MOIS_FR[debut.month - 1]} "
        f"au {jour(fin)} {_MOIS_FR[fin.month - 1]}"
    )


# ══════════════════════════════════════════════════════════════════
# Fiche + embed (réf figée, conforme aux autres modules)
# ══════════════════════════════════════════════════════════════════

def construire_fiche(essaim: dict, pic: datetime) -> dict:
    gene = gene_lunaire(pic)
    return {
        "nom": essaim["nom"],
        "pic_utc": pic.isoformat(),
        "zhr": essaim["zhr"],
        "fenetre": essaim["fenetre"],
        "parent": essaim["parent"],
        "gene_lunaire": gene["verdict"],
        "illumination_pct": gene["illumination_pct"],
        "phase_lune": gene["phase"],
        "nuit": _nuit_du_pic(pic),
        # Ref clé primaire (retour 07/10) : slug de l'essaim + heure du pic
        # (l'ancien "MET-{jour}-MET" ne disait rien de l'essaim lui-même).
        "ref_id": ref_evenement(
            "meteores", pic, slug_discriminant(essaim["nom"]) or "MET"
        ),
    }


def construire_embed(fiche: dict, palier: str | None = None) -> dict:
    pic = datetime.fromisoformat(fiche["pic_utc"])
    matin = palier == "matin"
    timestamp_text = None
    if matin:
        timestamp_text = (
            "Annonce du matin — la pluie se déroule dans la nuit à venir"
        )
    elif palier:
        # Ancien palier éventuellement encore présent en BDD : il ne doit
        # plus jamais produire un « SIGNAL IMMINENT » nocturne. Le cycle
        # le supprime avant envoi ; ce repli évite seulement un crash.
        timestamp_text = f"Rappel {palier}"

    builder = meteor_embed(
        shower_name=fiche["nom"],
        peak_date=fiche.get("nuit") or _nuit_du_pic(pic),
        meteors_per_hour=f"{fiche['zhr']} (ZHR de référence, non garanti)",
        moon_interference=(
            f"{fiche['gene_lunaire']} — Lune : {fiche['phase_lune']} "
            f"({fiche['illumination_pct']:.0f} %)"
        ),
        parent_body=fiche["parent"],
        peak_uncertainty=(
            "Date de maximum de référence ; l'heure exacte varie de plusieurs "
            "heures et le ZHR n'est pas une prévision. Certains essaims ont "
            "un ou plusieurs corps parents complexes."
        ),
        narrative=(
            f"**CETTE NUIT** — la pluie des {fiche['nom']} atteint son "
            f"maximum dans la nuit {fiche.get('nuit') or _nuit_du_pic(pic)}. "
            "Levez les yeux : le ciel va scintiller jusqu'au petit matin."
            if matin else None
        ),
        titre=(
            f"🌠 CETTE NUIT — PLUIE DE MÉTÉORES : {fiche['nom'].upper()}"
            if matin else None
        ),
        timestamp_text=timestamp_text,
        ref_id=fiche.get("ref_id"),
        # L'annonce du matin est une invitation, pas une alerte d'urgence.
        imminent=False,
        attention=0,
    )
    return builder.to_dict()


def _paliers_depuis(pic_utc: datetime, zhr: float | None = None) -> list[tuple[str, str]]:
    """Une seule échéance : l'annonce du matin, si elle est encore future.

    `zhr` reste accepté pour compatibilité avec les appels existants ; la
    règle ne dépend plus de la force de la pluie.
    """
    echeance = _echeance_annonce_matin(pic_utc)
    if echeance <= datetime.now(timezone.utc):
        return []
    # Stockage UTC comme TOUS les paliers : get_paliers_a_envoyer compare
    # des chaînes ISO, un offset Paris (+01/+02) décalerait l'envoi d'une
    # ou deux heures.
    return [("matin", echeance.astimezone(timezone.utc).isoformat())]


def _resynchroniser_annonce_matin(event_id: int, pic: datetime) -> int:
    """Retire les anciens paliers non envoyés et programme l'annonce matin.

    Appelé à chaque cycle pour les événements déjà en base. Les paliers
    déjà envoyés restent dans l'historique ; seuls les rappels qui
    pourraient encore partir (30j/7j/1j) sont supprimés. Si 09:00 est
    passé, on n'ajoute rien : jamais d'annonce tardive.
    """
    paliers = db.get_paliers_par_event(event_id)
    a_matin = any(p.get("palier") == "matin" for p in paliers)
    for palier in paliers:
        if palier.get("palier") != "matin" and not palier.get("envoye"):
            db.supprimer_palier(palier["id"])

    echeance = _echeance_annonce_matin(pic)
    if a_matin or echeance <= datetime.now(timezone.utc):
        return 0
    db.creer_palier(
        event_id, "matin", echeance.astimezone(timezone.utc).isoformat()
    )
    return 1


# ══════════════════════════════════════════════════════════════════
# Cycle principal — création silencieuse + alertes aux échéances
# ══════════════════════════════════════════════════════════════════

def run_meteores(dry_run: bool = False) -> int:
    """1) Nouveaux pics à venir → création + paliers. 2) Échéances atteintes → envoi."""
    actions = 0

    # ── 1) Pics détectés dans la fenêtre ──────────────────────────
    for candidat in prochains_pics():
        essaim, pic = candidat["essaim"], candidat["pic"]
        if essaim["zhr"] < ZHR_MIN_ALERTE:
            continue

        external_id = f"{essaim['nom']}-{pic.strftime('%Y%m%d')}"
        existant = db.get_event_par_source("imo", external_id)
        if existant:
            # Migration douce : un événement créé avant la règle du matin
            # peut encore porter 30j/7j/1j non envoyés. On les retire pour
            # qu'aucun rappel de 03:00 ne parte, puis on ajoute l'annonce
            # de 09:00 si elle est encore devant nous.
            if existant.get("date_evenement"):
                _resynchroniser_annonce_matin(existant["id"], pic)
            continue

        # 5.2.1 : en dry-run, rien envoyé ET rien créé en BDD
        if dry_run:
            fiche = construire_fiche(essaim, pic)
            fiche["heure_optimale"] = heure_optimale(essaim, pic)
            logger.info(
                "[DRY-RUN] Essaim %s — pic %s — %s",
                essaim["nom"], pic.strftime("%d/%m"), fiche["gene_lunaire"],
            )
            actions += 1
            continue

        fiche = construire_fiche(essaim, pic)
        fiche["heure_optimale"] = heure_optimale(essaim, pic)

        event_id = db.creer_event(
            categorie="meteores",
            titre=f"Pluie de météores — {essaim['nom']}",
            sous_categorie="pluie_principale",
            description=f"ZHR {essaim['zhr']} — pic {pic.strftime('%d/%m')}",
            date_evenement=fiche["pic_utc"],
            statut="a_venir",
            donnees_brutes=fiche,
            source="imo",
            external_id=external_id,
        )
        paliers = _paliers_depuis(pic, zhr=essaim["zhr"])
        if paliers:
            db.creer_paliers_multiples(event_id, paliers)
        logger.info(
            "Essaim enregistré : %s (%d palier(s)) — %s",
            essaim["nom"], len(paliers), fiche["pic_utc"],
        )
        # Mouvement discret (demande 29/09) : trace #logs regroupée
        from sentinelle.core.journal_silencieux import noter_mouvement_discret

        noter_mouvement_discret(
            "meteores",
            f"Essaim {essaim['nom']} (ZHR {essaim['zhr']}) — pic le "
            f"{pic.strftime('%d/%m/%Y')} — {len(paliers)} rappel(s) programmé(s)",
            "meteores",
        )
        actions += 1

    # ── 2) Échéances atteintes (moteur partagé 1.5) ───────────────
    now = datetime.now(timezone.utc)
    for palier_row in db.get_paliers_a_envoyer(now.isoformat()):
        event = db.get_event(palier_row["event_id"])
        if not event or event["categorie"] != "meteores":
            continue
        if palier_row["palier"] != "matin":
            # Filet de sécurité : un ancien palier dû ne doit JAMAIS être
            # envoyé, même si l'événement n'était plus dans la fenêtre de
            # resynchronisation. En dry-run, on ne modifie pas la BDD.
            if not dry_run:
                db.supprimer_palier(palier_row["id"])
            continue
        if event["statut"] != "a_venir":
            db.marquer_palier_envoye(palier_row["id"])
            continue

        fiche = event["donnees_brutes"]
        if isinstance(fiche, str):
            import json

            fiche = json.loads(fiche)
        payload = construire_embed(fiche, palier=palier_row["palier"])

        # 5.2.1 : le dry-run n'envoie rien mais montre ce qui partirait
        if dry_run:
            logger.info(
                "[DRY-RUN] Palier %s pour %s",
                palier_row["palier"], event["titre"],
            )
            actions += 1
            continue

        import asyncio

        message_id = asyncio.run(
            discord_sender.send_embed(
                "meteores",
                payload,
                subcategory=None,
                # Palier = publication distincte ; le texte, lui, peut être
                # corrigé sans rouvrir un rejeu incertain.
                identite_rejeu=f"meteores:{event['id']}:{palier_row['palier']}",
            )
        )
        if message_id:
            db.enregistrer_message_discord(
                event["id"], palier_row["palier"], message_id, "meteores"
            )
            db.marquer_palier_envoye(palier_row["id"])
            actions += 1
            logger.info(
                "Alerte %s envoyée : %s", palier_row["palier"], event["titre"]
            )

    # Journal silencieux : le lot de créations discrètes part en UN message
    from sentinelle.core.journal_silencieux import flush

    flush("meteores", dry_run=dry_run)

    # Réveils à l'échéance exacte (fix 01/10) : annonce du matin à 09:00
    # Paris, ou rattrapage par le cron suivant si le service était arrêté.
    from sentinelle.core.scheduler import programmer_reveils_categorie

    programmer_reveils_categorie("meteores", "meteores")

    return actions
