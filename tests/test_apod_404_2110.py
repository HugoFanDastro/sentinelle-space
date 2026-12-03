"""
🛑 Crash APOD du 21/10 — l'image du jour n'est jamais arrivée à 07h30.

Ce que les logs VM montrent ce matin-là (05:30 UTC, donc 07:30 Paris) :
- APOD 2026-10-21 récupéré via WordPress (la source, elle, était saine) ;
- PUIS tous les modèles Gemini en échec : 503 "high demand" (pic de
  saturation à l'heure pile), puis 429 quota, et surtout 404 sur les
  modèles `pro` — « gemini-2.5-pro no longer available to new users »
  et « gemini-3.5-pro not found » (ABSENT de l'API, vérifié via
  client.models.list() à 07h50 depuis la VM).

Deux bugs en un :
1. La liste MODELS contenait deux modèles morts en FIN de liste :
   l'erreur finally élevée (last_err = la DERNIÈRE tentative) était
   donc un 404 au lieu du 503 du pic de saturation.
2. Le garde-fou de run_apod_module ne déclenchait avis de retard +
   chaîne de retry dédiée (30 min × 12, date épinglée) que si
   `"503" in str(e)` → le 404 n'a rien déclenché : ni message dans le
   salon, ni retry, résultat « l'APOD de ce matin n'est pas arrivée »
   sans aucune trace côté salon (une panne invisible = le pire cas).

Correctifs d'incarnés ici :
- translation_service.MODELS : modèles morts purgés, remplacés par
  gemini-3.1-pro-preview (EXISTE et recommandé par le message d'erreur
  officiel de l'API) ;
- run_apod_module : TOUTE exception de traduction déclenche le mécanisme
  (503, 429, 404, timeout…) — un moteur IA indisponible est TOUJOURS
  une indisponibilité transitoire retentable.
"""

import asyncio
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


# ── 1. La liste de modèles ne contient plus de modèle mort ───────────────

def test_la_liste_gemini_ne_contient_plus_les_modeles_morts():
    """Ce matin, gemini-3.5-pro (ABSENT de l'API) et gemini-2.5-pro
    (404 « no longer available to new users ») épuisaient la chaîne de
    repli et devenaient l'erreur FINALE levée. Ils sont purgés."""
    from sentinelle.modules.apod.translation_service import APODTranslationService

    for model in APODTranslationService.MODELS:
        assert model not in ("gemini-3.5-pro", "gemini-2.5-pro"), model

    # Le remplaçant recommandé par le message d'erreur de l'API lui-même
    assert "gemini-3.1-pro-preview" in APODTranslationService.MODELS


# ── 2. Un 404 (pas juste un 503) déclenche avis + chaîne de retry ────────

def _fetch_ok():
    """La source de données était SAINe ce matin — c'est la traduction qui
    a crashé. On simule un APOD complet, comme le 21/10."""

    async def _fake(date=None):
        return {
            "date": "2026-10-21",
            "title": "Phobos Moon Over Mars",
            "explanation": "An interesting sky over Mars.",
            "url": "https://apod.nasa.gov/apod/image/test.png",
            "media_type": "image",
        }

    return _fake


def _process_apod_404():
    async def _fake(**kwargs):
        # L'exception FINALE levée le 21/10 : le 404 du dernier modèle
        # mort, PAS le 503 initial du pic de saturation.
        raise RuntimeError(
            "Erreur traduction APOD: 404 NOT_FOUND. {'error': {'code': 404, "
            "'message': 'This model models/gemini-2.5-pro is no longer "
            "available to new users.', 'status': 'NOT_FOUND'}}"
        )

    return _fake


def _scheduler_factice(jobs):
    from sentinelle.core import scheduler as sched_mod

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
            jobs.append({"module": module_name, "func": task_func,
                         "run_at": run_at, "id": task_id})

    return _Fake()


def _etat_retry_propre():
    from sentinelle.core import database as db
    from sentinelle.core.retry_manager import _nettoyer_retard

    today = "2026-10-21"
    _nettoyer_retard(f"apod-{today.replace('-', '')}")
    conn = db.get_connection()
    conn.execute(
        "DELETE FROM source_state WHERE module LIKE 'retry:apod-%'"
    )
    conn.commit()
    conn.close()


def test_un_404_gemini_declenche_avis_et_chaine_retry(monkeypatch):
    """Le cas réel du 21/10 : crash de traduction avec un 404 (pas 503)
    → AVIS de retard dans le salon + retry APOD planifié avec la date
    épinglée. Avant le fix : ni l'un ni l'autre, panne invisible."""
    _etat_retry_propre()
    jobs = []
    monkeypatch.setattr(
        "sentinelle.core.scheduler.SCHEDULER_ACTIF", _scheduler_factice(jobs)
    )

    appels = []

    def _fake_post(url, json=None, timeout=10):
        appels.append((url, json))

        class _Resp:
            status_code = 204

        return _Resp()

    monkeypatch.setattr("requests.post", _fake_post)

    from sentinelle.modules.apod import apod_service as svc
    svc.DERNIERE_ERREUR_API = None

    with patch.object(apod_main, "fetch_apod", _fetch_ok()), patch.object(
        apod_main, "process_apod", _process_apod_404()
    ):
        result = asyncio.run(apod_main.run_apod_module(dry_run=False))

    assert result is False

    avis = [payload for _url, payload in appels if payload and "EN RETARD" in str(payload)]
    assert len(avis) == 1, f"avis de retard attendu, reçu {len(appels)} post(s)"

    assert len(jobs) == 1, "la chaîne de retry doit être planifiée même sur 404"
    assert jobs[0]["id"].startswith("retry_apod-")


def test_le_503_reste_le_bon_cas_de_declenchement(monkeypatch):
    """Régression : l'ancien comportement 503 → avis + retry reste debout."""
    _etat_retry_propre()
    jobs = []
    monkeypatch.setattr(
        "sentinelle.core.scheduler.SCHEDULER_ACTIF", _scheduler_factice(jobs)
    )

    appels = []

    def _fake_post(url, json=None, timeout=10):
        appels.append((url, json))

        class _Resp:
            status_code = 204

        return _Resp()

    monkeypatch.setattr("requests.post", _fake_post)

    from sentinelle.modules.apod import apod_service as svc
    svc.DERNIERE_ERREUR_API = None

    async def _fake_process(**kwargs):
        raise RuntimeError("Erreur traduction APOD: 503 high demand")

    with patch.object(apod_main, "fetch_apod", _fetch_ok()), patch.object(
        apod_main, "process_apod", _fake_process
    ):
        asyncio.run(apod_main.run_apod_module(dry_run=False))

    avis = [payload for _url, payload in appels if payload and "EN RETARD" in str(payload)]
    assert len(avis) == 1
    assert len(jobs) == 1
