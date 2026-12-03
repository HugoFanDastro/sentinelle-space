import logging
import re
from datetime import datetime, timedelta, timezone

from sentinelle.modules.apod import apod_service
from sentinelle.modules.apod.apod_service import fetch_apod, process_apod
from sentinelle.modules.apod.anti_doublon import (
    already_sent_db,
    import_json_history,
    mark_as_sent_db,
)
from sentinelle.core.config import config
from sentinelle.core.retry_manager import annoncer_retard, note_retard

logger = logging.getLogger(__name__)

# ── Retry auto API NASA (demande 01/10 : « on attend pas demain 21h ») ──
#
# L'API NASA tombe parfois plusieurs HEURES (panne réelle 15h10-21h00 UTC
# le 01/10 : HTTP 500 continu). L'ancien comportement « retry au prochain
# cron » attendait le cron QUOTIDIEN de 21h → l'image du jour était perdue.
# Désormais : chaîne de retries toutes les RETRY_APOD_DELAI_MIN minutes,
# avec la DATE ÉPINGLÉE (après minuit, l'API renverrait le jour suivant),
# une ALERTE #logs au premier échec (avec le code HTTP) et un abandon
# propre à la fin (au lieu d'un martèlement infini).

RETRY_APOD_DELAI_MIN = 15
RETRY_APOD_MAX = 24          # 24 × 15 min = 6 h de patience

# Retour 25/11/2026 : une panne de TRADUCTION n'est pas une panne NASA.
# Gemini FREE répond 429 par rafales de quelques minutes, mais un quota
# réellement épuisé peut mettre des heures à revenir. La carte ne partant
# plus sans texte français (« français ou rien »), on retente plus
# LENTEMENT et plus LONGTEMPS : 45 min × 27 ≈ 20 h — la patience annoncée
# par l'utilisateur (« pas grave si ça arrive 20 h plus tard »).
# 27 retries + le cycle initial = 28 requêtes WordPress au pire, sous le
# plafond opérationnel de 30/j déclaré dans core/budget_api.py.
RETRY_APOD_TRADUCTION_DELAI_MIN = 45
RETRY_APOD_TRADUCTION_MAX = 27

# Demande 03/10 : la chaîne passait de 30 min × 12 à 15 min × 24. La
# PATIENCE TOTALE est identique (6 h), mais les tentatives sont deux fois
# plus rapprochées : la NASA qui revient 7 min après la panne est
# relancée tout de suite au lieu d'attendre 23 min de plus. Le budget API
# tient (`core/budget_api.py` : 1 requête/cycle, pire cas 5/cycle sur un
# plafond de 30/j) et le cache WordPress de 600 s fait qu'une rafale de
# retries rapprochés ne surcoûte presque rien tant que l'API répond.

# ── Rattrapage de backlog (demande 02/10) ──────────────────────
# « Si un soir la NASA répond de nouveau, qu'ils soient envoyés les
# précédents, avec un message de retard » : une date dont la chaîne a
# été abandonnée n'est PLUS relancée par le retry (c'est exactement ce
# qui a mis fin au flood « ABANDON ») — son image serait donc perdue à
# jamais. Dès qu'un APOD repart (cron du jour ou retry d'une chaîne
# vivante), on livre alors les dates abandonnées encore non livrées,
# de la plus ancienne à la plus récente, avec une note
# « ⏳ Livré avec N jour(s) de retard ».
# Bornes : 3 requêtes max par cycle (limites API), jamais récursif,
# jamais bloquant, et rien n'est marqué en dry-run.
RATTRAPAGE_MAX_PAR_CYCLE = 3
_rattrapage_en_cours = False   # garde anti-récursion (le drain rappelle run_apod_module)
_APOD_ID = re.compile(r"^apod-(\d{4})(\d{2})(\d{2})$")


def _alerter_logs(titre: str, message: str) -> None:
    """Poste une alerte système dans #logs (jamais bloquant, jamais test)."""
    webhook = config.get_webhook("logs")
    if not webhook:
        logger.warning("Pas de webhook #logs — alerte APOD perdue : %s", message)
        return
    from sentinelle.core.embed_templates import log_embed

    severities = {
        "injoignable": "🔴 PANNE API",
        "degrade": "🟠 API DÉGRADÉE",
        "traduction": "🟠 TRADUCTION INDISPONIBLE",
        "livraison": "🟠 LIVRAISON NON CONFIRMÉE",
        "abandon": "🛑 ABANDON",
    }
    payload = log_embed(
        severity=severities.get(titre, "🔴 PANNE API"),
        module="apod",
        message=message,
    ).to_dict()
    try:
        import requests

        resp = requests.post(webhook, json={"embeds": [payload]}, timeout=10)
        if resp.status_code not in (200, 204):
            logger.error("Alerte #logs refusée par Discord (%s)", resp.status_code)
    except Exception as exc:
        logger.warning("Alerte #logs non envoyée : %s", exc)


def _gerer_echec_api(date_cible: str, cause: str = "injoignable") -> None:
    """Chaîne de retry de l'APOD après un échec API NASA.

    Trois causes distinctes (demande 01/10 : « on attend pas demain 21h ») :
    - cause="injoignable" : HTTP 4xx/5xx, timeout… (fetch_apod → None)
    - cause="degrade" : HTTP 200 mais page générique « NASA SCIENCE »
      au lieu de l'image (fetch_apod → {}) — le cas du 30/09 ET du 01/10
      (l'API est passée du 500 au 200 dégradé à 22h51 pendant la panne).
    - cause="traduction" : Gemini n'a produit aucun texte français
      (429 quota ou 503 surcharge — même indisponibilité depuis le
      26/11/2026). Depuis le 25/11/2026, « c'est français ou rien » : la
      carte n'est PAS publiée en anglais et la chaîne reprend à
      45 min × 27 ≈ 20 h (une panne de traduction ne se répare pas en
      15 min).
    - cause="livraison" : Discord n'a pas CONFIRMÉ l'envoi (timeout, réseau
      ambigu, 5xx, 200 illisible) ou l'a reporté (429). Ce n'est PAS une
      panne de traduction : la carte est peut-être passée, donc aucun
      renvoi immédiat — la chaîne reprend à 15 min × 24 et le garde-fou
      central ne rouvre la porte qu'après son délai.

    - 1ᵉʳ échec : ALERTE #logs (avec le code HTTP) + retry planifié
    - échecs suivants : re-planification silencieuse (pas de spam #logs)
    - après RETRY_APOD_MAX tentatives : abandon alerté, le cron quotidien
      reprend (l'image du jour suivant, elle). Le scheduler inactif
      (--once, tests) ne planifie pas — l'état persiste et la reprise se
      fera au prochain démarrage (reprendre_retries_en_attente).
    """
    from sentinelle.core import retry_manager as rm

    retry_id = f"apod-{date_cible.replace('-', '')}"
    info = rm.retard_annonce(retry_id)
    nb = rm.tentatives(retry_id)

    # Retour 02/10 (flood « ABANDON » ×5) : une chaîne ABANDONNÉE est
    # FERMÉE — plus d'alerte, plus de replanification. L'ancien abandon
    # laissait l'état intact (tentatives=12 + prevu) : chaque
    # redémarrage ré-armait la chaîne (reprendre_retries_en_attente
    # +RETRY_APOD_DELAI_MIN ET rattrapage_crons_manques replay immédiat de la date
    # jamais gravée) et chaque échec re-postait l'ABANDON.
    if info and info.get("abandon"):
        logger.info(
            "Retry APOD %s : chaîne déjà abandonnée — silence "
            "(le cron 21h reprend ; la date reste rattrapable au boot "
            "si NASA répare, et note_retard nettoiera l'état)", retry_id,
        )
        return

    # Cadence selon la cause : une panne NASA revient souvent en minutes
    # (15 min × 24 = 6 h) ; un quota Gemini épuisé, lui, se répare en
    # heures (45 min × 27 ≈ 20 h).
    if cause == "traduction":
        delai_min, max_tentatives = (
            RETRY_APOD_TRADUCTION_DELAI_MIN, RETRY_APOD_TRADUCTION_MAX
        )
    else:
        delai_min, max_tentatives = RETRY_APOD_DELAI_MIN, RETRY_APOD_MAX

    if nb >= max_tentatives:
        if cause == "traduction":
            gemini = apod_service.DERNIERE_ERREUR_TRADUCTION or "indisponible"
            raison = (
                f"aucun texte français n'a pu être produit (Gemini : {gemini}) "
                "— **aucune carte en anglais n'a été publiée**. La date "
                "reste dans le backlog : elle repartira avec sa note de "
                "retard dès qu'un APOD en français passera."
            )
        elif cause == "livraison":
            raison = (
                "Discord n'a jamais CONFIRMÉ la livraison, ou l'a refusée "
                "temporairement (429). **Aucune confirmation n'a été "
                "inventée** : la date reste non marquée et repart en "
                "rattrapage dès qu'un APOD passe, avec sa note de retard."
            )
        else:
            raison = (
                "l'API NASA est restée injoignable. Reprise au cron "
                "quotidien de demain 07h30 (pour l'image du jour suivant)."
            )
        _alerter_logs(
            "abandon",
            f"APOD du {date_cible} : **abandon après {nb} tentatives "
            f"({delai_min} min d'intervalle)** — {raison}",
        )
        # Fermer la chaîne (retry_manager.marquer_abandon) : sans `prevu`,
        # reprendre_retries_en_attente ne la re-planifie plus ; le flag
        # `abandon` court-circuite tout nouvel échec ci-dessus.
        rm.marquer_abandon(retry_id, nb)
        return

    prevu = datetime.now(timezone.utc) + timedelta(minutes=delai_min)
    rm.compteur_increment(retry_id, prevu.isoformat())
    rm.planifier_retry(retry_id, prevu, kwargs_module={"date": date_cible})

    if nb == 0:
        if cause == "degrade":
            detail = (
                "API NASA **dégradée** : HTTP 200 mais page générique "
                "« NASA SCIENCE » au lieu de l'image du jour"
            )
        elif cause == "livraison":
            detail = (
                "Discord n'a **pas confirmé la livraison** (timeout, réseau "
                "ambigu, 5xx ou réponse illisible) ou l'a **refusée "
                "temporairement** (429) — aucun renvoi avant le délai du "
                "garde-fou ; une éventuelle livraison réelle ne doit pas "
                "être dupliquée"
            )
        elif cause == "traduction":
            gemini = apod_service.DERNIERE_ERREUR_TRADUCTION or "indisponible"
            detail = (
                f"Traduction française **indisponible** (Gemini : {gemini}) — "
                "l'APOD ne sera pas publié sans texte français"
            )
        else:
            erreur = apod_service.DERNIERE_ERREUR_API or "erreur inconnue"
            detail = f"API NASA **injoignable** ({erreur[:90]})"
        _alerter_logs(
            cause,
            f"{detail} — l'image du jour ({date_cible}) sera retentée "
            f"**automatiquement dans {delai_min} min** "
            f"(tentative 1/{max_tentatives}).",
        )
    else:
        logger.info(
            "Retry APOD %s re-planifié (%d/%d) — image du %s",
            retry_id, nb + 1, max_tentatives, date_cible,
        )


def _dates_manquantes() -> list[str]:
    """Dates d'APOD abandonnées, jamais livrées, strictement antérieures à
    aujourd'hui — de la plus ancienne à la plus récente (l'ordre des files).

    Source : les états `retry:apod-<date>` marqués abandonnés (retry_manager
    .marquer_abandon). Les chaînes VIVANTES en sont exclues : leur retry
    s'en charge, et les dates déjà livrées sont ignorées (anti-doublon).
    """
    from sentinelle.core import retry_manager as rm

    aujourdhui = datetime.now(timezone.utc).date().isoformat()
    dates = []
    for retry_id in rm.retry_ids_abandonnes():
        m = _APOD_ID.match(retry_id)
        if not m:
            continue
        d = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
        if d >= aujourdhui or already_sent_db(d):
            continue
        dates.append(d)
    return sorted(dates)


async def _drainer_manquants(dry_run: bool = False) -> int:
    """Livre les APOD manqués (panne API) dès qu'un APOD repart.

    Retourne le nombre d'images rattrappées. Jamais bloquant, jamais
    récursif : les appels imbriqués passent par la garde
    `_rattrapage_en_cours`.
    """
    global _rattrapage_en_cours
    if _rattrapage_en_cours:
        return 0
    try:
        candidates = _dates_manquantes()[:RATTRAPAGE_MAX_PAR_CYCLE]
    except Exception:
        logger.exception("Liste des APOD manquants illisible (non bloquant)")
        return 0
    if not candidates:
        return 0

    _rattrapage_en_cours = True
    livrees = 0
    try:
        for d in candidates:
            logger.info("⏪ Rattrapage APOD du %s (manqué pendant la panne)", d)
            try:
                if await run_apod_module(dry_run=dry_run, date=d):
                    livrees += 1
            except Exception:
                logger.exception(
                    "Rattrapage APOD du %s impossible (non bloquant)", d
                )
    finally:
        _rattrapage_en_cours = False
    if livrees:
        logger.info("⏪ %d APOD manquant(s) rattrapé(s) après la panne", livrees)
    return livrees


async def run_apod_module(
    dry_run: bool = False, date: str | None = None, webhook_url: str | None = None
) -> bool:
    """Cycle complet du module APOD (2.1.4).

    Args:
        dry_run: si True, construit le payload mais N'ENVOIE RIEN et ne
                 marque pas la date comme envoyée (mode test, 5.2.1).
        date: date APOD explicite (YYYY-MM-DD), défaut = API (jour en cours).
        webhook_url: webhook Discord (défaut = config.get_webhook("apod"),
                     qui respecte le routage MODE_TEST vers #test —
                     incident du 30/09 : os.getenv("WEBHOOK_APOD")
                     contournait le mode test et postait dans #apod).

    Returns:
        True si un envoi a été effectué (ou simulé en dry-run),
        False si rien n'a été envoyé (doublon, échec API, média non géré).
    """
    # 1. Reprise de l'historique JSON hérité vers la BDD (idempotent)
    import_json_history()

    # 2. Récupération des données
    # Fix 25/10 : sans date explicite, on ÉPINGLE le JOUR UTC — sinon
    # _chercher_wp(None) renvoie le DERNIER post disponible, et si la NASA
    # publie en retard le module récupère la VEILLE sans le savoir : un
    # « ⏭️ déjà envoyé, on skip » silencieux (aucun échec, aucun retry).
    # Incident réel 25/10 06h30 UTC (= 07h30 Paris, heure d'hiver débutée
    # cette nuit) : le post 2026-10-25 n'était pas encore en ligne,
    # fetch = 2026-10-24 déjà envoyé → l'APOD du jour n'est jamais parti.
    # Avec la date épinglée, un jour absent des 25 posts WP → repli legacy
    # dégradé → chaîne de retry 15 min × 24 s'arme proprement.
    if date is None:
        date = datetime.now(timezone.utc).date().isoformat()
    apod_data = await fetch_apod(date)
    if apod_data is None:
        # API NASA injoignable (HTTP 4xx/5xx, timeout…) — demande 01/10 :
        # « on attend pas demain 21h » → retry auto toutes les 15 min avec
        # la DATE ÉPINGLÉE (sinon après minuit on raterait l'image du jour).
        logger.error("❌ Impossible de récupérer les données APOD")
        from sentinelle.core import superviseur

        superviseur.noter_execution("apod", "echec")  # visible du superviseur
        if not dry_run:
            try:
                date_cible = date or datetime.now(timezone.utc).date().isoformat()
                _gerer_echec_api(date_cible)
            except Exception:
                logger.exception("Gestion du retry APOD impossible (non bloquant)")
        return False
    if not apod_data:
        # Payload dégradé (page générique NASA) : MÊME traitement que la
        # panne (demande 01/10 : « on attend pas demain 21h ») — la chaîne
        # de retry reteste pendant 6 h avec la date épinglée ; NASA répare
        # souvent sous quelques heures (incident 30/09 : dégradé toute la
        # journée → abandon propre au cap, cron du lendemain reprend).
        logger.error("❌ Impossible de récupérer les données APOD (payload dégradé)")
        from sentinelle.core import superviseur

        superviseur.noter_execution("apod", "echec")
        if not dry_run:
            try:
                date_cible = date or datetime.now(timezone.utc).date().isoformat()
                _gerer_echec_api(date_cible, cause="degrade")
            except Exception:
                logger.exception("Gestion du retry APOD impossible (non bloquant)")
        return False

    apod_date = apod_data.get("date", "")

    # 3. Anti-doublon (sauf en dry-run, qui ne marque rien)
    if already_sent_db(apod_date):
        logger.info(f"⏭️ APOD du {apod_date} déjà envoyé, on skip.")
        return False

    # 4. Traduction + payload (ref_id stable dérivé de la DATE de l'APOD)
    if webhook_url is None:
        # Résolution via la config centrale (routage MODE_TEST, 5.2.2).
        webhook_url = config.get_webhook("apod")
    ref_id = f"APD-{apod_date.replace('-', '')}-GEN" if apod_date else None
    # 5. Note de retard : elle doit être DANS le payload ENVOYÉ.
    # Bug réel du 02/10 : la note était calculée ici, APRÈS l'appel à
    # process_apod() — qui POSTE l'embed lui-même. La note était donc
    # ajoutée à un dict déjà envoyé : Discord ne l'a JAMAIS vue. Le
    # dry-run, lui, ne poste rien et montrait la note — c'est pour ça
    # que le dry-run du 02/10 affichait une note que Discord n'a
    # jamais reçue.
    # On la calcule donc en APERÇU (dry_run=True = zéro effet de bord),
    # on la passe à process_apod, et le nettoyage d'état n'a lieu
    # qu'APRÈS un envoi réussi.
    retry_id = f"apod-{apod_date.replace('-', '')}"
    note_preview = note_retard(retry_id, date_cible=apod_date, dry_run=True)
    try:
        payload = await process_apod(
            date=apod_date, webhook_url=webhook_url, dry_run=dry_run,
            ref_id=ref_id, note=note_preview,
        )
    except Exception as e:
        # 1.7.2 : un module qui plante ne bloque pas les autres. Cas récurrent
        # : Gemini saturé (503) → avis de retard + retry planifié
        # (mécanisme GÉNÉRIQUE, retry_manager, valable pour tous les modules
        # qui en ont besoin).
        # Retour 21/10 : la condition « 503 » in str(e) a raté le crash réel
        # — l'erreur finally élevée était un 404 (modèle pro mort en fin de
        # liste), pas le 503 du pic de saturation. TOUT échec de traduction
        # est une indisponibilité transitoire du même moteur : avis de retard
        # + chaîne de retry dédiée, quel que soit le code. (La dégradation
        # propre titre VO reste la philosophie §5, mais elle n'est pas câblée
        # ici : un crash est traité comme un échec retentable.)
        # Retour 25/10 : l'avis de retard est une ANOMALIE SYSTÈME + sa
        # cause → il part dans #logs (comme les alertes PANNE API de
        # _alerter_logs), PAS dans le salon du module qui ne doit
        # recevoir que la transmission ; à la demande de l'utilisateur :
        # « Les anomalies système et la cause, c'est pour le salon LOGS ».
        # Repli sur le webhook du module si #logs est absent (jamais
        # bloquant) — et ne part PAS en dry-run.
        logger.exception("❌ Erreur du module APOD")
        webhook_anomalie = config.get_webhook("logs") or webhook_url
        if not dry_run and webhook_anomalie:
            retry_id = f"apod-{apod_date.replace('-', '')}"
            if annoncer_retard(
                webhook_anomalie,
                retry_id,
                titre_evenement="IMAGE DU JOUR",
                raison=(
                    "Le moteur d'analyse de la Sentinelle (traduction IA) est "
                    "saturé pour le moment. L'image du jour sera livrée dès "
                    "que la pression retombera."
                ),
            ):
                logger.info("Avis de retard APOD posté + retry planifié (%s)", retry_id)
        return False

    if payload is None and apod_service.TRADUCTION_INDISPONIBLE:
        # Retour 25/11/2026 (« c'est français ou rien ») : Gemini est
        # indisponible (429 quota ou 503 surcharge), aucun texte français
        # n'est disponible — process_apod n'a RIEN envoyé. On arme la
        # chaîne de retry avec la date épinglée (45 min × 27 ≈ 20 h) :
        # l'image partira en français, en retard, jamais en anglais à
        # l'heure.
        if not dry_run:
            from sentinelle.core import superviseur

            superviseur.noter_execution("apod", "echec")
            try:
                _gerer_echec_api(apod_date or date, cause="traduction")
            except Exception:
                logger.exception("Gestion du retry APOD impossible (non bloquant)")
        return False

    if not payload:
        # Fix 01/10 : un envoi refusé par Discord est un ÉCHEC visible du
        # superviseur — avant, le module retournait
        # False en silence et l'APOD n'était retesté qu'au cron suivant,
        # 24 h plus tard.
        if apod_service.ENVOI_ECHOUE:
            from sentinelle.core import superviseur

            superviseur.noter_execution("apod", "echec")
            # Une livraison INCERTAINE — ou reportée par un 429 — n'est pas
            # un abandon : la date n'est pas marquée, mais l'image ne doit
            # pas être perdue pour autant. Le retry borné reprend la MÊME
            # date ; le garde-fou central empêche tout renvoi avant son délai.
            if (
                apod_service.LIVRAISON_INCERTAINE
                or apod_service.LIVRAISON_REPORTEE
            ) and not dry_run:
                try:
                    _gerer_echec_api(apod_date or date, cause="livraison")
                except Exception:
                    logger.exception(
                        "Gestion du retry APOD (livraison) impossible "
                        "(non bloquant)"
                    )
        return False

    # 5 bis. L'état de la note/chaîne n'est nettoyé qu'APRÈS un envoi
    # réussi (fix 02/10) : un envoi refusé par Discord doit pouvoir
    # rejouer la note au cycle suivant.
    # Fix 25/10 : le nettoyage est INCONDITIONNEL (notamment quand
    # note_preview est None). Réel : à 14:34 le --once armait la chaîne
    # « apod-20261025 » (avis de retard) ; à 14:39:42 le rattrapage du
    # cron manqué livrait l'image — livraison À L'HEURE (prevu 14:49 >
    # now 14:39) donc note_preview=None → l'ancien test « if
    # note_preview » sautait le nettoyage : la chaîne restait ouverte
    # (one-shot fantôme à 15:44, re-armé à chaque boot, faux ABANDON
    # possible au cap). note_retard(dry_run=False) est idempotent et
    # nettoie dans TOUS les cas (note livrée, à l'heure, abandonné).
    if not dry_run:
        note_retard(retry_id, date_cible=apod_date, dry_run=False)

    # 6. Marquage (sauf en dry-run)
    if dry_run:
        # 5.2.1 : le dry-run AFFICHE ce qui serait envoyé, sans envoyer
        import json

        logger.info(
            "DRY-RUN — payload qui serait envoyé :\n%s",
            json.dumps(payload, ensure_ascii=False, indent=2),
        )
    else:
        mark_as_sent_db(apod_date, apod_data.get("url"))
        # Archivage du média (demande 01/10 : les images APOD doivent être
        # sauvegardées en BDD, pas seulement leurs URLs) — téléchargement
        # + table apod_media. JAMAIS bloquant : échec = simple log.
        try:
            from sentinelle.modules.apod import archivage

            archivage.archiver_media(apod_data)
        except Exception:
            logger.exception("Archivage APOD impossible (non bloquant)")

    # 7. Rattrapage du backlog (demande 02/10) : dès qu'un APOD repart,
    # les dates abandonnées pendant la panne sont livrées avec leur note
    # de retard. Jamais bloquant, jamais récursif.
    try:
        await _drainer_manquants(dry_run=dry_run)
    except Exception:
        logger.exception("Rattrapage du backlog APOD impossible (non bloquant)")

    return True
