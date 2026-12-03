"""
Sentinelle Spatiale — Gestionnaire de retries générique (1.7.3)

Pour TOUTE requête externe en échec transitoire (IA saturée 503, API qui
timeout…), un module peut :
  1. annoncer le retard dans SON salon — `annoncer_retard(categorie, ...)`
  2. faire replanifier l'exécution par le scheduler actif —
     `planifier_retry(module, cible, date_annoncee)`
  3. quand la livraison finit par aboutir après un retard annoncé,
     apposer la note de retard sur le message — `note_retard(retry_id)`

Chaque avis de retard porte un identifiant (ex : "apod-20260928") stocké
dans source_state : si le module aboutit APRÈS avoir annoncé un retard,
la note "⏳ Livré avec X min de retard (prévu à HHhMM)" est ajoutée à
l'embed. Si l'envoi arrive AVANT l'heure annoncée, l'avis est simplement
nettoyé (aucune note).
"""

import logging
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sentinelle.core import database as db

logger = logging.getLogger(__name__)

RETRY_DELAI_MIN = 10
RETRY_MAX_PAR_REQUETE = 4  # au-delà : le prochain cron reprendra normalement

# Demande 03/10 : le retry générique est passé de 30 min × 3 à 10 min × 4.
# Couverture quasi identique (60 min avant, 50 min maintenant) mais en
# tentatives PLUS RAPPROCHÉES : un service de traduction saturé qui se
# libère à T+2 min est relancé à T+10 au lieu de T+30. Le cron du module,
# lui, est maintenant bien plus espacé (budget API) — c'est le retry
# rapide qui compense ce desserrage.
#
# `apod` et `lancements` n'utilisent PAS cette constante (chaîne APOD
# dédiée, cf. modules/apod/main.py ; throttle LL2 pour les lancements) :
# leurs délais sont pilotés ailleurs et par le budget API.


def _cle(retry_id: str) -> str:
    return f"retry:{retry_id}"


# ── État des retards (source_state, clé "retry:<id>") ────────────

def retard_annonce(retry_id: str) -> dict | None:
    state = db.charger_state(_cle(retry_id))
    return state.get("donnees_etat") if state else None


def _marquer_retard(retry_id: str, prevu_iso: str, categorie: str, nb: int) -> None:
    db.sauvegarder_state(
        module=_cle(retry_id),
        dernier_id_traite=str(nb),
        donnees_etat={
            "prevu": prevu_iso,
            "categorie": categorie,
            "tentatives": nb,
        },
    )


def _nettoyer_retard(retry_id: str) -> None:
    db.sauvegarder_state(module=_cle(retry_id), donnees_etat=None)


def tentatives(retry_id: str) -> int:
    info = retard_annonce(retry_id)
    return int(info.get("tentatives", 0)) if info else 0


def compteur_increment(retry_id: str, prevu_iso: str) -> int:
    """Incrémente le compteur de tentatives d'une chaîne de retry
    (demande 01/10 : la chaîne APOD compte elle-même ses essais sans
    passer par annoncer_retard, qui posterait un avis dans le salon).
    Retourne le nouveau compteur."""
    nb = tentatives(retry_id) + 1
    _marquer_retard(retry_id, prevu_iso, "logs", nb)
    return nb


def marquer_abandon(retry_id: str, nb: int) -> None:
    """Fige une chaîne de retry ABANDONNÉE (retour 02/10 : flood ABANDON).

    L'ancien abandon (apod/main._gerer_echec_api) postait l'alerte puis
    retournait SANS toucher à l'état : `tentatives=12` + `prevu`
    persistaient → chaque redémarrage ré-armait la chaîne deux fois
    (reprendre_retries_en_attente +RETRY_DELAI_MIN ET rattrapage_crons_manques
    replay immédiat de la date jamais gravée) → chaque échec re-postait
    l'ABANDON (×5 le 02/10).

    Désormais l'état garde `tentatives` + flag `abandon` mais SANS
    `prevu` :
      - reprendre_retries_en_attente ne re-planifie plus (pas de prevu) ;
      - le module court-circuite tout nouvel échec (pas de 2ᵉ alerte) ;
    Le retry_id portant la DATE (ex. apod-20261001), la chaîne du
    lendemain repart naturellement neuve. Si la livraison finit par
    aboutir (rattrapage d'une date réparée par NASA), note_retard
    nettoie l'état et l'image part normalement."""
    db.sauvegarder_state(
        module=_cle(retry_id),
        dernier_id_traite=str(nb),
        donnees_etat={"tentatives": nb, "abandon": True},
    )


# ── 1. Avis de retard dans le salon concerné ─────────────────────

def annoncer_retard(
    webhook_url: str,
    retry_id: str,
    titre_evenement: str,
    raison: str,
) -> str | None:
    """Poste l'avis de retard dans le salon du module et programme le retry.

    Retourne l'heure annoncée ("HHhMM") ou None si l'avis n'a pas pu partir.
    """
    now_paris = datetime.now(ZoneInfo("Europe/Paris"))
    retry_at = now_paris + timedelta(minutes=RETRY_DELAI_MIN)
    heure = f"{retry_at.hour}h{retry_at.minute:02d}"

    nb = tentatives(retry_id) + 1
    avis = {
        "embeds": [
            {
                "title": f"⏳ {titre_evenement} EN RETARD",
                "description": (
                    "📡 SIGNAL DÉTECTÉ · ANOMALIE SYSTÈME · 📶\n\n"
                    f"{raison}\n\n**Nouvelle tentative à ~{heure} "
                    "(heure de Paris)**. L'antenne reste braquée sur le ciel."
                ),
                "color": 0x808080,
                "footer": {"text": f"SENTINELLE SPATIALE · retry {nb}/{RETRY_MAX_PAR_REQUETE}"},
            }
        ]
    }

    envoye = False
    try:
        import requests

        resp = requests.post(webhook_url, json=avis, timeout=30)
        envoye = resp.status_code in (200, 204)
    except Exception:
        logger.warning("Avis de retard non envoyé (%s)", retry_id)

    # On ne note l'état que si l'avis est parti (sinon rien à "rattraper")
    if envoye:
        _marquer_retard(
            retry_id, retry_at.isoformat(), webhook_url, min(nb, RETRY_MAX_PAR_REQUETE)
        )
        planifier_retry(retry_id, retry_at)
        return heure
    return None


# ── 2. Replanification auprès du scheduler actif ─────────────────

def planifier_retry(
    retry_id: str,
    retry_at: datetime,
    kwargs_module: dict | None = None,
) -> bool:
    """Demande au scheduler actif (s'il tourne) de relancer le module.

    Le module est relancé via son entrée dans sentinelle.main.MODULES
    (aucune dépendance circulaire à l'import : résolue à l'appel).
    kwargs_module : arguments supplémentaires pour le runner — ex
    {"date": "2026-10-01"} pour ÉPINGLER l'APOD du jour (demande 01/10 :
    sans épinglage, un retry passé minuit aurait fetché le jour suivant).
    """
    try:
        import sentinelle.main as entry
        from sentinelle.core import scheduler as scheduler_mod
        from sentinelle.core.scheduler import AlertScheduler

        # Fix 01/10 : référence lue dans core.scheduler (voir le commentaire
        # là-bas) — sentinelle.main.SCHEDULER_ACTIF était invisible en mode
        # `python -m` (double import du module __main__).
        scheduler = scheduler_mod.SCHEDULER_ACTIF
        if not isinstance(scheduler, AlertScheduler) or not scheduler.scheduler.running:
            logger.info("Scheduler non actif : le retry passera par le prochain cron")
            return False

        module = retry_id.split("-", 1)[0]  # "apod-20260928" -> "apod"
        if module not in entry.MODULES:
            logger.warning("Retry impossible : module '%s' inconnu", module)
            return False

        job_id = f"retry_{retry_id}"
        if scheduler.get_job(job_id):
            return True  # déjà planifié

        def _job():
            import asyncio

            if kwargs_module:
                entry.MODULES[module](dry_run=False, **kwargs_module)
            else:
                entry.MODULES[module](dry_run=False)

        scheduler.schedule_one_time_task(
            module_name=module, task_func=_job, run_at=retry_at, task_id=job_id
        )
        logger.info("Retry %s planifié à %s", retry_id, retry_at.isoformat())
        return True
    except Exception:
        logger.exception("Planification du retry %s impossible", retry_id)
        return False


# ── 3. Note de retard sur le message livré ───────────────────────

def reprendre_retries_en_attente() -> int:
    """Replanifie les chaînes de retry laissées en attente par un
    redémarrage du service (demande 01/10 : l'APOD échoué pendant le
    cycle initial — scheduler pas encore actif — devait attendre le cron
    du LENDEMAIN ; désormais l'état persiste en BDD et la reprise se fait
    au démarrage suivant).

    Retourne le nombre de retries replanifiés. Appelé après
    scheduler.start() dans main.run_scheduler ; jamais bloquant.
    """
    import re as _re

    from sentinelle.core.database import get_connection

    try:
        conn = get_connection()
        rows = conn.execute(
            "SELECT module FROM source_state WHERE module LIKE 'retry:%'"
        ).fetchall()
        conn.close()
    except Exception:
        logger.exception("Reprise des retries : lecture BDD impossible")
        return 0

    replanifies = 0
    for row in rows:
        module_cle = row[0]
        retry_id = _re.sub("^retry:", "", module_cle)
        info = retard_annonce(retry_id)
        if not info or not info.get("prevu"):
            continue
        try:
            prevu = datetime.fromisoformat(info["prevu"])
        except (ValueError, TypeError):
            continue
        if prevu < datetime.now(ZoneInfo("Europe/Paris")):
            prevu = datetime.now(ZoneInfo("Europe/Paris")) + timedelta(
                minutes=RETRY_DELAI_MIN
            )
        # Fix 01/10 (T+6) : l'APOD ÉPINGLE SA DATE via kwargs_module — sans
        # réapplication ici, une reprise après redémarrage fetcherait le
        # jour J+1 (l'API renvoie par défaut le jour UTC courant), et
        # l'image du jour serait perdue. Format : "apod-YYYYMMDD".
        kwargs_module = None
        if _re.fullmatch(r"apod-\d{8}", retry_id):
            date_cible = (
                f"{retry_id[5:9]}-{retry_id[9:11]}-{retry_id[11:13]}"
            )
            kwargs_module = {"date": date_cible}
        if planifier_retry(retry_id, prevu, kwargs_module=kwargs_module):
            replanifies += 1
            logger.info(
                "🔁 Retry %s repris après redémarrage (à %s)",
                retry_id, prevu.isoformat(),
            )
    return replanifies


def retry_ids_abandonnes() -> list[str]:
    """Chaînes de retry FERMÉES sur abandon (retry_id, sans préfixe).

    Base du rattrapage de backlog APOD (02/10) : une date abandonnée
    n'est plus relancée par la chaîne (c'est ce qui a mis fin au flood
    « ABANDON »), mais elle reste listée ici tant qu'elle n'a pas été
    livrée — dès qu'un APOD repart, le module draine ces dates avec
    une note de retard en jours.
    """
    from sentinelle.core.database import get_connection

    try:
        conn = get_connection()
        rows = conn.execute(
            "SELECT module FROM source_state WHERE module LIKE 'retry:%'"
        ).fetchall()
        conn.close()
    except Exception:
        logger.exception("Chaînes abandonnées : lecture BDD impossible")
        return []
    abandonnes = []
    for row in rows:
        retry_id = re.sub("^retry:", "", row[0])
        if (retard_annonce(retry_id) or {}).get("abandon"):
            abandonnes.append(retry_id)
    return abandonnes


def note_retard(
    retry_id: str,
    date_cible: str | None = None,
    dry_run: bool = False,
) -> str | None:
    """Note à ajouter à l'embed livré, ou None si pas de retard annoncé.

    - livraison AVANT l'heure annoncée → None (avis nettoyé)
    - livraison APRÈS → "⏳ Livré avec X min de retard (prévu à HHhMM)"
    - chaîne ABANDONNÉE livrée tardivement (rattrapage de backlog) →
      "⏳ Livré avec N jour(s) de retard — l'API était indisponible le JJ/MM"

    dry_run=True (5.2.1) : la note est calculée pour l'affichage MAIS
    l'état n'est jamais nettoyé — un dry-run n'a AUCUN effet de bord
    (bug réel 02/10 : le nettoyage effaçait l'entrée du backlog).
    """
    info = retard_annonce(retry_id)
    if not info:
        return None

    def nettoyer() -> None:
        if not dry_run:
            _nettoyer_retard(retry_id)

    # Retour 02/10 : livraison tardive d'une date abandonnée → note en
    # JOURS sur la date de l'APOD. L'ancien chemin levait un KeyError
    # sur 'prevu' (absent d'un abandon) et renvoyait None : le
    # rattrapage partait sans jamais expliquer le retard au lecteur.
    if info.get("abandon"):
        nettoyer()
        if not date_cible:
            return None
        try:
            d = datetime.strptime(date_cible, "%Y-%m-%d").date()
        except (TypeError, ValueError):
            return None
        jours = (datetime.now(ZoneInfo("Europe/Paris")).date() - d).days
        if jours <= 0:
            return None
        return (
            f"⏳ Livré avec {jours} jour{'s' if jours > 1 else ''} de retard — "
            f"l'API était indisponible le {d.day:02d}/{d.month:02d}"
        )

    try:
        prevu = datetime.fromisoformat(info["prevu"])
        now_paris = datetime.now(ZoneInfo("Europe/Paris"))
        prevu_local = prevu.astimezone(ZoneInfo("Europe/Paris"))

        if now_paris <= prevu_local:
            nettoyer()
            return None

        # Fix 01/10 : le retard annoncé doit correspondre à l'heure
        # affichée (« prévu à HHhMM » = l'heure du retry). L'ancien
        # « + RETRY_DELAI_MIN » gonflait la note de 30 min d'office (désormais 10).
        minutes = int((now_paris - prevu_local).total_seconds() // 60)
        note = (
            f"⏳ Livré avec ~{minutes} min de retard "
            f"(prévu à {prevu_local.hour}h{prevu_local.minute:02d})"
        )
        nettoyer()
        return note
    except (ValueError, KeyError):
        nettoyer()
        return None
