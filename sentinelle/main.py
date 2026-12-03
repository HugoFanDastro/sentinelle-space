"""
📡 SENTINELLE SPATIALE — Point d'entrée principal (2.1.4)

Lance le planificateur avec les fréquences du config.yaml
(par défaut, en arrière-plan, un job cron par module activé).

Usage :
    python -m sentinelle.main                      # scheduler permanent
    python -m sentinelle.main --once apod          # exécute apod maintenant, puis quitte
    python -m sentinelle.main --once apod --date 2025-05-06    # APOD d'une date précise
    python -m sentinelle.main --once apod --dry-run            # construit l'embed SANS envoyer

Le mode dry-run (5.2.1) n'envoie rien sur Discord et ne marque rien
comme envoyé : idéal pour tester sans polluer les salons.
"""

import asyncio
import functools
import logging
import os
import sys
import time
from pathlib import Path

from sentinelle.core.env_file import charger_env

# Racine du projet → charge les secrets AVANT tout import de module. Le
# fichier peut être externe via SENTINELLE_ENV_FILE (hors OneDrive).
BASE_DIR = Path(__file__).resolve().parent.parent
ENV_FILE = charger_env(defaut=BASE_DIR / ".env")

# Consoles Windows en cp1252 : les emojis des logs ne doivent pas crasher
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("sentinelle")

# Instance du scheduler quand le mode permanent tourne (utilisée pour les
# retries planifiés, ex : APOD retardé par une saturation Gemini)
SCHEDULER_ACTIF = None


# ── Registre des modules ─────────────────────────────────────────
# Chaque entrée : callable(date=None, dry_run=False) -> bool (True = envoyé)
# Un module par catégorie ; les suivants arrivent avec leur phase roadmap.

def _run_apod(date=None, dry_run=False) -> bool:
    from sentinelle.modules.apod.main import run_apod_module
    return asyncio.run(run_apod_module(dry_run=dry_run, date=date))


def _run_lancements(date=None, dry_run=False) -> bool:
    from sentinelle.modules.lancements.launch_service import run_lancements
    nb = run_lancements(dry_run=dry_run)
    return nb > 0  # True = au moins une action Discord (annonce/alerte/résultat)


def _run_geocroiseurs(date=None, dry_run=False) -> bool:
    from sentinelle.modules.geocroiseurs.geo_service import run_geocroiseurs
    nb = run_geocroiseurs(dry_run=dry_run)
    return nb > 0


def _run_atmosphere(date=None, dry_run=False) -> bool:
    from sentinelle.modules.atmosphere.main import run_atmosphere
    # Scout + Fireball : 0 = aucun impacteur ni bolide retenu (calme)
    nb = run_atmosphere(dry_run=dry_run)
    return nb > 0


def _run_rentrees(date=None, dry_run=False) -> bool:
    """Rentrées Space-Track TIP : GP, analyse locale et fiches suivi."""
    from sentinelle.modules.rentrees.rentrees_service import run_rentrees

    nb = run_rentrees(dry_run=dry_run)
    return nb > 0


def _run_aurores(date=None, dry_run=False) -> bool:
    from sentinelle.modules.aurores.aurores_service import run_aurores
    run_aurores(dry_run=dry_run)
    # Le cycle est un succès même sans alerte : ciel calme = situation
    # normale (les alertes partent à la détection d'un épisode ≥ Kp 7).
    return True


def _run_eclipses(date=None, dry_run=False) -> bool:
    from sentinelle.modules.eclipses.eclipse_service import run_eclipses
    nb = run_eclipses(dry_run=dry_run)
    return nb > 0  # 0 = rien de neuf ni d'échéance atteinte (cycle normal)


def _run_meteores(date=None, dry_run=False) -> bool:
    from sentinelle.modules.meteores.meteores_service import run_meteores
    nb = run_meteores(dry_run=dry_run)
    return nb > 0  # 0 = aucun nouveau pic ni échéance (cycle normal)


def _run_cometes(date=None, dry_run=False) -> bool:
    from sentinelle.modules.cometes.cometes_service import run_cometes
    nb = run_cometes(dry_run=dry_run)
    return nb > 0  # 0 = aucune nouvelle comète sous le seuil (cycle normal)


def _run_transits(date=None, dry_run=False) -> bool:
    from sentinelle.modules.transits.mercure_service import run_transits_mercure
    from sentinelle.modules.transits.transits_service import run_transits_stations

    nb = run_transits_stations(dry_run=dry_run)
    nb += run_transits_mercure(dry_run=dry_run)
    return nb > 0


def _run_ciel_du_jour(date=None, dry_run=False) -> bool:
    from sentinelle.modules.ciel_du_jour.recap_service import run_ciel_du_jour
    # Le récap part chaque nuit même sans alerte : c'est un succès normal
    run_ciel_du_jour(dry_run=dry_run)
    return True


def _run_exoplanetes(date=None, dry_run=False) -> bool:
    from sentinelle.modules.exoplanetes.exoplanetes_service import run_exoplanetes
    nb = run_exoplanetes(dry_run=dry_run)
    return nb > 0  # 0 = aucune nouvelle confirmation (cycle normal)


def _run_cosmos_violent(date=None, dry_run=False) -> bool:
    from sentinelle.modules.cosmos_violent.cosmos_service import run_cosmos_violent
    nb = run_cosmos_violent(dry_run=dry_run)
    return nb > 0  # 0 = univers calme (cycle normal — GW en pause, pas d'ATel)


def _run_missions(date=None, dry_run=False) -> bool:
    from sentinelle.modules.missions.missions_service import run_missions
    nb = run_missions(dry_run=dry_run)
    return nb > 0  # 0 = aucune nouvelle news de mission (cycle normal)


def _run_actus(date=None, dry_run=False) -> bool:
    from sentinelle.modules.actus.actus_service import run_actus
    nb = run_actus(dry_run=dry_run)
    # 1 = journal livré OU créneau consommé (calme éditorial / déjà publié) ;
    # 0 = incident (toutes sources RSS KO) ou échec Discord → créneau laissé
    # ouvert pour rattrapage au prochain démarrage.
    return nb > 0


def _run_surveillance_flux(date=None, dry_run=False) -> bool:
    """Contrôle la santé des flux RSS officiels (404 ou flux vide)."""
    from sentinelle.core.surveillance_flux import surveiller_flux

    resultat = surveiller_flux(dry_run=dry_run)
    if not resultat and not dry_run:
        # Erreur interne du contrôle (pas une panne de flux) : on laisse le
        # superviseur la compter, comme tout module qui n'a pas pu tourner.
        from sentinelle.core import superviseur

        superviseur.noter_execution("surveillance_flux", "echec")
    return resultat > 0


def _run_veille(date=None, dry_run=False) -> bool:
    from sentinelle.modules.veille.veille_service import run_veille
    nb = run_veille(dry_run=dry_run)
    return nb > 0  # 1 = battement de cœur envoyé dans #logs


def _run_anecdotes(date=None, dry_run=False) -> bool:
    from sentinelle.modules.anecdotes.anecdotes_service import run_anecdotes
    # Transmission cosmique du matin : 0 = déjà envoyée / échec réseau
    # (retry au prochain cycle) — pas une anomalie.
    nb = run_anecdotes(dry_run=dry_run)
    return nb > 0


def _run_anecdotes_notes(date=None, dry_run=False) -> bool:
    from sentinelle.modules.anecdotes.anecdotes_notes import run_anecdotes_notes
    # Cueillette 6h45 des réactions ⭐1-5 de la veille + rapport #logs
    # (demande 02/10) : succès même à 0 note (récolte faite = le but) —
    # un plantage seul est noté par le wrapper.
    run_anecdotes_notes(dry_run=dry_run)
    return True


def _run_quiz(date=None, dry_run=False) -> bool:
    """Maintient la banque de questions (Gemini hors commande /quiz)."""
    from sentinelle.core import quiz

    # Un stock suffisant, ou Gemini indisponible, est un cycle normal :
    # le quiz continue avec les questions déjà en base.
    quiz.reapprovisionner_si_besoin(dry_run=dry_run)
    return True


def _run_diffusion_publique(date=None, dry_run=False) -> bool:
    """Digest du serveur communautaire (05/11) — 1 message par semaine.

    Rend True même désactivé (webhook absent) : l'absence de serveur
    public est un état normal, pas un échec à signaler au superviseur.
    """
    from sentinelle.modules.diffusion_publique import run_diffusion_publique

    return run_diffusion_publique(dry_run=dry_run)


def _run_recap_changements(date=None, dry_run=False) -> bool:
    """Point d'étape public : vérifie chaque heure les `feat(public):`."""
    from sentinelle.modules.recap_changements import run_recap_changements

    return run_recap_changements(dry_run=dry_run)


def _run_diffusion_temps_reel(date=None, dry_run=False) -> bool:
    """Diffusion temps réel vers les salons publics (05/11).

    Second consommateur de `posted_messages` : aucun appel API.
    `--date YYYY-MM-DD` déclenche le rejeu borné d'un APOD vers #apod
    (relit le post privé déjà envoyé, sans NASA/Gemini).
    """
    from sentinelle.modules.diffusion_temps_reel import (
        rejouer_apod_public,
        run_diffusion_temps_reel,
    )

    if date:
        return rejouer_apod_public(str(date), dry_run=dry_run) > 0 or dry_run
    return run_diffusion_temps_reel(dry_run=dry_run) > 0 or dry_run


def _run_anecdotes_public(date=None, dry_run=False) -> bool:
    """Transmission cosmique du serveur public — pool séparé, zéro Gemini."""
    from sentinelle.modules.anecdotes_public import run_anecdotes_public

    return run_anecdotes_public(dry_run=dry_run) > 0 or dry_run


def _run_niveaux_hebdo(date=None, dry_run=False) -> bool:
    """Récap hebdomadaire du serveur public (lundi 9h)."""
    from sentinelle.modules.niveaux_hebdo import run_niveaux_hebdo

    return run_niveaux_hebdo(dry_run=dry_run)


def _run_journal_public(date=None, dry_run=False) -> bool:
    """Journal de bord EXCLUSIF du serveur public (22h05).

    Ne recopie pas le #logs privé : raconte les publications du jour sur
    le public et l'état du pont temps réel (BDD seule, zéro API).
    """
    from sentinelle.core.logs_publics import run_journal_public

    return run_journal_public(dry_run=dry_run)


MODULES = {
    "apod": _run_apod,
    "lancements": _run_lancements,
    "geocroiseurs": _run_geocroiseurs,
    "atmosphere": _run_atmosphere,
    "rentrees": _run_rentrees,
    "aurores": _run_aurores,
    "eclipses": _run_eclipses,
    "meteores": _run_meteores,
    "cometes": _run_cometes,
    "transits": _run_transits,
    "ciel_du_jour": _run_ciel_du_jour,
    "exoplanetes": _run_exoplanetes,
    "cosmos_violent": _run_cosmos_violent,
    "missions": _run_missions,
    "actus": _run_actus,
    "surveillance_flux": _run_surveillance_flux,
    "veille": _run_veille,
    "anecdotes": _run_anecdotes,
    "anecdotes_notes": _run_anecdotes_notes,
    "quiz": _run_quiz,
    "diffusion_publique": _run_diffusion_publique,
    "recap_changements": _run_recap_changements,
    "diffusion_temps_reel": _run_diffusion_temps_reel,
    "anecdotes_public": _run_anecdotes_public,
    "niveaux_hebdo": _run_niveaux_hebdo,
    "journal_public": _run_journal_public,
}


# ── Mode 1 : exécution unique ────────────────────────────────────

# ── Un module ne tourne JAMAIS deux fois en même temps (04/10) ──────
# Le cron `lancements` (toutes les 10 min) et le réveil one-shot programmé
# sur le MÊME palier se déclenchent à la même seconde : le réveil est
# planifié à `échéance + marge`, or l'échéance tombe sur un tick du cron.
# Les deux cycles lisaient alors « palier envoye = 0 » et le posteaient
# TOUS LES DEUX. Constaté en réel le 04/10 à 01h00 : le rappel 7j du
# Falcon 9 Starlink 15-25 est parti en double, messages 1000000000000000001
# et 1000000000000000002 à 1,4 s d'intervalle (deux lignes dans
# posted_messages pour le palier 301).
# FIX DOUBLON 11/10 : le verrou vivait ICI en dict module-level — mais
# `python -m sentinelle.main` importe ce module sous le nom `__main__`
# PENDANT que le réveil one-shot (core.scheduler.programmer_reveil)
# importe la copie `sentinelle.main` : DEUX copies du module = DEUX
# dicts de verrous distincts = AUCUNE exclusion mutuelle réelle. Le cron
# */10 (23:00:00) et le réveil (23:00:08) ont tourné EN CONCURRENCE le
# 11/10 et le rappel 1j de Starlink 15-25 est parti 2 fois à 70 ms
# d'écart (posted_messages 59/60). Le verrou vit désormais dans
# `sentinelle.core.verrous_cycle` — importé sous le MÊME nom par les
# deux copies —, copie exacte du fix SCHEDULER_ACTIF (§9-6, fix 01/10).
from sentinelle.core.verrous_cycle import (
    ATTENTE_VERROU_MAX_S as _ATTENTE_VERROU_MAX_S,
    verrou_cycle as _verrou_cycle,
)


def executer_module(module_name: str, date=None, dry_run: bool = False) -> bool:
    """Exécute un module ET note le passage dans le superviseur
    (demande 30/09 : rien ne doit tourner en silence).

    issue notée :
      dry_run   — passage en dry-run (ne compte ni comme ok ni échec)
      ok        — le cycle a tourné, envoi ou ciel calme (retour True/False)
      echec     — le module s'est noté lui-même (API injoignable…) : sa note
                  est CONSERVÉE (fix 01/10 — l'ancien écrasement par « ok »
                  remettait échecs/retries à zéro à chaque cycle, d'où le
                  flood « tentative 1/2 » de la nuit du 30/09 au 01/10)
      plantage  — exception levée jusqu'ici (le superviseur alerte)
    """
    from sentinelle.core import superviseur

    # Journal de cycle : instantané AVANT le module, pour savoir ce qu'il
    # va enregistrer sans l'annoncer (journal_cycle déduit les « mouvements
    # discrets » de la BDD — plus aucun module n'a à le déclarer).
    from sentinelle.core import journal_cycle

    # Sérialisation du module (fix doublon 04/10, corrigé 13/10 : le
    # verrou est désormais partagé entre les copies __main__/sentinelle.main).
    verrou = _verrou_cycle(module_name)
    if not verrou.acquire(timeout=_ATTENTE_VERROU_MAX_S):
        logger.error(
            "⏳ Cycle %s ignoré : un autre cycle tournait depuis plus de %d s",
            module_name, int(_ATTENTE_VERROU_MAX_S),
        )
        return False
    try:
        avant = journal_cycle.instantane()

        superviseur.debut_cycle_module(module_name, dry_run=dry_run)
        try:
            resultat = MODULES[module_name](date=date, dry_run=dry_run)
        except Exception as exc:  # un crash ne doit jamais rester invisible
            logger.exception("❌ Le module %s a planté : %s", module_name, exc)
            superviseur.noter_execution(module_name, "plantage")
            superviseur.fin_cycle_module(module_name)
            return False

        try:
            discrets = journal_cycle.journaliser(module_name, avant, dry_run=dry_run)
            if discrets:
                logger.info(
                    "🔇 %d mouvement(s) discret(s) journalisé(s) dans #logs (%s)",
                    discrets, module_name,
                )
        except Exception:  # le journal ne doit JAMAIS casser un cycle
            logger.exception("Journal de cycle %s impossible (non bloquant)", module_name)

        # Fix 01/10 : si le module s'est noté lui-même (échec API explicite),
        # on respecte SA note — voir docstring ci-dessus.
        if not superviseur.module_sest_note(module_name):
            superviseur.noter_execution(module_name, "dry_run" if dry_run else "ok")
        superviseur.fin_cycle_module(module_name)
        return bool(resultat)
    finally:
        verrou.release()


def run_once(module_name: str, date=None, dry_run: bool = False) -> int:
    if module_name not in MODULES:
        logger.error(
            f"❌ Module '{module_name}' pas encore implémenté. "
            f"Modules disponibles : {', '.join(sorted(MODULES))}"
        )
        return 1

    label = " [DRY-RUN]" if dry_run else ""
    date_label = f" (date={date})" if date else ""
    logger.info(f"▶️  Exécution unique : {module_name}{date_label}{label}")

    envoye = executer_module(module_name, date=date, dry_run=dry_run)

    if dry_run:
        if envoye:
            logger.info("✅ Dry-run terminé : payload construit (rien envoyé, rien marqué)")
        else:
            logger.info("❌ Dry-run en échec : payload non construit (voir logs)")
    elif envoye:
        logger.info(f"✅ Module {module_name} : envoi effectué")
    else:
        logger.info(f"⏭️  Module {module_name} : rien à envoyer (doublon, ciel calme ou échec)")
    return 0 if envoye else 1


# ── Mode 2 : scheduler permanent ─────────────────────────────────

def run_scheduler() -> int:
    from sentinelle.core.config import config
    from sentinelle.core.scheduler import AlertScheduler
    from sentinelle.core import rattrapage_crons

    # ── Bannière de sécurité (5.2.2) ─────────────────────────────
    # MODE_TEST=1 dans .env → TOUT le bot poste dans le salon #test.
    # Bannière impossible à rater dans la console + rappel dans le salon.
    if config.MODE_TEST:
        logger.warning("=" * 64)
        logger.warning("🧪 MODE TEST ACTIF — TOUT le trafic est redirigé vers le salon #test")
        logger.warning("🧪 (WEBHOOK_TEST du .env). Désactiver : MODE_TEST=0 puis relancer.")
        logger.warning("=" * 64)
        try:
            import requests

            requests.post(
                config.WEBHOOK_TEST,
                json={"content": "🧪 **MODE TEST ACTIVÉ** — la Sentinelle poste désormais TOUT ici "
                      "(aucun salon public ne sera alimenté). Désactivation : `MODE_TEST=0` + relance."},
                timeout=10,
            )
        except Exception as exc:
            logger.warning("Bannière salon test non envoyée : %s", exc)

    # ── Auto-check 5.3 : ne pas surveiller avec une config cassée ──
    from sentinelle.core.autocheck import alerter_echec_une_fois, executer_autocheck

    ok, problemes = executer_autocheck(config)
    if not ok:
        alerter_echec_une_fois(problemes)
        logger.error("🛑 Scheduler NON démarré (voir les erreurs ci-dessus)")
        return 1

    # ── Amorçage du premier cycle de progression ────────────────
    # La base est prête (migration 010) mais vide au premier lancement :
    # /saison et /evenement répondraient « rien d'actif ». On garantit une
    # saison et un événement actifs, de façon idempotente. Sur une instance
    # sans serveur public, la fonction ne fait rien.
    try:
        from sentinelle.core.amorcage import amorcer_cycle_initial

        amorcage = amorcer_cycle_initial()
        if amorcage.get("ignore"):
            logger.info(
                "ℹ️  Amorçage saison/événement ignoré (%s)",
                amorcage["ignore"],
            )
        elif not amorcage.get("ok"):
            logger.error(
                "⚠️ Amorçage saison/événement incomplet : %s",
                "; ".join(amorcage.get("erreurs") or ["erreur inconnue"]),
            )
    except Exception:
        logger.exception("Amorçage saison/événement impossible (non bloquant)")

    scheduler = AlertScheduler()
    sched_cfg = config.SCHEDULER_CONFIG

    nb_jobs = 0
    for module_name, cfg in sched_cfg.items():
        if not isinstance(cfg, dict) or not cfg.get("enabled", False):
            continue
        if module_name not in MODULES:
            logger.info(f"⏭️  {module_name} : module pas encore implémenté, ignoré")
            continue

        # Supervision (demande 30/09) : chaque passage cron passe par le
        # wrapper qui note l'exécution (ok/plantage) en BDD.
        task_supervisee = functools.partial(
            executer_module, module_name
        )
        # Rattrapage (demande 01/10) : les modules éditoriaux gravent leur
        # tir cron en BDD — au démarrage, un créneau raté pendant un arrêt
        # (journal 20h, veille 💓, récap minuit, missions toutes les 3 h…)
        # est rejoué une fois.
        if module_name in rattrapage_crons.CANDIDATS:
            task_supervisee = rattrapage_crons.tache_marquee(
                module_name, task_supervisee
            )
        scheduler.schedule_recurring_task(
            module_name=module_name,
            task_func=task_supervisee,
            cron_expression=cfg.get("frequency"),
            task_id=f"recurring_{module_name}",
        )
        nb_jobs += 1

    if nb_jobs == 0:
        logger.error("❌ Aucun module implémenté à planifier — scheduler arrêté")
        return 1

    # ── Superviseur d'obligations horaires (demande 30/09) ──────
    # Toutes les 15 min : chaque module activé du config.yaml doit avoir
    # tourné dans son intervalle cron × marge — sinon ALERTE #logs (une
    # fois par retard, apaisée au retour). Les échecs consécutifs d'un
    # module (retries internes compris) sont aussi comptés.
    from sentinelle.core import superviseur

    scheduler.schedule_recurring_task(
        module_name="supervision",
        task_func=functools.partial(superviseur.battement, sched_cfg),
        frequency_minutes=15,
        task_id="recurring_supervision",
    )
    nb_jobs += 1
    logger.info("🛰️  Superviseur d'exécution actif (battement 15 min)")

    # ── Budget API (demande 03/10) ───────────────────────────────
    # Chaque module tape une API qui a ses propres limites. On affiche
    # au boot la charge quotidienne RÉELE (cron × requêtes/cycle) face
    # au plafond de chaque API : un cron resserré à l'excès se voit
    # immédiatement. Jamais bloquant — `tests/test_budget_api.py` est
    # le vrai garde-fou (il fait échouer la CI).
    try:
        from sentinelle.core import budget_api

        logger.info(budget_api.resume())
        dep = budget_api.depassements()
        if dep:
            logger.error(
                "🚨 Budget API : marge de sécurité FRANCHÉE sur %d API(s) — "
                "un cron est trop serré (voir tableau ci-dessus)",
                len(dep),
            )
    except Exception:
        logger.exception("Audit budget API impossible (non bloquant)")

    # ── Protocole d'inauguration (6.2) — NEUTRALISÉ DEPUIS P08 ───
    # La mission est en service depuis le 01/10/2026. Le chemin historique
    # `SENTINELLE_JOUR_J=1` purgeait les salons et vidait les événements :
    # il n'est plus câblé au démarrage. Une variable posée par erreur ne
    # peut donc plus rien détruire ; le démarrage est TOUJOURS nominal.
    if config.DISCORD_TOKEN:
        if os.getenv("SENTINELLE_JOUR_J", "") == "1":
            logger.warning(
                "⚠️  SENTINELLE_JOUR_J=1 ignoré — protocole d'inauguration "
                "neutralisé (P08), aucune purge ne sera faite"
            )
        logger.info(
            "ℹ️  Protocole d'inauguration neutralisé — démarrage NOMINAL, "
            "salons et événements intacts"
        )
    else:
        logger.info("ℹ️  Pas de DISCORD_TOKEN : démarrage nominal en mode webhooks")

    # Exposer la référence scheduler AVANT le start : la reprise des
    # retries (juste après le start) passe par core.scheduler.SCHEDULER_ACTIF
    # (fix 01/10 T+6 : la reprise était appelée AVANT l'affectation →
    # « Scheduler non actif » à chaque boot, retry jamais replanifié).
    # Avant le start c'est inoffensif : planifier_retry vérifie aussi
    # scheduler.scheduler.running.
    global SCHEDULER_ACTIF
    SCHEDULER_ACTIF = scheduler

    # Fix 01/10 : exposer AUSSI la référence dans core.scheduler — en mode
    # `python -m sentinelle.main`, ce module-ci s'exécute sous le nom
    # __main__ et `import sentinelle.main` (superviseur, retry_manager) en
    # crée une copie DISTINCTE où SCHEDULER_ACTIF restait None.
    from sentinelle.core import scheduler as scheduler_mod

    scheduler_mod.SCHEDULER_ACTIF = scheduler

    scheduler.start()

    # Surveillance des flux RSS officiels : contrôle immédiat au boot, dans
    # un thread daemon — la ligne finale de surveillance ne doit jamais
    # attendre des appels réseau. Le job récurrent prend le relais ensuite.
    try:
        from sentinelle.core import surveillance_flux

        surveillance_flux.lancer_verification_boot()
    except Exception:
        logger.exception("Surveillance des flux RSS au boot impossible (non bloquant)")

    # §9-7 bis : les jobs one-shot vivent en mémoire APScheduler ; un
    # redémarrage entre le dernier cycle et l'échéance les perd. On
    # rescanne les paliers à venir dès le boot (retour 12/11 : J-1 du
    # transit ISS 745 dû à 18h32, redémarrage à 18h25, parti à 20h).
    try:
        n_reveils = scheduler_mod.restaurer_reveils_boot()
        if n_reveils:
            logger.info("⏰ %d réveil(s) one-shot restauré(s) au démarrage", n_reveils)
    except Exception:
        logger.exception("Restauration des réveils impossible (non bloquant)")

    # Rentrées imminentes (< 12 h) : le one-shot 10 min vit en mémoire et
    # disparaît au redémarrage. On le réarme depuis l'état BDD sans réseau ;
    # le cron horaire reste le filet de sécurité.
    try:
        from sentinelle.modules.rentrees import rentrees_service

        if rentrees_service.planifier_si_imminent():
            logger.info("⏰ Suivi des rentrées imminentes réarmé au démarrage")
    except Exception:
        logger.exception("Réarmement des rentrées imminentes impossible (non bloquant)")

    # Reprendre les chaînes de retry laissées en attente par un précédent
    # arrêt (ex : APOD échoué pendant le cycle initial, avant que le
    # scheduler ne soit actif — demande 01/10). Jamais bloquant.
    try:
        from sentinelle.core import retry_manager

        n_retries = retry_manager.reprendre_retries_en_attente()
        if n_retries:
            logger.info("🔁 %d retry(s) en attente repris après redémarrage", n_retries)
    except Exception:
        logger.exception("Reprise des retries impossible (non bloquant)")

    # Rattrapage des crons ratés pendant l'arrêt (demande 01/10 : le
    # journal 20h du jour J n'est jamais parti — feu vert à 21h42).
    # Chaque tir des modules éditoriaux est gravé en BDD ; tout créneau
    # dû et non gravé est rejoué une fois (apod : date épinglée). Premier
    # lancement : simple graine. Jamais bloquant.
    try:
        crons_candidats = {
            module_name: cfg.get("frequency")
            for module_name, cfg in sched_cfg.items()
            if isinstance(cfg, dict)
            and cfg.get("enabled", False)
            and module_name in rattrapage_crons.CANDIDATS
        }
        nb_rattrapes = rattrapage_crons.rattraper_crons_manques(
            crons_candidats,
            {
                m: functools.partial(executer_module, m)
                for m in crons_candidats
            },
        )
        if nb_rattrapes:
            logger.info("⏪ %d cron(s) raté(s) rattrapé(s) au démarrage", nb_rattrapes)
    except Exception:
        logger.exception("Rattrapage des crons ratés impossible (non bloquant)")

    logger.info(f"🛰️  SENTINELLE SPATIALE en surveillance ({nb_jobs} job(s) actif(s))")
    for job in scheduler.get_next_run_times(limit=nb_jobs):
        logger.info(f"   ⏰ {job['job_id']} → prochain passage : {job['next_run']}")

    # 🛰️ Commandes slash (05/11) : gateway SORTANTE dédiée, `Intents.none()`
    # (aucun message de membre lu), réponses éphémères, LECTURE BDD seule.
    # Dans un thread daemon : `run_scheduler` est synchrone et `client.run()`
    # bloque. Désactivé si DISCORD_TOKEN/DISCORD_GUILD_ID manquent.
    from sentinelle.core.commandes import bot_commandes

    bot_commandes.demarrer()

    # 🛰️ Santé externe (05/11) : heartbeat SORTANT vers un service de
    # dead man's switch. Un ping entrant exigerait d'ouvrir un port (zéro
    # surface d'attaque) et une VM morte ne peut pas s'alerter elle-même.
    # Désactivé si SANTE_PING_URL est absent — jamais bloquant.
    from sentinelle.core import sante as sante_mod

    sante_mod.ping_sante(force=True)

    try:
        while True:
            time.sleep(60)
            sante_mod.ping_sante()
    except KeyboardInterrupt:
        logger.info("🛑 Arrêt demandé (Ctrl+C) — mise en veille de la Sentinelle")
        scheduler.stop()
    return 0


# ── CLI ──────────────────────────────────────────────────────────

def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(
        prog="python -m sentinelle.main",
        description="Sentinelle Spatiale — bot Discord passif (webhooks).",
    )
    parser.add_argument(
        "--once",
        metavar="MODULE",
        choices=sorted(MODULES),
        help="exécute un module une seule fois puis quitte (ex: --once apod)",
    )
    parser.add_argument(
        "--date",
        metavar="YYYY-MM-DD",
        help="date cible pour le module (ex: APOD d'une date passée)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="construit les embeds sans rien envoyer ni marquer (5.2.1)",
    )
    parser.add_argument(
        "--mode-test",
        action="store_true",
        help="vérifie la configuration du mode test (5.2.2) et sort",
    )
    parser.add_argument(
        "--autocheck",
        action="store_true",
        help="vérifie la configuration complète et sort (5.3)",
    )
    args = parser.parse_args()

    if args.mode_test:
        from sentinelle.core.config import config

        if config.MODE_TEST:
            logger.info("✅ Mode test ACTIF — tout le trafic part vers WEBHOOK_TEST")
        elif os.getenv("WEBHOOK_TEST"):
            logger.info("⚠️  WEBHOOK_TEST défini mais MODE_TEST=0 — mode test INACTIF")
        else:
            logger.info("ℹ️  WEBHOOK_TEST non défini dans .env — mode test indisponible")
        return 0

    if args.autocheck:
        from sentinelle.core.autocheck import executer_autocheck
        from sentinelle.core.config import config

        ok, _ = executer_autocheck(config)
        return 0 if ok else 1

    if args.once:
        return run_once(args.once, date=args.date, dry_run=args.dry_run)
    return run_scheduler()


if __name__ == "__main__":
    sys.exit(main())
