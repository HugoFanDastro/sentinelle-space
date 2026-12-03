"""
📡 SENTINELLE SPATIALE — Module GÉOCROISEURS (2.3)

Source : JPL CNEOS Close-Approach Data API (cad.api, sans clé).
Critère validé (specs 4.10) : distance d'approche < 1 distance lunaire (LD).
Infos : taille estimée (depuis la magnitude absolue H), vitesse, distance,
date du passage au plus près — + période orbitale via SBDB (bonus retour
utilisateur).
Envoi TEMPS RÉEL (specs 7 : "imprévisibles → dès détection"), anti-doublon
par passage (un même astéroïde peut avoir plusieurs approches).
"""

import logging
import math
from datetime import datetime, timedelta, timezone

import requests

from sentinelle.core import database as db
from sentinelle.core.discord_sender import discord_sender
from sentinelle.core.embed_templates import neo_embed
from sentinelle.core.ref_generator import ref_evenement, slug_discriminant
from sentinelle.utils.time_utils import formater_date_fr_long

logger = logging.getLogger(__name__)

CAD_URL = "https://ssd-api.jpl.nasa.gov/cad.api"
SBDB_URL = "https://ssd-api.jpl.nasa.gov/sbdb.api"

# 1 distance lunaire = 0.002569 UA (valeur CNEOS)
LD_IN_AU = 0.002569
DIST_MAX_LD = 1.0  # critère validé, specs 4.10
FENETRE_JOURS = 30  # fenêtre de veille des approches à venir

# Rappel juste avant le passage (retour utilisateur) : après l'alerte "à la
# détection" (temps réel), on re-annonce 15 min avant le survol lui-même.
PALIERS_GEO = [("T-15min", timedelta(minutes=15))]

# Encadré "Conséquences si impact" (retour utilisateur 07/10) : bornes sur le
# diamètre MAX de la gamme (albédo 0,05-0,25) — on raisonne sur le pire cas
# honnête de l'objet, jamais sur une taille optimiste.
IMPACT_SEUILS_M = (20.0, 100.0, 1000.0)

# Magnitude absolue H → diamètre estimé (albédo supposé 0.14, gamme 0.05-0.25)


def _diametre_depuis_h(h: float) -> tuple[float, float, float]:
    """(d_min, d_centre, d_max) en mètres depuis la magnitude absolue H.

    D(m) = 1329 / sqrt(albédo) × 10^(-H/5) × 1000, avec albédo 0.05-0.25
    (incertitude classique ≈ facteur 2) → gamme ×1,7 autour du centre.
    """
    d_centre = 1329 / math.sqrt(0.14) * (10 ** (-h / 5)) * 1000  # mètres
    return d_centre / 1.7, d_centre, d_centre * 1.7


def taille_depuis_h(h: float) -> str:
    """Estimation du diamètre depuis la magnitude absolue H (texte FR)."""
    try:
        d_min, _, d_max = _diametre_depuis_h(h)
        return _format_taille(d_min, d_max)
    except (TypeError, ValueError, OverflowError):
        return "Inconnue"


def _scenario_impact(h: float | None) -> str | None:
    """Encadré pédagogique des conséquences d'un impact de CET objet.

    Retour utilisateur 07/10 : "un encadré qui explique les conséquences
    que seraient un impact avec la Terre avec un astéroïde de cette
    taille". Le passage lui-même est TOUJOURS déjà calculé et sans
    contact (distance > 0 dans cad.api) — l'encadré décide un "et si".
    Aucun field si la taille est inconnue (H absent/H ≥ 90) : on ne
    raconte pas une métaphore pour un objet qu'on ne peut pas estimer.
    """
    if h is None:
        return None
    try:
        _, _, d_max = _diametre_depuis_h(float(h))
    except (TypeError, ValueError, OverflowError):
        return None
    if h >= 90:  # H par défaut de la source = taille inconnue
        return None

    if d_max < IMPACT_SEUILS_M[0]:
        scenario = (
            "il brûlerait quasi entièrement dans l'atmosphère — une belle "
            "traînée lumineuse (bolide), au plus quelques météorites au "
            "sol. Sans dégâts attendus."
        )
    elif d_max < IMPACT_SEUILS_M[1]:
        scenario = (
            "explosion en altitude (airburst) potentiellement destructrice "
            "— vitres brisées et blessés légers vers 20 m (Tcheliabinsk "
            "2013), forêt rasée sur 2 000 km² vers 50-60 m (Tunguska "
            "1908). Dégâts majeurs seulement au-dessus d'une zone peuplée."
        )
    elif d_max < IMPACT_SEUILS_M[2]:
        scenario = (
            "catastrophe régionale — cratère de 1 à 15 km, destruction sur "
            "des dizaines de kilomètres à la ronde, tsunami majeur en cas "
            "d'impact océanique. Effets régionaux, pas mondiaux."
        )
    else:
        scenario = (
            "événement mondial — cratère géant, incendies et « hiver "
            "d'impact » pendant des mois ou des années, conséquences "
            "planétaires. Jamais observé dans l'histoire humaine."
        )
    return f"Scénario hypothétique — si cet objet percutait la Terre : {scenario}"


def _format_taille(d_min: float, d_max: float) -> str:
    def fmt(v: float) -> str:
        if v < 10:
            return f"{v:.1f} m"
        if v < 1000:
            return f"{v:.0f} m"
        return f"{v / 1000:.2f} km"

    return f"{fmt(d_min)} – {fmt(d_max)}"


def _parse_date_cad(cd: str) -> datetime:
    """'2026-Oct-31 02:35' → datetime UTC aware."""
    return datetime.strptime(cd, "%Y-%b-%d %H:%M").replace(tzinfo=timezone.utc)


def _format_distance_au(dist_au: str | float) -> str:
    ld = float(dist_au) / LD_IN_AU
    return f"{ld:.2f} LD".replace(".", ",")


def _format_vitesse(v_rel_kms: str | float) -> str:
    kmh = float(v_rel_kms) * 3600
    return f"{kmh:,.0f} km/h".replace(",", " ")


def _formater_periode(jours: float) -> str:
    if jours < 400:
        return f"{jours:.0f} jours"
    return f"{jours / 365.25:.1f} ans".replace(".", ",")


# ══════════════════════════════════════════════════════════════════
# Sources externes
# ══════════════════════════════════════════════════════════════════

def fetch_approches(date_min: str, date_max: str, timeout: int = 30) -> list[dict]:
    """Approches à venir dans la fenêtre, triées par distance (cad.api)."""
    resp = requests.get(
        CAD_URL,
        params={
            "dist-max": "1LD",
            "date-min": date_min,
            "date-max": date_max,
            "sort": "dist",
            "fullname": "true",
        },
        timeout=timeout,
    )
    resp.raise_for_status()
    payload = resp.json()
    fields = payload.get("fields", [])
    rows = []
    for row in payload.get("data", []):
        rows.append(dict(zip(fields, row)))
    return rows


def fetch_sbdb(des: str, timeout: int = 30) -> dict | None:
    """Période orbitale + classe d'orbite + condition_code (SBDB, best effort)."""
    try:
        resp = requests.get(
            SBDB_URL, params={"sstr": des, "phys-par": "true"}, timeout=timeout
        )
        resp.raise_for_status()
        data = resp.json()
        periode = None
        for el in (data.get("orbit") or {}).get("elements", []):
            if el.get("name") == "per":
                periode = float(el["value"])
        objet = data.get("object") or {}
        classe = (objet.get("orbit_class") or {}).get("name")
        pha_brut = objet.get("pha")
        pha = (
            True if pha_brut is True or str(pha_brut).strip().upper() == "Y"
            else False if pha_brut is False or str(pha_brut).strip().upper() == "N"
            else None
        )
        moid = (data.get("orbit") or {}).get("moid")
        try:
            moid = float(moid) if moid not in (None, "") else None
        except (TypeError, ValueError):
            moid = None
        condition_code = (data.get("orbit") or {}).get("condition_code")
        return {
            "periode_jours": periode,
            "classe": classe,
            "condition_code": condition_code,
            "pha": pha,
            "moid_au": moid,
        }
    except (requests.RequestException, ValueError, KeyError) as e:
        logger.warning("SBDB indisponible pour %s : %s", des, e)
        return None


# ══════════════════════════════════════════════════════════════════
# Normalisation
# ══════════════════════════════════════════════════════════════════

def normaliser(approche: dict, sbdb: dict | None) -> dict:
    """Extrait les champs utiles d'une entrée cad.api."""
    des = (approche.get("des") or "?").strip()
    h_raw = approche.get("h")
    try:
        h = float(h_raw) if h_raw is not None else None
    except (TypeError, ValueError):
        h = None
    if h is not None and h >= 90:  # H manquant côté source = taille inconnue
        h = None
    # Taille texte (retour 07/10) ; h est conservé dans les données
    # brutes : l'encadré impact est reconstruit dans construire_embed,
    # y compris pour le rappel T-15min relu depuis la BDD.
    if h is None:
        taille_txt = "Inconnue"
    else:
        d_min, _, d_max = _diametre_depuis_h(h)
        taille_txt = _format_taille(d_min, d_max)

    # Distance BRUTE en UA : indispensable au seuil public strict de 0,3 LD,
    # car `distance_ld` est arrondi à 2 décimales (0,304 LD → « 0,30 LD »).
    try:
        distance_au = (
            float(approche["dist"])
            if approche.get("dist") not in (None, "")
            else None
        )
    except (TypeError, ValueError, KeyError):
        distance_au = None

    signal = "📶📶"  # orbite encore incertaine
    if sbdb and sbdb.get("condition_code") is not None:
        try:
            if int(sbdb["condition_code"]) <= 3:
                signal = "📶📶📶"  # orbite bien contrainte (calcul certain)
        except (ValueError, TypeError):
            pass

    return {
        "external_id": f"{des}|{approche.get('jd')}",
        "nom": des,
        "h": h,
        "date_utc": _parse_date_cad(approche["cd"]).isoformat(),
        "incertitude": approche.get("t_sigma_f") or None,
        "distance_ld": _format_distance_au(approche["dist"]),
        "distance_au": distance_au,
        "taille": taille_txt,
        "vitesse": _format_vitesse(approche["v_rel"]),
        "periode": _formater_periode(sbdb["periode_jours"]) if sbdb and sbdb.get("periode_jours") else None,
        "classe": (sbdb or {}).get("classe"),
        # PHA et MOID viennent de SBDB, déjà interrogé pour la période et
        # le code de condition : aucune requête supplémentaire n'est faite.
        "pha": (sbdb or {}).get("pha"),
        "moid_au": (sbdb or {}).get("moid_au"),
        "moid_ld": (
            (sbdb or {}).get("moid_au") / LD_IN_AU
            if (sbdb or {}).get("moid_au") is not None else None
        ),
        "signal_level": signal,
    }


def construire_embed(n: dict, palier: str | None = None) -> dict:
    """Payload Discord via la maquette 10 (rev.2).

    palier : None (alerte à la détection) ou "T-15min" (rappel avant
    passage) → l'horodatage devient "Rappel T-15min — passage imminent".
    """
    date_paris = formater_date_fr_long(
        datetime.fromisoformat(n["date_utc"])
    )
    # Incertitude JPL sur l'heure du passage (ex : "01:00" = ±1 h) :
    # transparence totale sur la fiabilité, cohérente avec le signal 📶.
    date_affichee = date_paris
    if n.get("incertitude") and n["incertitude"] not in ("< 00:01", ""):
        date_affichee = f"{date_paris} (±{n['incertitude']})"

    timestamp_text = (
        f"Rappel {palier} — passage imminent" if palier else None
    )

    # Référence unique par passage (retour utilisateur 29/09) — devenue
    # clé primaire (retour 07/10) : jour + HEURE du passage + slug du nom.
    # L'ancien GEO-{jour}-{slug10} aurait fait de deux passages < 1 LD du
    # même objet le même jour (et de deux noms de 10+ car. partageant le
    # même préfixe) une seule réf.
    passage = datetime.fromisoformat(n["date_utc"])

    builder = neo_embed(
        asteroid_name=n["nom"],
        approach_date=date_affichee,
        distance_ld=n["distance_ld"],
        size=n["taille"],
        velocity=n["vitesse"],
        orbital_period=n.get("periode"),
        signal_level=n.get("signal_level", "📶📶📶"),
        timestamp_text=timestamp_text,
        ref_id=ref_evenement(
            "geocroiseurs", passage, slug_discriminant(n["nom"]) or "GEO"
        ),
        # Retour utilisateur 01/10 : T-15min = unique palier, passage
        # imminent → rouge urgence + bandeau 🚨 IMMINENT.
        imminent=(palier == "T-15min"),
        # Encadré pédagogique « et si impact » (retour 07/10).
        impact_field=_scenario_impact(n.get("h")),
        pha=n.get("pha"),
        moid_au=n.get("moid_au"),
        moid_ld=n.get("moid_ld"),
    )
    return builder.to_dict()


# ══════════════════════════════════════════════════════════════════
# Cycle principal
# ══════════════════════════════════════════════════════════════════

def _envoyer(payload: dict, event_id: int, palier: str = "approche") -> bool:
    import asyncio

    message_id = asyncio.run(
        discord_sender.send_embed(
            "geocroiseurs",
            payload,
            # Identité métier : approche et rappel T-15min sont deux
            # publications distinctes du MÊME événement.
            identite_rejeu=f"geocroiseurs:{event_id}:{palier}",
        )
    )
    if message_id:
        # Fix 10/10 : graver le VRAI palier (« T-15min » pour le rappel) —
        # la veille joint alert_schedule↔posted_messages sur (event_id,
        # palier) ; une trace « approche » pour un rappel T-15min = faux
        # « alerte envoyée sans trace Discord » (2026 TL6 du 10/10).
        db.enregistrer_message_discord(event_id, palier, message_id, "geocroiseurs")
        return True
    logger.error("Échec d'envoi Discord — retry au prochain cycle")
    return False


def run_geocroiseurs(dry_run: bool = False) -> int:
    """Cycle complet (retourne le nombre d'actions Discord)."""
    now = datetime.now(timezone.utc)
    # Fenêtre débutant HIER : les approches du jour même (passées le matin)
    # sont gérées par le filtre "est_passe" ci-dessous (1.5.3).
    date_min = (now - timedelta(days=1)).strftime("%Y-%m-%d")
    date_max = (now + timedelta(days=FENETRE_JOURS)).strftime("%Y-%m-%d")

    try:
        approches = fetch_approches(date_min, date_max)
    except requests.RequestException as exc:
        logger.error("CNEOS injoignable : %s (retry au prochain cycle)", exc)
        from sentinelle.core import superviseur

        superviseur.noter_execution("geocroiseurs", "echec")
        return 0
    logger.info("CNEOS : %d approche(s) < 1 LD dans les %d jours", len(approches), FENETRE_JOURS)

    actions = 0
    for approche in approches:
        dist_au = float(approche.get("dist") or 99)
        if dist_au / LD_IN_AU >= DIST_MAX_LD:
            continue  # critère < 1 LD (sécurité, l'API devrait déjà filtrer)

        # 1.5.3 : JAMAIS d'alerte sur un passage déjà passé (le cas réel
        # 2026 SA8 : passage à 8h45 du matin, alerte à 22h48 — interdit).
        try:
            passage = _parse_date_cad(approche["cd"])
            if passage <= now:
                logger.info("Approche déjà passée, ignorée : %s (%s)", approche.get("des"), approche.get("cd"))
                continue
        except (ValueError, KeyError):
            pass

        # External_id = DÉSIGNATION + DATE DU PASSAGE (fix 15/10) : le
        # JD de l'approche se raffine à chaque relevé CNEOS (millisecondes
        # près : 2461328.500814924 → …500814789) et le même objet redevenait
        # « nouveau » à chaque cycle — constat en BDD : 2026 TP6 = 5 events
        # (publiés 4 fois) et 2026 TG9 = 3 events, chacun annoncé 2 fois à
        # des heures différentes. La clé stable est `cd` (2026-Oct-15
        # 00:01), précis à la minute et FIXE pour un passage donné — tronqué
        # au jour : même un relevé qui DÉPLACE le passage de quelques
        # minutes reste le même event.
        date_passage = _parse_date_cad(approche["cd"])
        date_passage_j = date_passage.strftime("%Y-%m-%d")
        des_propre = (approche.get("des") or "").strip()
        external_id = f"{des_propre}|{date_passage_j}"
        existe = db.get_event_par_source("cneos", external_id)
        if not existe:
            # Repli (BDD déjà polluée à l'ancien format DES|jd) : même
            # objet + même jour de passage = le MÊME passage, pas un
            # nouveau (deux passages réels à des dates différentes sont
            # rares mais restent distinguables — la clé inclut le jour).
            for e in db.get_events_par_categorie("geocroiseurs"):
                if (e["titre"].strip() == des_propre
                        and (e["date_evenement"] or "")[:10] == date_passage_j):
                    existe = e
                    break
        if existe:
            continue

        sbdb = fetch_sbdb(approche.get("des", ""))
        n = normaliser(approche, sbdb)

        payload = construire_embed(n)
        if dry_run:
            # 5.2.1 : rien envoyé, RIEN CRÉÉ en BDD non plus
            logger.info(
                "[DRY-RUN] Approche %s à %s le %s (%s)",
                n["nom"], n["distance_ld"], n["date_utc"], n["taille"],
            )
            actions += 1
            continue

        event_id = db.creer_event(
            categorie="geocroiseurs",
            titre=n["nom"],
            sous_categorie="approche_proche",
            description=f"Survol à {n['distance_ld']} (classe {n['classe'] or 'N/A'})",
            date_evenement=n["date_utc"],
            statut="a_venir",
            donnees_brutes=n,
            source="cneos",
            external_id=external_id,
        )

        # Rappel T-15min avant le passage (si encore dans le futur, 1.5.3)
        passage = datetime.fromisoformat(n["date_utc"])
        echeance = passage - timedelta(minutes=15)
        if echeance > now:
            db.creer_palier(event_id, "T-15min", echeance.isoformat())

        if _envoyer(payload, event_id):
            actions += 1
            logger.info(
                "Alerte géocroiseur envoyée : %s à %s", n["nom"], n["distance_ld"]
            )
        else:
            # Fix 01/10 : envoi Discord échoué → on EFFACE l'event pour
            # que le prochain cycle le recrée et retente réellement
            # (sinon l'anti-doublon par external_id bloquait l'alerte
            # à jamais : « retry au prochain cycle » qui ne retry jamais).
            db.supprimer_event(event_id)

    # ── Rappels T-15min dont l'échéance est atteinte ──
    for palier_row in db.get_paliers_a_envoyer(now.isoformat()):
        event = db.get_event(palier_row["event_id"])
        if not event or event["categorie"] != "geocroiseurs":
            continue
        if event["statut"] != "a_venir":
            db.marquer_palier_envoye(palier_row["id"])
            continue

        l = event["donnees_brutes"] or {}
        payload = construire_embed(l, palier=palier_row["palier"])
        if dry_run:
            logger.info("[DRY-RUN] Rappel %s pour %s", palier_row["palier"], event["titre"])
            actions += 1
            continue

        if _envoyer(payload, event["id"], palier=palier_row["palier"]):
            db.marquer_palier_envoye(palier_row["id"])
            actions += 1
            logger.info("Rappel %s envoyé : %s", palier_row["palier"], event["titre"])

    # Réveils à l'échéance exacte des paliers T-15min (fix 01/10) : le
    # cron */2 ne tombe DANS la fenêtre T-15 → T-0 qu'une fois sur 8 —
    # le rappel « passage imminent » partait presque toujours trop tard
    # (ou pas du tout). One-shot à l'échéance exacte + poll en filet.
    from sentinelle.core.scheduler import programmer_reveils_categorie

    programmer_reveils_categorie("geocroiseurs", "geocroiseurs")

    # Les survols passés passent en "termine" (rien à confirmer, cf. specs)
    conn = db.get_connection()
    rows = conn.execute(
        """
        SELECT id FROM events
        WHERE categorie = 'geocroiseurs' AND statut = 'a_venir'
          AND date_evenement < ?
        """,
        (now.isoformat(),),
    ).fetchall()
    conn.close()
    for row in rows:
        db.maj_event(row["id"], statut="termine")

    return actions
