"""Tests for translation service using Gemini."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import pytest

from sentinelle.modules.lancements.translation_service import (
    translate_launch,
    translate_launches,
    translate_to_french,
    _get_cache_key,
    _load_from_cache,
)


def test_get_cache_key_is_deterministic():
    """Cache key should be consistent for the same text."""
    text = "Hello world"
    key1 = _get_cache_key(text)
    key2 = _get_cache_key(text)

    assert key1 == key2


def test_translate_to_french_with_cached_value(tmp_path, monkeypatch):
    """Should return cached value if it exists."""
    monkeypatch.setattr(
        "sentinelle.modules.lancements.translation_service.CACHE_DIR",
        tmp_path,
    )

    text = "Hello world"
    cached_translation = "Bonjour le monde"

    # Create cache file
    cache_key = _get_cache_key(text)
    cache_file = tmp_path / f"{cache_key}.json"
    with open(cache_file, "w") as f:
        json.dump({"text": text, "translation": cached_translation}, f)

    result = translate_to_french(text)
    assert result == cached_translation


def test_translate_to_french_handles_none():
    """Should handle None input gracefully."""
    result = translate_to_french(None)
    assert result is None


def test_translate_to_french_handles_empty_string():
    """Should handle empty string input gracefully."""
    result = translate_to_french("")
    assert result == ""


def test_translate_to_french_calls_gemini_api(monkeypatch, tmp_path):
    """Should call Gemini API when text is not cached."""
    monkeypatch.setenv("GEMINI_API_KEY", "fake-gemini-key")
    monkeypatch.setattr(
        "sentinelle.modules.lancements.translation_service.CACHE_DIR",
        tmp_path,
    )

    mock_response = Mock()
    mock_response.text = "Bonjour le monde"

    mock_client = Mock()
    mock_client.models.generate_content.return_value = mock_response

    with patch("sentinelle.modules.lancements.translation_service.genai.Client", return_value=mock_client):
        result = translate_to_french("Hello world")

    assert result == "Bonjour le monde"
    mock_client.models.generate_content.assert_called_once()


def test_translate_to_french_fallback_on_error(monkeypatch):
    """Should return original text if translation fails."""
    monkeypatch.setenv("GEMINI_API_KEY", "fake-gemini-key")

    with patch(
            "sentinelle.modules.lancements.translation_service.genai.Client",
            side_effect=Exception("API error"),
    ):
        result = translate_to_french("Hello world")

    assert result == "Hello world"


def test_translate_launch_translates_description(monkeypatch):
    """Should translate launch description field."""
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    launch = {
        "id": "1",
        "name": "Demo Launch",
        "description": "A test mission",
        "status": "Go",
    }

    with patch(
        "sentinelle.modules.lancements.translation_service.translate_to_french",
        return_value="Une mission de test",
    ):
        result = translate_launch(launch)

    assert result["description"] == "Une mission de test"
    assert result["name"] == "Demo Launch"  # Name not translated


def test_translate_launches_translates_list():
    """Should translate all launches in a list."""
    launches = [
        {"id": "1", "description": "First mission"},
        {"id": "2", "description": "Second mission"},
    ]

    with patch(
        "sentinelle.modules.lancements.translation_service.translate_launch",
        side_effect=lambda x: {**x, "description": "Translated"},
    ):
        result = translate_launches(launches)

    assert len(result) == 2
    assert all(l["description"] == "Translated" for l in result)