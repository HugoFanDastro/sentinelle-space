"""
🩺 SENTINELLE SPATIALE — Auto-check au démarrage (Phase 5.3)

Avant de lancer la surveillance, on vérifie que TOUT est en place :
  - secrets .env (Gemini, webhooks ; NASA optionnelle depuis le P01)
  - config.yaml lisible (lieux, crons)
  - migrations BDD à jour
  - éphémérides DE421 présentes (sinon les modules "calcul" planteraient
    au premier cron — sur la VM elles sont pré-téléchargées par install_vm.sh)

En cas de problème CRITIQUE (webhook/secrets manquants) : un SEUL message
dans #logs (pas de spam), et le scheduler ne démarre PAS.
Les avertissements non-bloquants (éphémérides à télécharger…) sont listés
mais laissent le bot démarrer.

Usage : appelé automatiquement par run_scheduler() ; testable à part :
    .venv/bin/python -m sentinelle.main --autocheck
"""

import logging
import sqlite3
from pathlib import Path

logger = logging.getLogger("autocheck")

EPHEMERIDES = Path("data") / "ephemerides" / "de421.bsp"


def executer_autocheck(config) -> tuple[bool, list[str]]:
    """Vérifie la configuration complète. Retourne (ok, problemes_critiques).

    ok = False → un problème CRITIQUE interdit le démarrage ; la liste
    contient les erreurs (prêtes à être envoyées dans #logs).
    """
    erreurs: list[str] = []
    avertissements: list[str] = []

    # ── 1. Secrets .env ──────────────────────────────────────────
    if not config.GEMINI_API_KEY:
        erreurs.append("GEMINI_API_KEY absente du .env (traductions/résumés HS)")
    if not config.NASA_API_KEY:
        # P01 (26/11/2026) : la clé NASA n'est plus requise — WordPress
        # est la source APOD officielle, sans clé. Le repli api.nasa.gov
        # (archivé le 01/12/2026) est simplement désactivé.
        logger.info(
            "NASA_API_KEY absente — APOD via WordPress uniquement "
            "(repli legacy désactivé)."
        )

    webhooks_manquants = [
        nom for nom, url in config.WEBHOOKS.items() if not url
    ]
    if webhooks_manquants:
        erreurs.append(
            f"Webhooks absents du .env : {', '.join('WEBHOOK_' + w.upper() for w in webhooks_manquants)}"
        )

    if config.MODE_TEST:
        avertissements.append(
            "MODE_TEST ACTIF : tout part dans #test (salons publics vides)"
        )

    # ── 2. config.yaml minimal ───────────────────────────────────
    if not config.LIEUX:
        erreurs.append("config.yaml : aucune section 'lieux' (calculs topocentriques HS)")
    jobs_actifs = [
        m for m, cfg in config.SCHEDULER_CONFIG.items()
        if isinstance(cfg, dict) and cfg.get("enabled")
    ]
    if not jobs_actifs:
        erreurs.append("config.yaml : aucun job scheduler activé")

    # ── 3. BDD accessible + migrations ───────────────────────────
    try:
        from sentinelle.core import database as db

        conn = sqlite3.connect(db.DB_PATH)
        tables = {
            r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        appliquees = set()
        if "schema_migrations" in tables:
            appliquees = {
                r[0] for r in conn.execute(
                    "SELECT nom FROM schema_migrations"
                ).fetchall()
            }
        conn.close()
        attendues = {"events", "alert_schedule", "posted_messages", "source_state"}
        manquantes = attendues - tables
        migrations = {p.name for p in db.MIGRATIONS_DIR.glob("*.sql")}
        en_attente = migrations - appliquees
        if manquantes:
            avertissements.append(
                f"Tables BDD manquantes ({', '.join(sorted(manquantes))}) "
                "→ migrations appliquées maintenant"
            )
        if en_attente:
            avertissements.append(
                f"Migrations BDD en attente ({', '.join(sorted(en_attente))}) "
                "→ appliquées maintenant"
            )
        if manquantes or en_attente:
            db.appliquer_migrations()
    except Exception as exc:
        erreurs.append(f"BDD inaccessible : {exc}")

    # ── 4. Éphémérides DE421 ─────────────────────────────────────
    if not EPHEMERIDES.exists():
        avertissements.append(
            "Éphémérides DE421 absentes — téléchargement auto (~17 Mo) au "
            "premier module 'calcul' ; prévoir data/ephemerides/ accessible en écriture"
        )

    # ── Rapport ──────────────────────────────────────────────────
    for e in erreurs:
        logger.error(f"❌ {e}")
    for a in avertissements:
        logger.warning(f"⚠️  {a}")
    if erreurs:
        logger.error("🛑 Auto-check : démarrage refusé tant que ces problèmes persistent.")
    else:
        logger.info(
            "✅ Auto-check OK — %d job(s) planifié(s)%s",
            len(jobs_actifs),
            " (mode test)" if config.MODE_TEST else "",
        )
    return (not erreurs), erreurs


def alerter_echec_une_fois(problemes: list[str]) -> None:
    """UN message dans #logs (jamais de spam) si le démarrage est refusé."""
    try:
        from sentinelle.core.discord_log_handler import send_error_to_discord

        send_error_to_discord(
            "auto-check",
            "Démarrage REFUSÉ — configuration incomplète :\n- " + "\n- ".join(problemes),
        )
    except Exception as exc:
        logger.error("Impossible d'alerter #logs : %s", exc)
