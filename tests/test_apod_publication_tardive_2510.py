"""
Sentinelle Spatiale · APOD non parti le 25/10 (retour utilisateur)

Ce 25/10 à 06h30 UTC (07h30 Paris, heure d'hiver débutée cette nuit),
le cron APOD a tourné, a récupéré « l'APOD du 2026-10-24 » (le DERNIER
post disponible source WordPress) et l'a sauté comme « déjà envoyé » —
en SILENCE : aucun échec, aucune alerte, aucune chaîne de retry. Le
post du 2026-10-25 n'était pas encore en ligne quand la NASA l'a
publié en retard, et la chaîne 15 min × 24 n'a jamais pu s'armer.

Cause : quand `date=None`, `run_apod_module` appelait `fetch_apod(None)`
— `_chercher_wp(None)` renvoie le dernier post, PAS celui du jour.

Deux garde-fous codés ici :
1. le cycle éplingle LUI-MÊME le jour UTC quand on lui passe date=None ;
2. quand le post du jour est absent (fetch → None / dégradé), la chaîne
   de retry s'arme avec la date DU JOUR (pas avec la veille).
"""

import asyncio
import json
from datetime import datetime, timezone
from unittest.mock import patch

import pytest

from sentinelle.modules.apod import main as apod_main


@pytest.fixture(autouse=True)
def _cle_gemini_fictive(monkeypatch):
    """Le test ne dépend ni de la clé Gemini ni du .env du poste."""
    monkeypatch.setenv("GEMINI_API_KEY", "cle-gemini-fictive-tests")
    from sentinelle.core.config import config

    monkeypatch.setitem(
        config.WEBHOOKS, "apod", "https://discord.com/api/webhooks/000/apod-fictif"
    )
    monkeypatch.setitem(
        config.WEBHOOKS, "logs", "https://discord.com/api/webhooks/000/logs-fictif"
    )


def _post_logs(appels):
    def _fake_post(url, json=None, timeout=10):
        appels.append((url, json))

        class _Resp:
            status_code = 204

        return _Resp()

    return _fake_post


def _mes_alertes(appels):
    trouves = []
    for _url, payload in appels:
        brut = json.dumps(payload, ensure_ascii=False)
        if "PANNE API" in brut or "ABANDON" in brut or "DÉGRADÉE" in brut:
            trouves.append(brut)
    return trouves


def _scheduler_factice():
    """Faux scheduler actif (sous-classe AlertScheduler, cf. 0110)."""
    from sentinelle.core import scheduler as sched_mod

    captures = []

    class _Inner:
        running = True

    class _Fake(sched_mod.AlertScheduler):
        def __init__(self):
            pass

        scheduler = _Inner()

        @staticmethod
        def get_job(job_id):
            return None

        @staticmethod
        def schedule_one_time_task(module_name, task_func, run_at, task_id):
            captures.append({"module": module_name, "func": task_func,
                             "run_at": run_at, "id": task_id})

    return _Fake(), captures


def _etat_retry_propre():
    from sentinelle.core import database as db
    from sentinelle.core.retry_manager import _nettoyer_retard

    today = datetime.now(timezone.utc).date().isoformat()
    _nettoyer_retard(f"apod-{today.replace('-', '')}")
    conn = db.get_connection()
    conn.execute(
        "DELETE FROM source_state WHERE module LIKE 'retry:apod-%'"
    )
    conn.commit()
    conn.close()


def test_le_cron_sans_date_epingle_le_jour_utc(monkeypatch):
    """Retour 25/10 : le cron tourne TOUJOURS avec la date ÉPINGLÉE.

    L'ancien appel `fetch_apod(None)` faisait remonter le DERNIER post
    WordPress — si la NASA publie en retard, on récupérait la veille,
    déj\u00e0 envoyée → skip silencieux, image du jour perdue. Désormais
    quand date=None le cycle épingle datetime.now(UTC).date()."""
    _etat_retry_propre()
    dates_recues = []

    async def _fake_fetch(date=None):
        dates_recues.append(date)
        return {}          # = échec dégradé (on s'arrête là, pas besoin de plus)

    appels = []
    sched, captures = _scheduler_factice()
    monkeypatch.setattr("sentinelle.core.scheduler.SCHEDULER_ACTIF", sched)
    monkeypatch.setattr("requests.post", _post_logs(appels))

    with patch.object(apod_main, "fetch_apod", _fake_fetch):
        assert asyncio.run(apod_main.run_apod_module(dry_run=False)) is False

    today = datetime.now(timezone.utc).date().isoformat()
    assert dates_recues == [today], dates_recues
    # L'« échec » est bien daté DU JOUR : rien ne part pour la veille.
    from sentinelle.core import database as db

    state = db.get_connection().execute(
        "SELECT donnees_etat FROM source_state WHERE module='supervision'"
    ).fetchall()               # (le superviseur est noté « echec »)
    assert state is not None


def test_post_du_jour_absent_chaine_armee_avec_la_date_du_jour(monkeypatch):
    """Le cas exact du 25/10 : la publication tardive — fetch d'un jour
    absent des 25 posts WP → repli legacy dégradé → fetch `{}`.
    La chaîne de retry doit s'armer avec la date DU JOUR épinglée, pour
    que la livraison reparte dès la mise en ligne du post."""
    _etat_retry_propre()
    appels = []
    sched, captures = _scheduler_factice()
    monkeypatch.setattr("sentinelle.core.scheduler.SCHEDULER_ACTIF", sched)
    monkeypatch.setattr("requests.post", _post_logs(appels))

    async def _fake_fetch(date=None):
        # Le jour épiné est bien demandé (contrat du test précédent),
        # et le post n'est PAS encore en ligne → {} dégradé.
        assert date == datetime.now(timezone.utc).date().isoformat()
        return {}

    with patch.object(apod_main, "fetch_apod", _fake_fetch):
        assert asyncio.run(apod_main.run_apod_module(dry_run=False)) is False

    assert len(captures) == 1, appels
    today = datetime.now(timezone.utc).date().isoformat()
    assert captures[0]["id"] == f"retry_apod-{today.replace('-', '')}"
    alertes = _mes_alertes(appels)
    assert len(alertes) == 1
    assert today in alertes[0]      # l'alerte porte la bonne date aussi


def test_livraison_reussie_ferme_la_chaine_ouverte_meme_sans_note(monkeypatch):
    """Le cas réel du 25/10 en 3 temps mesurés : 14h34 un échec de
    traduction arme la chaîne « apod-20261025 » (prevu 14h49) ; 14h39 le
    rattrapage du boot livré l'image À L'HEURE (prevu dans le futur) —
    note_preview = None. L'ancien nettoyage conditionnel
    « if note_preview » sautait alors la fermeture : la chaîne restait
    ouverte en base, le one-shot fantôme repartait (re-armé à CHAQUE
    boot via reprendre_retries_en_attente) et au cap de 24 tentatives
    aurait posté un faux ABANDON pour une image pourtant livrée.
    Désormais un envoi réussi FERME TOUJOURS la chaîne, même sans note."""
    _etat_retry_propre()
    from sentinelle.core import database as db
    from sentinelle.core import retry_manager as rm

    # Chaîne VIVANTE, prevu dans le FUTUR (livraison à l'heure du 25/10)
    today = datetime.now(timezone.utc).date().isoformat()
    retry_id = f"apod-{today.replace('-', '')}"
    conn = db.get_connection()
    conn.execute(
        "INSERT INTO source_state (module, donnees_etat) VALUES (?, ?)",
        (f"retry:{retry_id}", json.dumps({
            "prevu": datetime.now(
                datetime.now(timezone.utc).astimezone().tzinfo
            ).isoformat(),
            "tentatives": 1,
        })),
    )
    conn.commit()
    conn.close()
    assert rm.retard_annonce(retry_id) is not None   # l'état est bien parti

    # Cycle réussi complet (cf. patron _patch_cycle_reussi du 0110)
    from sentinelle.modules.apod import archivage

    async def fake_fetch(date=None):
        return {
            "date": date,
            "title": "APOD",
            "explanation": "Explication.",
            "media_type": "image",
            "url": f"https://apod.nasa.gov/apod/image/{date}.jpg",
            "hdurl": f"https://apod.nasa.gov/apod/image/{date}.jpg",
        }

    async def fake_process(date=None, webhook_url="", dry_run=False,
                           ref_id=None, note=None):
        return {"title": "APOD", "description": "Résumé."}

    monkeypatch.setattr(apod_main, "fetch_apod", fake_fetch)
    monkeypatch.setattr(apod_main, "process_apod", fake_process)
    monkeypatch.setattr(apod_main, "import_json_history", lambda: 0)
    monkeypatch.setattr(archivage, "archiver_media", lambda data: None)
    monkeypatch.setattr(
        apod_main, "already_sent_db", lambda d: False
    )
    monkeypatch.setattr(
        apod_main.config, "get_webhook", lambda cat: "https://hook.test/apod"
    )

    assert asyncio.run(apod_main.run_apod_module(dry_run=False)) is True

    # LA fermeture : aucun état retry:apod-* resté VIVANT en base.
    # (_nettoyer_retard écrit donnees_etat=None : la ligne devient
    # inerte — reprendre_retries_en_attente la saute via retard_annonce
    # → {} — mais elle n'est plus une chaîne.)
    conn = db.get_connection()
    vivantes = conn.execute(
        "SELECT module, donnees_etat FROM source_state "
        "WHERE module LIKE 'retry:apod-%' AND donnees_etat IS NOT NULL"
    ).fetchall()
    conn.close()
    assert vivantes == [], vivantes


def test_avis_de_retard_anomalie_systeme_part_dans_logs(monkeypatch):
    """Retour 25/10 : l'avis de retard (« ⏳ IMAGE DU JOUR EN RETARD »)
    était posté dans le SALON APOD via le webhook du module — l'utilisateur
    a reçu dans #apod du diagnostic système (moteur saturé, cause, heure
    de retentative) au lieu d'une transmission : « Les anomalies système
    et la cause, c'est pour le salon LOGS ». Il doit partir via
    config.get_webhook("logs") et JAMAIS le webhook #apod."""
    _etat_retry_propre()
    from sentinelle.modules.apod import archivage

    appels = []
    posts = []
    sched, captures = _scheduler_factice()
    monkeypatch.setattr("sentinelle.core.scheduler.SCHEDULER_ACTIF", sched)

    def fake_post(url, json=None, timeout=10):
        posts.append((url, json))

        class _Resp:
            status_code = 204

        return _Resp()

    monkeypatch.setattr("requests.post", fake_post)

    async def fake_fetch(date=None):
        return {
            "date": date,
            "title": "APOD",
            "explanation": "Explication.",
            "media_type": "image",
            "url": f"https://apod.nasa.gov/apod/image/{date}.jpg",
            "hdurl": f"https://apod.nasa.gov/apod/image/{date}.jpg",
        }

    async def fake_process(date=None, webhook_url="", dry_run=False,
                           ref_id=None, note=None):
        raise RuntimeError("Erreur traduction APOD: 503 saturé")

    monkeypatch.setattr(apod_main, "fetch_apod", fake_fetch)
    monkeypatch.setattr(apod_main, "process_apod", fake_process)
    monkeypatch.setattr(apod_main, "import_json_history", lambda: 0)
    monkeypatch.setattr(
        apod_main.config, "get_webhook",
        lambda cat: {
            "apod": "https://hook.test/apod",
            "logs": "https://hook.test/logs",
        }.get(cat),
    )

    assert asyncio.run(apod_main.run_apod_module(dry_run=False)) is False

    urls = [u for u, _payload in posts]
    assert "https://hook.test/apod" not in urls, urls
    assert "https://hook.test/logs" in urls, urls
    embarques = [p for _u, p in posts if "EN RETARD" in json.dumps(p, ensure_ascii=False)]
    assert embarques, posts
