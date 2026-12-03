"""
Sentinelle Spatiale · Quota Gemini FREE épuisé — 429 signalé (25/10)

Réel du 25/10 14h34 UTC, mesuré sur la VM : tous les modèles Gemini
répondent 429 RESOURCE_EXHAUSTED avec « Please retry in 16h25m » et
limit: 0 pour gemini-3.1-pro (PAS offert au Free Tier). L'ancien code
levait RuntimeError : le cycle APOD plantait.

Deux garde-fous codés ici :
1. translate_and_summarize : 429 → dict {"degraded": True} (PAS de
   levée, PAS de cache — sinon la dégradation serait définitive) ;
2. depuis le 26/11/2026, le 503 « high demand » suit la MÊME
   dégradation : l'ancienne exception partait sur la chaîne générique
   10 min, sans plafond, avec un avis #logs à chaque essai.

Retour 25/11/2026 : le signal "degraded" est CONSERVÉ (contrat stable),
mais son consommateur ne publie plus l'image dégradée — « c'est français
ou rien ». process_apod renvoie None et main.py arme la chaîne de retry
45 min × 27 (≈ 20 h) avec la date épinglée ; l'image part en français,
avec sa note de retard. 429 et 503 partagent cette chaîne bornée.
"""

import json
from unittest.mock import patch

import pytest

from sentinelle.modules.apod.translation_service import APODTranslationService
import sentinelle.modules.apod.translation_service as tsvc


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


def _service_avec_client_qui_leve(err: Exception):
    """Un service dont le client.models.generate_content lève `err`
    sur TOUS les modèles/testatives (429 : aucune variante ne passe)."""
    svc = tsvc.APODTranslationService()
    fake_client = type("FakeClient", (), {})()
    fake_client.models = type("FakeModels", (), {})()
    fake_client.models.generate_content = lambda *a, **kw: (_ for _ in ()).throw(err)
    fake_client.models.list = lambda: []
    return svc, fake_client


def test_429_quota_epuise_est_une_degradation_pas_un_crash():
    """Le cas réel du 25/10 : 429 RESOURCE_EXHAUSTED (quota, retriable
    dans 16 h) → dict dégradé au contrat, JAMAIS de RuntimeError, et
    RIEN n'est mis en cache (une dégradation est provisoire). Depuis le
    25/11, ce dict ne signifie plus « publier en anglais » : process_apod
    l'intercepte et n'envoie rien (voir tests/test_apod_retry_0110.py)."""
    fake_err = RuntimeError(
        "429 RESOURCE_EXHAUSTED. {'error': {'code': 429, 'message': "
        "'You exceeded your current quota... Please retry in 16h25m...'}}"
    )
    svc, fake_client = _service_avec_client_qui_leve(fake_err)
    enviado_en_cache = []
    svc.cache_manager = type("FakeCache", (), {})()
    svc.cache_manager.get = lambda key: None
    svc.cache_manager.set = lambda key, val: enviado_en_cache.append(val)

    with patch.object(svc, "client", fake_client, create=True):
        raised = None
        try:
            result = svc.translate_and_summarize("A Title", "An explanation.")
        except Exception as exc:
            raised = exc

    assert raised is None, repr(raised)
    assert result["degraded"] is True
    assert result["cause"] == "429"
    assert result["summary_fr"] == ""
    assert enviado_en_cache == []          # pas de cache du dégradé


def test_503_high_demand_suit_la_meme_degradation_bornee_que_429():
    """Retour 26/11/2026 : le 503 « high demand » n'est plus une exception
    générique (10 min, un avis #logs par essai, sans plafond). C'est la
    même indisponibilité que le 429 : dict dégradé, aucun cache, et la
    chaîne APOD bornée 45 min × 27 s'en charge."""
    fake_err = RuntimeError(
        "503 UNAVAILABLE. {'error': {'code': 503, 'message': "
        "'The model is overloaded. Please try again later.'}}"
    )
    svc, fake_client = _service_avec_client_qui_leve(fake_err)
    cache = []
    svc.cache_manager = type("FakeCache", (), {})()
    svc.cache_manager.get = lambda key: None
    svc.cache_manager.set = lambda key, val: cache.append(val)

    with patch.object(svc, "client", fake_client, create=True):
        raised = None
        try:
            result = svc.translate_and_summarize("A Title", "An explanation.")
        except Exception as exc:
            raised = exc

    assert raised is None, repr(raised)
    assert result["degraded"] is True
    assert result["cause"] == "503"
    assert result["summary_fr"] == ""
    assert cache == []                     # pas de cache d'un 503


def test_resultat_valide_n_est_pas_marque_degrade():
    """Régression : un cycle NORMAL (200 OK) doit rester au contrat
    title_fr/description_fr/summary_fr SANS clé degraded — sinon l'embed
    gagnait systématiquement la mention « traduction indisponible »."""
    svc = tsvc.APODTranslationService()
    ret_valide = json.dumps({
        "title_fr": "Titre traduit",
        "description_fr": "Description traduite",
        "summary_fr": "Résumé",
    })

    fake_client = type("FakeClient", (), {})()
    fake_client.models = type("FakeModels", (), {})()

    class _Resp:
        text = ret_valide

    fake_client.models.generate_content = lambda *a, **kw: _Resp()
    svc.cache_manager = type("FakeCache", (), {})()
    svc.cache_manager.get = lambda key: None
    appels_cache = []
    svc.cache_manager.set = lambda key, val: appels_cache.append(val)

    with patch.object(svc, "client", fake_client, create=True):
        result = svc.translate_and_summarize("A Title", "An explanation.")

    assert result["title_fr"] == "Titre traduit"
    assert result["summary_fr"] == "Résumé"          # le résumé part
    assert result.get("degraded") is not True
    assert result["cached"] is False                 # mis en cache après coup
    assert len(appels_cache) == 1

def test_batch_resume_un_seul_appel_et_ordre_preserve():
    """Idée 10 : deux actualités d'une même mission = UN appel Gemini.
    Le JSON peut revenir dans n'importe quel ordre, la liste résultat doit
    rester alignée sur les blocs d'entrée."""
    svc = tsvc.APODTranslationService()
    appels = []

    class _Resp:
        text = json.dumps({
            "summaries": [
                {"index": 2, "summary_fr": "Deuxième résumé."},
                {"index": 1, "summary_fr": "Premier résumé."},
            ]
        })

    fake_client = type("FakeClient", (), {})()
    fake_client.models = type("FakeModels", (), {})()
    fake_client.models.generate_content = (
        lambda *a, **kw: appels.append(kw) or _Resp()
    )
    svc.cache_manager = type("FakeCache", (), {})()
    svc.cache_manager.get = lambda key: None
    svc.cache_manager.set = lambda key, val: None

    with patch.object(svc, "client", fake_client, create=True):
        resultat = svc.translate_and_summarize_batch([
            {"titre": "JUICE un", "description": "Premier communiqué."},
            {"titre": "JUICE deux", "description": "Deuxième communiqué."},
        ])

    assert resultat == ["Premier résumé.", "Deuxième résumé."]
    assert len(appels) == 1
    assert "JUICE deux" in appels[0]["contents"]
