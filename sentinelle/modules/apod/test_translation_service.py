# sentinelle/modules/apod/test_translation_service.py

import pytest
import json
from unittest.mock import MagicMock, patch
from sentinelle.modules.apod.translation_service import APODTranslationService


@pytest.fixture
def translation_service():
    """Fixture pour créer un service avec mock de l'API key"""
    with patch.dict('os.environ', {'GEMINI_API_KEY': 'test-key'}):  # pragma: allowlist secret
        with patch('sentinelle.modules.apod.translation_service.genai.Client') as mock_client_class:
            with patch('sentinelle.modules.apod.translation_service.CacheManager') as mock_cache_class:
                mock_cache = MagicMock()
                mock_cache.get.return_value = None  # Pas de cache au départ
                mock_cache_class.return_value = mock_cache

                service = APODTranslationService()
                service.client = MagicMock()

                yield service


def test_translate_and_summarize_success(translation_service):
    """Test traduction/résumé réussi"""

    mock_response = MagicMock()
    mock_response.text = json.dumps({
        "title_fr": "Titre en français",
        "description_fr": "Description en français",
        "summary_fr": "Résumé court"
    })

    translation_service.client.models.generate_content.return_value = mock_response

    result = translation_service.translate_and_summarize(
        "English Title",
        "English Description"
    )

    assert result["title_fr"] == "Titre en français"
    assert result["description_fr"] == "Description en français"
    assert result["summary_fr"] == "Résumé court"
    assert result["cached"] is False


def test_cache_hit(translation_service):
    """Test récupération du cache"""

    mock_response = MagicMock()
    mock_response.text = json.dumps({
        "title_fr": "Titre",
        "description_fr": "Description",
        "summary_fr": "Résumé"
    })

    translation_service.client.models.generate_content.return_value = mock_response

    # Simule un vrai cache avec un dict
    cache_storage = {}

    def mock_get(key):
        return cache_storage.get(key)

    def mock_set(key, value):
        cache_storage[key] = value

    translation_service.cache_manager.get.side_effect = mock_get
    translation_service.cache_manager.set.side_effect = mock_set

    # Première requête
    result1 = translation_service.translate_and_summarize("Title", "Desc")
    assert result1["cached"] is False

    # Deuxième requête (devrait venir du cache, donc pas d'appel API)
    result2 = translation_service.translate_and_summarize("Title", "Desc")
    assert result2["cached"] is True
    assert result2["title_fr"] == "Titre"
    assert translation_service.client.models.generate_content.call_count == 1  # Appelé qu'une fois


def test_invalid_json_response(translation_service):
    """Test gestion d'erreur JSON invalide"""

    mock_response = MagicMock()
    mock_response.text = "Invalid JSON {{"

    translation_service.client.models.generate_content.return_value = mock_response

    with pytest.raises(ValueError, match="Erreur parsing JSON"):
        translation_service.translate_and_summarize("Title", "Description")


def test_missing_keys_in_response(translation_service):
    """Test gestion d'erreur clés manquantes"""

    mock_response = MagicMock()
    mock_response.text = json.dumps({
        "title_fr": "Titre",
        # Manque description_fr et summary_fr
    })

    translation_service.client.models.generate_content.return_value = mock_response

    with pytest.raises(ValueError, match="Réponse incomplète"):
        translation_service.translate_and_summarize("Title", "Description")