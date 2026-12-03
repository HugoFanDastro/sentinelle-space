"""
🛰️ SENTINELLE SPATIALE — Superviseur d'exécution (demande 30/09)

Tout ce qui tourne silencieusement doit laisser une trace, et toute
obligation horaire (les crons du config.yaml) doit être tenue — sinon
ALERTES dans #logs :

  1. REGISTRE D'EXÉCUTIONS : chaque passage d'un module (cron, --once,
     cycle initial) est horodaté en BDD avec son issue :
       ok      — le cycle a tourné (rien à envoyer = normal, ciel calme)
       echec   — le cycle a tourné mais a signalé une erreur d'API/recalcul
       plantage— exception levée jusqu'au wrapper (safe_execution)
  2. VERDICT d'obligation horaire : à chaque battement, chaque module
     activé du config.yaml doit avoir tourné « assez récemment » par
     rapport à SA fréquence cron (parse maison des 5 champs) × marge.
     Un module en retard → alerte #logs (une fois par retard, pas de
     spam : l'état de l'alerte vit en BDD).
  3. RETRY AUTO : un échec API est rejoué, sauf si le cron du module
     est déjà aussi rapide que le délai de retry (5 min) : dans ce cas
     le cron EST la reprise. #logs reçoit le problème INITIAL, un message
     par retry MANQUÉ (avec l'heure suivante) et un seul message au
     retour à la normale.
  4. Les retries internes (rate limit ×3, backoff, misfire_grace_time)
     restent gérés où ils sont — le superviseur regarde le RÉSULTAT :
     si après retries ça a échoué, il le sait via le registre.

Stockage : source_state module '_supervision' → {"executions": {module:
{"ts": iso, "issue": "..."}}, "alertes_actives": {module: True}}.
Volontairement dans source_state (pas une nouvelle table) : cohérent
avec les curseurs des modules, sauvegardé à chaque battement.
"""

import logging
import threading
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sentinelle.core import database as db
from sentinelle.core.budget_api import RETRY_AUTO_DELAI_MIN as _DELAI, RETRY_AUTO_MAX as _MAX

logger = logging.getLogger(__name__)

# Verrou d'état (fix 01/10) : plusieurs modules du MÊME tick cron (ex :
# 12h00 → missions + comètes + géocroiseurs) écrivaient en parallèle le
# même état `_supervision` en charger-modifier-sauver → le dernier écrasait
# les notes des autres (exécutions perdues → fausses alertes de retard).
# Les envois #logs (réseau) sont faits HORS du verrou.

ETAT_MODULE = "_supervision"
_VERROU_ETAT = threading.Lock()   # un seul charger-modifier-sauver à la fois
MARGE_RETARD = 1.5       # un module a le droit à 1,5 × son intervalle

#: Instant de démarrage du processus. Un déploiement saute le tick cron en
#: cours (le scheduler est recréé APRÈS le boot) : sans ce plancher, la
#: supervision criait « aucune exécution depuis 47 min » 45 min après CHAQUE
#: redémarrage — constaté le 07/11 (quatre deploys en dix minutes, alerte
#: `geocroiseurs` alors que son cron de 10:30 UTC était tombé pendant le
#: boot). Le chronomètre repart donc du boot, jamais d'avant.
DEMARRAGE_PROCESSUS = datetime.now(timezone.utc)

#: Grâce après un redémarrage (retour 15/11 11:59) : le scheduler est recréé
#: APRÈS le boot, donc le premier tick d'un module peut tomber pendant le
#: redémarrage sans qu'aucun cycle n'ait pu tourner. Pendant 30 min (deux
#: battements de supervision), on n'émet aucune NOUVELLE alerte de retard :
#: le temps de laisser passer le premier tick post-boot. Un module déjà en
#: alerte reste en alerte, et une reprise est toujours annoncée. Passé ce
#: délai, le silence est réel et l'alerte part normalement.
GRACE_DEMARRAGE = timedelta(minutes=30)

# ── Retry auto (demande 03/10 : plus RÉCURRENT) ──────────────────
# AVANT : 15 min × 2 tentatives. Une API qui revenait 3 min après la
# panne attendait 12 min de plus, pour rien. AUJOURD'HUI : 5 min × 4,
# soit une couverture de 20 min au lieu de 30 — plus de tentatives,
# plus rapprochées, et le cron (espacé par le budget API) reste le
# filet de fond. Les valeurs vivent dans `core/budget_api.py` pour que
# l'audit (`tests/test_budget_api.py`) puisse en tenir compte dans le
# calcul du PIRE CAS ; ici on ne fait que lire la valeur par défaut.
# Valeurs par défaut (le superviseur ne fait QUE les lire — la source
# de vérité est `core/budget_api.py`, qui les expose aussi à l'audit).
RETRY_AUTO_DELAI_MIN = _DELAI   # délai avant le retry automatique
RETRY_AUTO_MAX = _MAX           # retries auto max consécutifs (le cron reprend ensuite)
MODULES_ALETTES = tuple()  # modules où un retard est signalé plus fort (option)

#: Modules qui n'existent QUE sur le serveur public. Leur supervision
#: (échec, retry, plantage) part dans le #logs public : elle ne doit pas
#: créer de message dans le serveur privé. Aucun repli privé si le
#: webhook public manque — on reste silencieux et on trace dans journalctl.
MODULES_PUBLICS = frozenset({
    "diffusion_publique",
    "recap_changements",
    "diffusion_temps_reel",
    "anecdotes_public",
    "niveaux_hebdo",
    "journal_public",
})


def _retry_auto_redondant(module: str) -> bool:
    """Vrai si le cron du module joue déjà le rôle de retry.

    Retour 16/11 : `atmosphere` (cron */5) recevait EN PLUS un retry auto
    à 5 min. Les deux cycles se déclenchaient presque ensemble ; quand
    l'API JPL alternait 502 et succès, #logs recevait « problème »,
    « retry manqué » et « retour à la normale » en rafale. Le budget API
    documente déjà `sur_retry=False` pour ces flux : un cron au moins
    aussi rapide que le délai de retry ne doit pas être doublé.

    On compare au délai GÉNÉRIQUE (5 min), pas à celui de `lancements`
    (15 min) : son cron de 10 min doit continuer à avoir son retry lent.
    """
    try:
        from sentinelle.core.config import config

        cfg = (config.SCHEDULER_CONFIG or {}).get(module) or {}
        intervalle = intervalle_cron_minutes(cfg.get("frequency", ""))
    except Exception:
        return False
    return intervalle is not None and intervalle <= RETRY_AUTO_DELAI_MIN


# ════════════════════════════════════════════════════════════════
# Registre d'exécutions
# ════════════════════════════════════════════════════════════════

def _charger_etat() -> dict:
    etat = db.charger_state(ETAT_MODULE)
    if not etat:
        return {
            "executions": {},
            "alertes_retard": {},
            "echecs_consecutifs": {},
            "retries_auto": {},
            "alertes_echecs": {},
            "alertes_plantages": {},
            "alertes_signatures": {},
            "alertes_gateway": False,
            "alertes_webhooks": {},
        }
    d = etat.get("donnees_etat") or {}
    d.setdefault("executions", {})
    d.setdefault("alertes_retard", {})
    d.setdefault("echecs_consecutifs", {})
    d.setdefault("retries_auto", {})
    d.setdefault("alertes_echecs", {})
    d.setdefault("alertes_plantages", {})
    d.setdefault("alertes_signatures", {})
    d.setdefault("alertes_gateway", False)
    d.setdefault("alertes_webhooks", {})
    return d


def _sauver_etat(etat: dict) -> None:
    db.sauvegarder_state(
        module=ETAT_MODULE,
        dernier_id_traite=datetime.now(timezone.utc).isoformat(),
        donnees_etat=etat,
    )


# ── Garde « le module s'est noté lui-même » (fix 01/10) ───────────
# Huit modules notent leur « echec » en interne quand une API tombe.
# Sans garde, le wrapper executer_module écrasait ensuite avec « ok » :
# echecs_consecutifs remis à 0 ET retries_auto purgé à CHAQUE cycle →
# la chaîne de retry ne s'arrêtait jamais (« tentative 1/2 » en boucle,
# flood #logs de la nuit du 30/09 au 01/10) et l'alerte « 2 échecs
# consécutifs » ne partait jamais.
_MODULES_SES_NOTES: set[str] = set()     # modules ayant noté leur cycle
_MODULES_EN_DRY_RUN: set[str] = set()    # cycles dry-run en cours
# Un cycle peut faire PLUSIEURS appels API : un seul échec doit compter.
# Retour 09/11 22h00 : CelesTrak 500 sur Tiangong, 8 notes « echec » dans
# le même cycle transits → alerte « 2 échecs consécutifs » alors qu'un
# seul passage avait échoué. Le compteur doit rester par CYCLE.
_CYCLES_OUVERTS: set[str] = set()
_MODULES_ECHEC_CYCLE: set[str] = set()
#: Début du cycle EN COURS, par module (retour 11/11). Le watchdog mesurait
#: le silence depuis la dernière FIN : un cycle `lancements` de 20 min
#: (rapports Firefly en série) déclenchait donc « aucune exécution depuis
#: 29 min » alors qu'il travaillait encore. Un cycle ouvert vaut activité ;
#: au-delà de 3 × la limite, il est considéré BLOQUÉ et l'alerte part.
_DEBUTS_CYCLES: dict[str, datetime] = {}
# Retour utilisateur 05/10 : un succès ARRIVANT du retry auto doit être
# annoncé comme tel (« retry automatique réussi ») — le drapeau est posé
# par le job de retry, lu par noter_execution pendant le cycle, purgé après.
_RETRIES_EN_COURS: set[str] = set()


def debut_cycle_module(module: str, dry_run: bool = False) -> None:
    """Ouvre un cycle d'exécution (appelé par executer_module)."""
    _MODULES_SES_NOTES.discard(module)
    _MODULES_EN_DRY_RUN.discard(module)
    _CYCLES_OUVERTS.add(module)
    _DEBUTS_CYCLES[module] = datetime.now(timezone.utc)
    _MODULES_ECHEC_CYCLE.discard(module)
    if dry_run:
        _MODULES_EN_DRY_RUN.add(module)


def module_sest_note(module: str) -> bool:
    """True si le module a déjà noté lui-même son issue pendant ce cycle."""
    return module in _MODULES_SES_NOTES


def fin_cycle_module(module: str) -> None:
    """Referme le cycle (nettoyage des drapeaux)."""
    _MODULES_SES_NOTES.discard(module)
    _MODULES_EN_DRY_RUN.discard(module)
    _CYCLES_OUVERTS.discard(module)
    _DEBUTS_CYCLES.pop(module, None)
    _MODULES_ECHEC_CYCLE.discard(module)


def noter_execution(
    module: str,
    issue: str = "ok",
    quand: datetime | None = None,
    signature: str | None = None,
) -> None:
    """Grave « le module X a tourné à l'instant T avec l'issue Y ».

    issue ∈ {ok, echec, plantage, dry_run}.

    `signature` est optionnelle et réservée aux modules qui distinguent
    plusieurs causes de panne (ex. atmosphere : Scout HTTP 502, Fireball
    timeout). Elle sert de clé d'anti-spam #logs : une alerte au maximum
    par signature et par incident, jusqu'au prochain `ok` du module.
    """
    if issue not in {"ok", "echec", "plantage", "dry_run"}:
        issue = "ok"
    # Dry-run : l'« echec » noté par un module (API injoignable) n'est pas
    # un incident réel — rien n'aurait été envoyé → noté dry_run, rien de
    # compté (ni échec consécutif, ni retry auto).
    if issue == "echec" and module in _MODULES_EN_DRY_RUN:
        issue = "dry_run"

    # Déduplication PAR CYCLE : un module peut interroger plusieurs sources
    # et noter « echec » à chaque appel KO. Seul le premier compte pour
    # `echecs_consecutifs` (et pour le retry auto), sinon un unique incident
    # réseau est annoncé comme deux cycles consécutifs (retour 09/11).
    if (
        issue == "echec"
        and module in _CYCLES_OUVERTS
        and module in _MODULES_ECHEC_CYCLE
    ):
        logger.info(
            "Supervision : %s — échec déjà compté dans ce cycle (ignoré)",
            module,
        )
        return

    logs_a_envoyer: list[tuple[str, str, int, str]] = []
    with _VERROU_ETAT:
        etat = _charger_etat()
        ts = (quand or datetime.now(timezone.utc)).isoformat()
        etat["executions"][module] = {"ts": ts, "issue": issue}

        # Compteur d'échecs consécutifs (les dry-run ne comptent pas)
        if issue in {"echec", "plantage"}:
            etat["echecs_consecutifs"][module] = etat["echecs_consecutifs"].get(module, 0) + 1
            if module in _CYCLES_OUVERTS:
                _MODULES_ECHEC_CYCLE.add(module)
        elif issue == "ok":
            # Un retour à la normale après au moins UN échec est annoncé
            # UNE fois, en une ligne. Le détail des tentatives reste dans
            # journalctl : #logs ne doit pas raconter chaque essai.
            echecs = etat["echecs_consecutifs"].get(module, 0)
            if echecs >= 1:
                detail = (
                    "**retry réussi** — retour à la normale"
                    if module in _RETRIES_EN_COURS
                    else "retour à la normale"
                )
                logs_a_envoyer.append(("✅", f"`{module}` : {detail}.", 0x2ECC71, module))
            etat["echecs_consecutifs"][module] = 0
            etat.get("retries_auto", {}).pop(module, None)   # compteur de retries remis à zéro
            etat["alertes_echecs"][module] = False           # réarmée pour le prochain incident
            etat["alertes_plantages"][module] = False        # idem pour un plantage
            # Une nouvelle signature après un retour à la normale doit
            # pouvoir reparler : on purge uniquement les clés du module.
            signatures = etat.setdefault("alertes_signatures", {})
            prefixe = f"{module}|"
            for cle in [c for c in signatures if c.startswith(prefixe)]:
                signatures.pop(cle, None)

        # RETRY AUTOMATIQUE (demande 30/09) : une requête/recalcul manqué est
        # REJOUÉ tout seul. Un échec initial programme le retry ET annonce le
        # problème ; les retries réellement manqués donnent l'heure suivante.
        # Uniquement
        # pour `echec` (API injoignable — transitoire) ; un `plantage` (bug)
        # ne guérit pas en quelques minutes, seul le cron naturel reprend.
        # Bornes : max RETRY_AUTO_MAX retries (ou `retry_du_module`)
        # consécutifs, jamais deux retries en attente, pas de retry en dry-run.
        if issue == "echec":
            message_retry = _proposer_retry_auto(module, etat, signature=signature)
            if message_retry:
                logs_a_envoyer.append((*message_retry, module))

        if issue == "plantage":
            n = etat["echecs_consecutifs"][module]
            logger.warning("Supervision : %s → plantage (%d consécutif(s))", module, n)
            # Un PLANTAGE (bug, exception) alerte DÈS LE PREMIER — un crash
            # n'est pas un réseau capricieux, et un crash muet =
            # dysfonctionnement silencieux. Clé SÉPARÉE de `alertes_echecs` :
            # un plantage survenant après une panne API ne doit pas être
            # avalé par l'alerte d'échec déjà posée (retour 16/11). Une seule
            # alerte par incident, réarmée au retour « ok ».
            alertes_plantages = etat.setdefault("alertes_plantages", {})
            if not alertes_plantages.get(module):
                alertes_plantages[module] = True
                logs_a_envoyer.append((
                    "💥", f"`{module}` : **PLANTAGE** — le cycle a levé une exception "
                          "et n'a pas tourné. Traceback dans les logs VM "
                          "(`journalctl -u sentinelle`).",
                    0xE74C3C,
                    module,
                ))
        elif issue == "echec":
            logger.warning(
                "Supervision : %s → echec (%d consécutif(s))",
                module, etat["echecs_consecutifs"][module],
            )
        else:
            logger.debug("Supervision : %s → %s", module, issue)

        _sauver_etat(etat)

    _MODULES_SES_NOTES.add(module)

    # Envois #logs HORS du verrou (réseau : ne doit pas bloquer les
    # autres modules du même tick).
    for emoji, message, couleur, module_destination in logs_a_envoyer:
        _envoyer_log(emoji, message, couleur=couleur, module=module_destination)


def _proposer_retry_auto(
    module: str,
    etat: dict,
    signature: str | None = None,
) -> tuple[str, str, int] | None:
    """Rejoue le module échoué après `délai` minutes, via le scheduler
    actif (job one-shot supervisé). Garde-fous :
      - max `max_tentatives` retries auto consécutifs (au-delà : le cron
        naturel reprend, on ne martèle pas une API en panne) ;
      - jamais deux retries en attente pour le même module ;
      - scheduler inactif (--once, tests) → None, le cron reprendra.

    Délai et nombre de tentatives sont ceux de `core.budget_api` POUR CE
    MODULE : 5 min × 4 par défaut, mais 15 min × 2 pour `lancements` —
    LL2 plafonne à 15 req/h, un retry rapide ne ferait que reboucler sur
    le garde-fou `LL2_INTERVAL_MIN` en consommant des slots (demande 03/10).

    Retourne un message #logs pour l'échec INITIAL (« problème détecté »
    + heure du retry) et pour un retry manqué (« retry manqué —
    prochaine tentative à HHhMM »), ou le message final quand la borne
    est atteinte. L'appelant envoie HORS du verrou d'état.
    """
    from sentinelle.core.budget_api import retry_du_module

    delai_min, max_tentatives = retry_du_module(module)
    # La carte #logs affiche la politique RÉELLE du module, sans la
    # présenter comme une « exception » : `lancements` = 15 min × 2.
    politique = f"{delai_min} min × {max_tentatives}"
    retries = etat.setdefault("retries_auto", {})
    deja = retries.get(module, 0)
    en_retry = module in _RETRIES_EN_COURS
    if module == "apod":
        # Demande 01/10 : l'APOD gère son PROPRE retry (chaîne dédiée
        # avec la DATE épinglée — voir modules/apod/main.py). Le retry
        # générique (sans date épinglée) ne s'applique pas : deux chaînes
        # concurrentes dupliqueraient jobs et alertes #logs.
        return None
    if _retry_auto_redondant(module):
        # Un cron plus court que le retry est déjà la reprise : ne pas
        # empiler deux cycles identiques. On garde UNE alerte initiale,
        # puis le retour à la normale ; pas de « retry manqué » toutes
        # les cinq minutes pendant une panne externe.
        #
        # `signature` permet de distinguer deux causes réelles dans le
        # même incident (ex. Scout 502 puis Fireball timeout) sans
        # répéter la même alerte à chaque tick. Sans signature, on garde
        # exactement le comportement historique par module.
        if signature:
            signatures = etat.setdefault("alertes_signatures", {})
            cle_signature = f"{module}|{signature}"
            if en_retry or signatures.get(cle_signature):
                return None
            signatures[cle_signature] = True
        else:
            alertes = etat.setdefault("alertes_echecs", {})
            if en_retry or alertes.get(module):
                return None
            alertes[module] = True
        from sentinelle.core.config import config

        cfg = (config.SCHEDULER_CONFIG or {}).get(module) or {}
        intervalle = intervalle_cron_minutes(cfg.get("frequency", ""))
        cadence = (
            f"toutes les {intervalle:g} min" if intervalle else "au prochain tick"
        )
        suffixe = f" — **{signature}**" if signature else ""
        return (
            "⚠️",
            f"`{module}` : **problème détecté**{suffixe} — le cycle a échoué ; "
            f"pas de retry auto, le cron naturel reprend ({cadence}).",
            0xE67E22,
        )
    if deja >= max_tentatives:
        logger.info(
            "Supervision : %s — %d retries auto déjà tentés, le cron naturel reprend",
            module, deja,
        )
        if en_retry:
            return (
                "🔄",
                f"`{module}` : **retry manqué** — plus de tentative "
                "automatique, le cron naturel reprend.",
                0x3498DB,
            )
        return None

    try:
        import sentinelle.main as entry
        from sentinelle.core import scheduler as scheduler_mod

        # Fix 01/10 : lire la référence dans core.scheduler. En mode service
        # (`python -m sentinelle.main`), le module main s'exécute sous le nom
        # __main__ et `import sentinelle.main` crée une copie DISTINCTE où
        # SCHEDULER_ACTIF restait None → « scheduler inactif » à chaque
        # échec, retries jamais planifiés (logs VM du 01/10 07h20).
        scheduler = scheduler_mod.SCHEDULER_ACTIF
        if scheduler is None or not getattr(scheduler.scheduler, "running", False):
            logger.info("Supervision : scheduler inactif — retry de %s au prochain cron", module)
            return None
        if module not in entry.MODULES:
            return None

        job_id = f"retry_auto_{module}"
        # get_job = jobstore réel (fix 01/10) : un retry DÉJÀ EXÉCU n'est plus
        # « en attente » → la chaîne 1/2 → 2/2 peut se poursuivre.
        if scheduler.get_job(job_id):
            return None  # un retry est déjà en attente

        run_at = datetime.now(timezone.utc) + timedelta(minutes=delai_min)

        def _job():
            from sentinelle import main as main_mod

            # Retour utilisateur 05/10 : un succès VENANT du retry est
            # annoncé (« retry automatique réussi ») — noter_execution lit
            # ce drapeau pendant le cycle.
            _RETRIES_EN_COURS.add(module)
            try:
                main_mod.executer_module(module, dry_run=False)
            finally:
                _RETRIES_EN_COURS.discard(module)

        scheduler.schedule_one_time_task(
            module_name=module, task_func=_job, run_at=run_at, task_id=job_id
        )
        retries[module] = deja + 1
        logger.warning(
            "🔄 Retry auto de %s planifié à %s (%d/%d)",
            module, run_at.isoformat(), deja + 1, max_tentatives,
        )
        if not en_retry:
            # Retour 12/11 (transits) : sans ce message, #logs recevait
            # « retour à la normale » après un retry réussi sans avoir
            # jamais annoncé l'échec initial. On annonce le problème ET
            # l'heure du retry programmé.
            prochaine = run_at.astimezone(ZoneInfo("Europe/Paris"))
            heure = f"{prochaine.hour}h{prochaine.minute:02d}"
            return (
                "⚠️",
                f"`{module}` : **problème détecté** — le cycle a échoué ; "
                f"retry automatique à **{heure}** "
                f"(tentative {deja + 1}/{max_tentatives}) — {politique}.",
                0xE67E22,
            )
        prochaine = run_at.astimezone(ZoneInfo("Europe/Paris"))
        heure = f"{prochaine.hour}h{prochaine.minute:02d}"
        return (
            "🔄",
            f"`{module}` : **retry manqué** — prochaine tentative à "
            f"**{heure}** — {politique}.",
            0x3498DB,
        )
    except Exception as exc:
        logger.error("Retry auto de %s impossible : %s", module, exc)
        return None


def dernier_passage(module: str) -> datetime | None:
    """L'heure du dernier passage connu du module (None si jamais)."""
    etat = _charger_etat()
    info = etat["executions"].get(module)
    if not info:
        return None
    try:
        return datetime.fromisoformat(info["ts"])
    except (KeyError, ValueError):
        return None


# ════════════════════════════════════════════════════════════════
# Parse des crons (config.yaml) → intervalle minimal entre passages
# ════════════════════════════════════════════════════════════════

def intervalle_cron_minutes(cron: str) -> float | None:
    """Intervalle MINIMAL entre deux déclenchements du cron (minutes).

    Approach conservatrice : on prend le pas le plus fin que l'expression
    garantit. Exemples :
      "*/10 * * * *"  → 10
      "0 */2 * * *"   → 120
      "0 3,15 * * *"  → min(12h entre 3h et 15h, 12h inverse) = 720 —
                        mais d'un jour à l'autre 3h→15h→3h = 720/720 : OK 720
      "0 6,18 * * *"  → 720
      "0 0 * * *"     → 1440 (quotidien)
      "0 8,21 * * *"  → 780 (21h → 8h lendemain) — min(13h, 11h) = 660 ??
      "0 * * * *"     → 60
    Pour les listes d'heures on calcule les écarts entre heures consécutives
    (avec wrap 24h) et on prend le PLUS PETIT — ainsi on alerte seulement
    si le module dépasse son plus court cycle normal.

    FIX 15/10 (fausse alerte « programme_soir toujours en retard ») : le
    champ jour-de-semaine (5ᵉ) était IGNORÉ. Le cron du programme du soir
    est "0 19 * * 5,6" — 19h, VENDREDI + SAMEDI uniquement (choix 11/10 :
    « on ne sort que le week ») — mais le parse le lisait comme un
    quotidien 1×/jour → limite 1,5 j, donc du dimanche au jeudi le
    superviseur criait au retard alors que AUCUN tir n'était dû.
    Quand un dow restreint est présent, on retourne l'intervalle
    ENTRE DEUX JOURS CONSECUTIFS SUSCEPTIBLES (ex : ven→sam = 1 j,
    sam→ven = 6 j → le plus grand écart, car le module peut légitimement
    rester silencieux jusqu'à 6 jours) — c'est la cadence la plus longue
    GARANTIE entre deux tirs du cron, celle que l'obligation horaire
    doit respecter.
    """
    base = _intervalle_sans_dow(cron)
    if base is None:
        return None
    try:
        parts = cron.split()
        dow_f = parts[4] if len(parts) == 5 else "*"
    except (ValueError, IndexError):
        return base
    jours = _parse_dow(dow_f)
    if not jours or len(jours) >= 7:
        return base  # aucun jour exempté : cadence normale
    # Écart max (en jours, wrap 7) entre deux jours consécutifs DE LA
    # LISTE — c'est le silence le plus long QUE LE CRON LUI-MÊME prévoit.
    tri = sorted(jours)
    ecart_max_j = max(
        ((tri[(i + 1) % len(tri)] - d) % 7 or 7)
        for i, d in enumerate(tri)
    )
    return max(base, ecart_max_j * 1440.0)


def _parse_dow(champ: str) -> list[int]:
    """Champ jour-de-semaine cron → liste d'ints (0-6, 0 = dimanche).

    Formes couvertes (les seules du config.yaml) : '*', '5', '5,6',
    '1-5'. '*/2' et les noms ('MON') → [] (non reconnu : cadence normale,
    on ne sur-alerte pas).
    """
    if champ == "*":
        return []
    jours: list[int] = []
    for morceau in champ.split(","):
        morceau = morceau.strip()
        if "-" in morceau and not morceau.endswith("-"):
            try:
                a, b = morceau.split("-", 1)
                jours.extend(range(int(a), int(b) + 1))
            except ValueError:
                return []
        elif morceau.isdigit():
            jours.append(int(morceau))
        else:
            return []  # '*/2', 'MON'… : forme non couverte → neutre
    return [j % 7 for j in jours if 0 <= j <= 7]


def _intervalle_sans_dow(cron: str) -> float | None:
    """L'ANCIENNE logique (minute/heure seulement), extraite telle quelle
    pour que `intervalle_cron_minutes` n'ajoute QUE la prise en compte du
    jour-de-semaine. Tous les tests historiques du parse restent valides.
    """
    try:
        parts = cron.split()
        if len(parts) != 5:
            return None
        minute_f, hour_f, _day, _month, _dow = parts

        # Minutes "*/n" ou fixe
        if minute_f.startswith("*/"):
            pas_min = float(minute_f[2:])
            if hour_f in ("*",) or hour_f.startswith("*/"):
                return pas_min
            # minute étoilée mais heures fixes : pas d'heures → plusieurs/h
            heures = _parse_liste(hour_f)
            return pas_min if len(heures) > 1 or hour_f == "*" else None
        minutes = _parse_liste(minute_f)

        if hour_f == "*":
            # chaque heure à la minute donnée → intervalle 60
            return 60.0
        if hour_f.startswith("*/"):
            return 60.0 * float(hour_f[2:])

        heures = _parse_liste(hour_f)
        if not heures or not minutes:
            return None
        if len(heures) == 1:
            return 1440.0  # une fois par jour
        # écarts entre heures consécutives (+ wrap) — le plus petit × 60
        heures_triees = sorted(heures)
        ecart_min = min(
            (heures_triees[(i + 1) % len(heures_triees)] - h) % 24 or 24
            for i, h in enumerate(heures_triees)
        )
        return ecart_min * 60.0
    except (ValueError, IndexError):
        return None


def _parse_liste(champ: str) -> list[int]:
    """'3,15' → [3, 15] ; '*' → [] ; '*/2' → [] (géré ailleurs)."""
    if champ == "*" or champ.startswith("*/"):
        return []
    return [int(x) for x in champ.split(",") if x.strip().lstrip("-").isdigit()]


# ════════════════════════════════════════════════════════════════
# Vérification des obligations horaires (le « watchdog » de crons)
# ════════════════════════════════════════════════════════════════

def verifier_obligations(sched_cfg: dict, maintenant: datetime | None = None) -> list[str]:
    """Pour chaque module activé du config.yaml : a-t-il tourné dans son
    intervalle × MARGE_RETARD ? Alerte #logs UNE fois par retard (l'état
    d'alerte vit en BDD, s'apaise au retour du module).

    Retourne la liste des modules en retard (pour les tests).
    """
    now = maintenant or datetime.now(timezone.utc)
    en_retard: list[str] = []
    logs_a_envoyer: list[tuple[str, str, int, str]] = []

    with _VERROU_ETAT:
        etat = _charger_etat()

        for module, cfg in sched_cfg.items():
            if not isinstance(cfg, dict) or not cfg.get("enabled", False):
                continue
            intervalle = intervalle_cron_minutes(cfg.get("frequency", ""))
            if intervalle is None:
                continue  # cron illisible : l'autocheck valide déjà le format
            limite = timedelta(minutes=intervalle * MARGE_RETARD)

            info = etat["executions"].get(module)
            dernier = None
            if info:
                try:
                    dernier = datetime.fromisoformat(info["ts"])
                except (KeyError, ValueError):
                    dernier = None
            if dernier is None:
                # Jamais vu tourner : on ne crie pas tout de suite (démarrage),
                # on note — si au PROCHAIN battement il n'a toujours pas tourné,
                # la date de création du bot fera foi. Simple : on considère
                # l'heure de démarrage de la supervision comme point de départ.
                etat["executions"].setdefault(module, {"ts": now.isoformat(), "issue": "jamais_vu"})
                continue
            if dernier.tzinfo is None:
                dernier = dernier.replace(tzinfo=timezone.utc)

            # Un boot tombé DANS la fenêtre de tolérance explique le trou :
            # au pire un tick a été sauté, on repart du démarrage. Un boot
            # bien APRÈS le dernier passage ne masque rien — le silence est
            # réel (cf. le commentaire de DEMARRAGE_PROCESSUS).
            reference = dernier
            if DEMARRAGE_PROCESSUS > dernier and (DEMARRAGE_PROCESSUS - dernier) <= limite:
                reference = DEMARRAGE_PROCESSUS

            # Un cycle OUVERT est une activité, pas un silence (retour 11/11 :
            # #logs a crié « aucune exécution depuis 29 min » pendant qu'un
            # cycle `lancements` de 20 min traitait des rapports Firefly).
            # On ne mesure donc pas le silence depuis la dernière FIN tant
            # que le cycle tourne — avec une borne : passé 3 × la limite, le
            # cycle est bloqué et l'alerte doit partir.
            debut_cycle = _DEBUTS_CYCLES.get(module)
            if debut_cycle is not None:
                if debut_cycle.tzinfo is None:
                    debut_cycle = debut_cycle.replace(tzinfo=timezone.utc)
                if now - debut_cycle <= limite * 3:
                    if etat["alertes_retard"].get(module):
                        en_retard.append(module)
                    continue
                reference = max(reference, debut_cycle)

            retard = (now - reference) > limite
            alerte_active = etat["alertes_retard"].get(module, False)

            if retard and not alerte_active:
                # Un redémarrage peut avoir avalé le premier tick post-boot :
                # on laisse 30 min au scheduler avant de crier au silence.
                if (now - DEMARRAGE_PROCESSUS) < GRACE_DEMARRAGE:
                    logger.info(
                        "Supervision : %s en retard mais grâce de démarrage "
                        "active (%s depuis le boot) — pas d'alerte",
                        module, _duree_txt(now - DEMARRAGE_PROCESSUS),
                    )
                    continue
                logs_a_envoyer.append((
                    "⏰", f"`{module}` : **aucune exécution depuis "
                          f"{_duree_txt(now - dernier)}** (attendu ≤ "
                          f"{_duree_txt(limite)}) — cron/fetch/recalcul probablement "
                          "resté silencieux, à vérifier.",
                    0xE74C3C,
                    module,
                ))
                etat["alertes_retard"][module] = True
                en_retard.append(module)
            elif not retard and alerte_active:
                logs_a_envoyer.append((
                    "✅", f"`{module}` : de nouveau dans les temps (dernier passage "
                          f"{_duree_txt(now - dernier)}).",
                    0x2ECC71,
                    module,
                ))
                etat["alertes_retard"][module] = False
            elif retard:
                # retard déjà signalé : on ne re-spamme pas, mais on trace
                logger.warning("Supervision : %s toujours en retard", module)
                en_retard.append(module)

        _sauver_etat(etat)

    for emoji, message, couleur, module_destination in logs_a_envoyer:
        _envoyer_log(emoji, message, couleur=couleur, module=module_destination)
    return en_retard


def verifier_gateway(maintenant: datetime | None = None) -> bool:
    """Alerte UNE fois si la gateway reste déconnectée au-delà du seuil.

    La reconnexion native de discord.py n'est jamais doublée : ce contrôle
    se contente de lire l'état daté par les callbacks. Les webhooks et les
    jobs continuent de tourner pendant une déconnexion ; seules les
    commandes et les boutons sont indisponibles.
    """
    try:
        from sentinelle.core.commandes import bot_commandes

        info = bot_commandes.etat_connexion(maintenant)
    except Exception as exc:
        logger.debug("Watchdog gateway indisponible : %s", exc)
        return False

    if not info.get("configuree"):
        return False

    alerte = False
    logs_a_envoyer: list[tuple[str, str, int]] = []
    with _VERROU_ETAT:
        etat = _charger_etat()
        active = bool(etat.get("alertes_gateway"))
        if info.get("durable") and not active:
            etat["alertes_gateway"] = True
            _sauver_etat(etat)
            minutes = max(1, int(info.get("deconnectee_depuis_s", 0)) // 60)
            logs_a_envoyer.append((
                "⚠️",
                f"`gateway Discord` : **déconnectée depuis {minutes} min** — "
                "les webhooks et les jobs continuent, mais les commandes slash "
                "et les boutons ne répondent plus. La reconnexion native de "
                "discord.py reste seule responsable ; aucune relance du service "
                "n'est déclenchée.",
                0xE67E22,
            ))
            alerte = True
        elif info.get("connectee") and active:
            etat["alertes_gateway"] = False
            _sauver_etat(etat)
            logs_a_envoyer.append((
                "✅",
                "`gateway Discord` : **rétablie** — commandes et boutons de "
                "nouveau disponibles.",
                0x2ECC71,
            ))
            alerte = True

    for emoji, message, couleur in logs_a_envoyer:
        _envoyer_log(emoji, message, couleur=couleur)
    return alerte


def verifier_webhooks(maintenant: datetime | None = None) -> list[str]:
    """Alerte les destinations webhook durablement mortes, puis leur retour.

    `discord_sender` ne fait que compter les échecs. Le superviseur est le
    seul émetteur : une alerte par incident et un rétablissement, jamais
    un message par envoi raté. Une destination publique reste dans le
    `#logs` public ; aucune alerte ne fuit vers le privé.
    """
    from sentinelle.core import sante_webhooks

    destinations: list[str] = []
    logs_a_envoyer: list[tuple[str, str, int, bool]] = []
    with _VERROU_ETAT:
        etat = _charger_etat()
        actives = etat.setdefault("alertes_webhooks", {})
        modifie = False
        for destination, info in sante_webhooks.etats(maintenant).items():
            public = destination.startswith("public:")
            if info["durable"] and not info["alerte_envoyee"]:
                sante_webhooks.marquer_alerte(destination)
                actives[destination] = True
                modifie = True
                destinations.append(destination)
                details = []
                if info["statut"]:
                    details.append(f"HTTP {info['statut']}")
                if info["type"]:
                    details.append(info["type"])
                suffixe = f" ({', '.join(details)})" if details else ""
                logs_a_envoyer.append((
                    "⚠️",
                    f"`webhook {destination}` : **injoignable de façon durable** "
                    f"— {info['echecs']} échec(s) consécutif(s){suffixe}. "
                    "Les notifications de cette destination ne partent plus ; "
                    "vérifier l'URL et les droits. Aucun renvoi automatique "
                    "n'est effectué (risque de doublon).",
                    0xE67E22,
                    public,
                ))
            elif info["retabli"]:
                sante_webhooks.marquer_retablissement(destination)
                if actives.get(destination):
                    actives[destination] = False
                    modifie = True
                    destinations.append(destination)
                    logs_a_envoyer.append((
                        "✅",
                        f"`webhook {destination}` : **rétabli** — les "
                        "notifications repartent.",
                        0x2ECC71,
                        public,
                    ))
        if modifie:
            _sauver_etat(etat)

    for emoji, message, couleur, public in logs_a_envoyer:
        _envoyer_log(emoji, message, couleur=couleur, public=public)
    return destinations


def _duree_txt(delta: timedelta) -> str:
    total_min = int(delta.total_seconds() // 60)
    if total_min < 60:
        return f"{total_min} min"
    heures = total_min // 60
    if heures < 24:
        return f"{heures} h{total_min % 60:02d}"
    return f"{heures // 24} j {heures % 24} h"


# ════════════════════════════════════════════════════════════════
# Alerte #logs (anti-flood simple : une seule par type et module)
# ════════════════════════════════════════════════════════════════

_ERREURS_SIGNALLEES: set[str] = set()


def _envoyer_log(
    emoji: str,
    message: str,
    couleur: int = 0xE74C3C,
    module: str | None = None,
    *,
    public: bool | None = None,
) -> None:
    """Envoie dans le #logs du serveur qui porte le module supervisé.

    Les modules publics (digest, pont temps réel, journal public…) sont
    supervisés dans le #logs public. Aucun repli vers le privé : si le
    webhook public est absent ou refuse, l'alerte est tracée localement
    (journal + fichier de repli), jamais dans l'autre serveur.
    """
    import requests

    from sentinelle.core.config import config

    if public is None:
        public = module in MODULES_PUBLICS
    try:
        url = (
            config.get_webhook_public("logs")
            if public else
            config.get_webhook("logs")
        )
        if not url:
            logger.error(
                "Alerte supervision #logs %s : webhook absent",
                "public" if public else "privé",
            )
            from sentinelle.core.discord_log_handler import consigner_repli

            consigner_repli("supervision", f"{emoji} {message}")
            return
        payload = {"embeds": [{
            "title": f"{emoji} SUPERVISION",
            "description": message,
            "color": couleur,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "footer": {
                "text": (
                    "RADAR CELESTE · Superviseur public"
                    if public else
                    "SENTINELLE SPATIALE · Superviseur"
                )
            },
        }]}
        reponse = requests.post(url, json=payload, timeout=10)
        if not 200 <= getattr(reponse, "status_code", 0) < 300:
            logger.error(
                "Alerte supervision #logs %s refusée (HTTP %s)",
                "public" if public else "privé",
                getattr(reponse, "status_code", "?"),
            )
            from sentinelle.core.discord_log_handler import consigner_repli

            consigner_repli(
                "supervision",
                f"{emoji} {message} (HTTP {getattr(reponse, 'status_code', '?')})",
            )
            return
        # Retour utilisateur 05/10 : chaque message #logs laisse une trace
        # journalctl (preuve d'envoi, sinon le webhook restait muet côté VM).
        logger.info(
            "Supervision #logs %s : %s %s",
            "public" if public else "privé", emoji, message,
        )
    except Exception as exc:
        logger.error("Alerte supervision #logs impossible : %s", exc)
        from sentinelle.core.discord_log_handler import consigner_repli

        consigner_repli("supervision", f"{emoji} {message} ({type(exc).__name__})")


# ════════════════════════════════════════════════════════════════
# Battement périodique (job APScheduler toutes les 15 min)
# ════════════════════════════════════════════════════════════════

def battement(sched_cfg: dict | None = None) -> list[str]:
    """Un battement du superviseur : vérifie les obligations horaires.

    sched_cfg = config.SCHEDULER_CONFIG (dict du config.yaml).
    """
    if sched_cfg is None:
        from sentinelle.core.config import config

        sched_cfg = config.SCHEDULER_CONFIG
    en_retard = verifier_obligations(sched_cfg or {})
    verifier_gateway()
    verifier_webhooks()
    return en_retard
