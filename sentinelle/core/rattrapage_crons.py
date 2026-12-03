"""
Sentinelle Spatiale — Rattrapage des crons ratés pendant un arrêt (01/10)

Un créneau raté pendant que le bot était éteint était perdu
pour toujours : le journal spatial de 20h du jour J n'est jamais parti
(mission lancée à 21h42), la veille 💓 non plus. Désormais :

  1. chaque tir cron d'un module « éditorial » est GRAVÉ en BDD
     (clé `cron_lance:<module>`) quand il aboutit — `tache_marquee()`
     enrobe la tâche schedulée ;
  2. au démarrage, `rattraper_crons_manques()` rejoue UNE FOIS tout
     créneau dû et non gravé (apod : avec la date du créneau raté
     épinglée) ;
  3. premier lancement : simple pose des marqueurs (graine) — les
     créneaux passés AVANT le déploiement sont considérés livrés,
     jamais rejoués en rafale.

Candidats : les modules à message quotidien (un créneau raté = un
message perdu). Les scanners d'alertes (lancements, aurores, transits…)
en sont exclus : leur prochain passage suffit, rien n'est « perdu ».
"""

import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from apscheduler.triggers.cron import CronTrigger

from sentinelle.core import database as db
from sentinelle.core.scheduler import jour_cron_vers_aps

logger = logging.getLogger(__name__)

TZ_PARIS = ZoneInfo("Europe/Paris")

# Modules « éditoriaux » : leur cron produit un message daté — un créneau
# manqué ne se rattrape pas tout seul au prochain passage. `missions` est
# un scanner de news toutes les 3 h : un tick avalé par un redémarrage ne
# doit pas faire attendre la news suivante (incident du 19/11 : tick de
# 18h perdu, alerte de fraîcheur à 20h05).
#
# EXCLUSION 15/11 : `diffusion_publique` est un digest HEBDOMADAIRE. Un
# rattrapage le lundi après un dimanche raté calculerait la semaine COURANTE
# (celle du lundi), l'enverrait trop tôt et la marquerait comme déjà livrée :
# le dimanche suivant serait sauté. C'est exactement l'incident du 09/11
# (message parti le lundi 20h15, puis aucun récap le dimanche 15/11). Un
# digest manqué sera renvoyé au prochain dimanche, ou à la main via --once.
CANDIDATS = (
    "actus", "veille", "ciel_du_jour", "anecdotes", "apod", "missions",
)


def _cle(module: str) -> str:
    return f"cron_lance:{module}"


def _charger_marqueur(module: str) -> datetime | None:
    """Dernier tir cron gravé pour ce module (None si jamais gravé)."""
    state = db.charger_state(_cle(module))
    if not state:
        return None
    donnees = state.get("donnees_etat") or {}
    brut = donnees.get("dernier_tir") if isinstance(donnees, dict) else None
    if not brut:
        return None
    try:
        return datetime.fromisoformat(brut)
    except (ValueError, TypeError):
        return None


def marquer_tir(module: str, moment: datetime | None = None) -> None:
    """Grave le tir cron d'un module (appelé quand il aboutit)."""
    moment = moment or datetime.now(TZ_PARIS)
    db.sauvegarder_state(
        module=_cle(module),
        dernier_id_traite=moment.isoformat(),
        donnees_etat={"dernier_tir": moment.isoformat()},
    )


def tache_marquee(module: str, tache):
    """Enrobe une tâche récurrente : grave le tir quand elle aboutit.

    Retour véridique = message livré (ou ciel calme assumé). Un retour
    falsy ne grave PAS : le prochain démarrage rejouera le créneau.
    """
    def _tache(*args, **kwargs):
        resultat = tache(*args, **kwargs)
        if resultat:
            try:
                marquer_tir(module)
            except Exception:
                logger.exception("Grave du tir %s impossible", module)
        return resultat

    return _tache


def _trigger(expr: str) -> CronTrigger:
    """CronTrigger Paris, avec le MÊME jour standard que le scheduler.

    `CronTrigger.from_crontab` lit 0 comme LUNDI ; le scheduler convertit
    le cron standard (0 = dimanche) via `jour_cron_vers_aps`. Sans cette
    conversion, le digest public `0 20 * * 0` était rejoué le lundi
    (retour 09/11 : message hebdo arrivé à 20h15 au lieu du dimanche).
    """
    parties = expr.split()
    if len(parties) != 5:
        return CronTrigger.from_crontab(expr, timezone=TZ_PARIS)
    minute, heure, jour, mois, jour_semaine = parties
    return CronTrigger(
        minute=minute,
        hour=heure,
        day=jour,
        month=mois,
        day_of_week=jour_cron_vers_aps(jour_semaine),
        timezone=TZ_PARIS,
    )


def _dernier_creneau(expr: str, maintenant: datetime) -> datetime | None:
    """Occurrence la plus récente du cron <= maintenant (graine 1ᵉʳ boot)."""
    trig = _trigger(expr)
    occ = trig.get_next_fire_time(None, maintenant - timedelta(days=2))
    dernier = None
    while occ is not None and occ <= maintenant:
        dernier = occ
        occ = trig.get_next_fire_time(occ, maintenant)
    return dernier


def _creneau_manque(expr: str, marqueur: datetime, maintenant: datetime) -> datetime | None:
    """Dernier créneau du cron strictement après le marqueur et <= maintenant."""
    trig = _trigger(expr)
    occ = trig.get_next_fire_time(marqueur, maintenant)
    manque = None
    while occ is not None and occ <= maintenant:
        manque = occ
        occ = trig.get_next_fire_time(occ, maintenant)
    return manque


def rattraper_crons_manques(
    crons: dict[str, str],
    modules: dict[str, object],
    maintenant: datetime | None = None,
) -> int:
    """Rejoue les créneaux ratés pendant un arrêt du bot.

    Args:
        crons: {module: expression cron} des candidats ACTIVÉS (source :
            la même config que le scheduler, donc jamais désynchronisé).
        modules: {module: callable(dry_run=...) -> bool} — les tâches
            supervisées (executer_module), qui notent leurs échecs.
        maintenant: injectable pour les tests.

    Returns:
        Le nombre de créneaux effectivement rejoués (message envoyé).
        Premier lancement : se contente de GRAINER les marqueurs (0).
        Jamais bloquant : une exception par module = simple log.
    """
    maintenant = maintenant or datetime.now(TZ_PARIS)
    if maintenant.tzinfo is None:
        maintenant = maintenant.replace(tzinfo=TZ_PARIS)

    nb_rattrapes = 0
    for module in CANDIDATS:
        expr = crons.get(module)
        if not expr:
            continue
        try:
            trig = _trigger(expr)
        except ValueError:
            logger.warning("Cron %s invalide (%r) — rattrapage ignoré", module, expr)
            continue

        marqueur = _charger_marqueur(module)
        if marqueur is None:
            # Graine : on considère livrés les créneaux passés avant le
            # déploiement du mécanisme (pas de rafale de rejeux).
            dernier = _dernier_creneau(expr, maintenant)
            if dernier is not None:
                marquer_tir(module, dernier)
                logger.info(
                    "Cron %s : graine posée (%s) — créneaux passés considérés livrés",
                    module, dernier.isoformat(),
                )
            continue

        manque = _creneau_manque(expr, marqueur, maintenant)
        if manque is None:
            continue
        tache = modules.get(module)
        if tache is None:
            continue

        logger.info(
            "⏪ Cron %s raté (créneau %s, bot arrêté) — rattrapage",
            module, manque.isoformat(),
        )
        try:
            if module == "apod":
                # Date épinglée au créneau raté : après minuit, un fetch
                # sans `date` renverrait le jour suivant (cf. retry APOD).
                ok = tache(date=manque.date().isoformat(), dry_run=False)
            else:
                ok = tache(dry_run=False)
        except Exception:
            logger.exception("Rattrapage %s impossible (non bloquant)", module)
            continue

        if ok:
            marquer_tir(module, manque)
            nb_rattrapes += 1
        else:
            # Pas d'envoi (échec API, rien de neuf…) : créneau NON gravé —
            # le prochain démarrage retentera.
            logger.warning(
                "Rattrapage %s sans envoi (retour falsy) — créneau %s non gravé",
                module, manque.isoformat(),
            )
    return nb_rattrapes
