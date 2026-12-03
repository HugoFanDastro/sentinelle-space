"""Translation and summarization service for launches using AI."""

from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
from typing import Any

from google import genai

from sentinelle.core.env_file import charger_env

_PROJECT_ROOT = Path(__file__).resolve().parents[3]
ENV_FILE = charger_env(defaut=_PROJECT_ROOT / ".env")

logger = logging.getLogger(__name__)

CACHE_DIR = _PROJECT_ROOT / ".cache" / "translations"
CACHE_DIR.mkdir(parents=True, exist_ok=True)

def _get_gemini_key() -> str | None:
    """Get Gemini API key from environment (allows dynamic updates in tests)."""
    return os.getenv("GEMINI_API_KEY")

def _get_cache_key(text: str, lang: str = "fr") -> str:
    """Generate a cache key from text content."""
    return hashlib.md5(f"{text}:{lang}".encode()).hexdigest()

def _load_from_cache(text: str, lang: str = "fr") -> str | None:
    """Load translated text from cache if it exists."""
    cache_key = _get_cache_key(text, lang)
    cache_file = CACHE_DIR / f"{cache_key}.json"

    if cache_file.exists():
        try:
            with open(cache_file) as f:
                data = json.load(f)
                logger.debug("Cache hit for translation")
                return data.get("translation")
        except (json.JSONDecodeError, IOError) as e:
            logger.warning(f"Cache read failed: {e}")

    return None

def _save_to_cache(text: str, translation: str, lang: str = "fr") -> None:
    """Save translated text to cache."""
    cache_key = _get_cache_key(text, lang)
    cache_file = CACHE_DIR / f"{cache_key}.json"

    try:
        with open(cache_file, "w") as f:
            json.dump({"text": text, "translation": translation}, f)
        logger.debug("Translation cached")
    except IOError as e:
        logger.warning(f"Cache write failed: {e}")

# Modèles essayés en cascade (retour 30/09 : gemini-2.0-flash retiré de
# l'API → 404 permanent ; même logique de fallback que l'APOD).
MODELES = [
    "gemini-3.8-flash",
    "gemini-3.7-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash",
    "gemini-flash-latest",
]

# Retour 13/11 : sans borne, un appel Gemini 429/503 a laissé la fiche
# suspendue ~3 min ; le J-1 Starship n'est parti qu'à 06h33Z. Une alerte
# ne doit jamais attendre la traduction : 8 s par requête, puis repli VO.
GEMINI_TIMEOUT_MS = 8000


def translate_to_french(text: str | None) -> str | None:
    """Translate text to French using Gemini API with caching.

    Args:
        text: Text to translate.

    Returns:
        French translation or original text if translation fails.
    """
    if not text:
        return text

    # Check cache first
    cached = _load_from_cache(text)
    if cached:
        return cached

    api_key = _get_gemini_key()
    if not api_key:
        logger.warning("GEMINI_API_KEY not set, skipping translation")
        return text

    try:
        # Configure the client (timeout par requête — jamais d'attente
        # illimitée sur une fiche de lancement).
        client = genai.Client(
            api_key=api_key,
            http_options=genai.types.HttpOptions(timeout=GEMINI_TIMEOUT_MS),
        )

        response = None
        dernier_erreur = None
        for modele in MODELES:
            try:
                response = client.models.generate_content(
                    model=modele,
                    contents=f"Traduis le texte suivant en français. Réponds uniquement avec la traduction:\n\n{text}",
                )
                break
            except Exception as e:
                logger.warning("Gemini %s indisponible (%s), essai suivant", modele, str(e)[:120])
                dernier_erreur = e

        if response is None or not getattr(response, "text", None):
            raise dernier_erreur or RuntimeError("aucun modèle Gemini disponible")

        translation = response.text.strip()

        _save_to_cache(text, translation)
        logger.info("Translated text (cache saved)")
        return translation

    except Exception as e:
        logger.error(f"Translation API failed: {e}")
        return text


def get_cached_translation(text: str | None) -> str | None:
    """Traduction française DÉJÀ en cache, sans appel Gemini.

    La diffusion publique relit la trace des messages privés : le privé a
    déjà traduit la même description. Ce lecteur ne doit jamais déclencher
    d'appel API supplémentaire (règle « zéro appel externe » du public).
    """
    if not text:
        return None
    return _load_from_cache(text)


def translate_launch(launch: dict[str, Any]) -> dict[str, Any]:
    """Translate relevant fields in a launch record to French.

    Args:
        launch: Launch record from LL2.

    Returns:
        Launch record with translated fields.
    """
    translated = launch.copy()

    # Translate description if present
    if launch.get("description"):
        translated["description"] = translate_to_french(launch["description"])

    # Optionally translate status
    if launch.get("status"):
        translated["status"] = translate_to_french(launch["status"])

    return translated

def translate_launches(launches: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Translate a list of launches to French."""
    return [translate_launch(launch) for launch in launches]
