"""
🤖 SENTINELLE SPATIALE — Helper Gemini PARTAGÉ

Un seul point d'accès au client Gemini (clé .env) pour tous les modules :
  - `_gemini_service()` : client unique (lazy, jamais deux instances)
  - `demander_texte(service, prompt)` : texte brut, repli multi-modèles
  - `demander_json(service, prompt, type_attendu)` : JSON parse-safe

Jamais bloquant : si la clé est absente ou l'API saturée, les appelants
reçoivent None et gardent leur comportement de repli (titre brut…).
"""

import json
import logging
import os
import re

logger = logging.getLogger(__name__)

SERVICE = None  # client partagé (lazy)


def _gemini_service():
    """Client Gemini du projet — créé une seule fois, None si pas de clé."""
    global SERVICE
    if SERVICE is not None:
        return SERVICE
    if not os.getenv("GEMINI_API_KEY"):
        return None
    try:
        from sentinelle.modules.apod.translation_service import APODTranslationService

        SERVICE = APODTranslationService()
        return SERVICE
    except Exception as exc:
        logger.warning("Client Gemini indisponible : %s", exc)
        return None


def demander_texte(service, prompt: str) -> str | None:
    """Réponse texte brute, repli sur les modèles secondaires si saturation."""
    try:
        reponse = service.client.models.generate_content(
            model=service.MODELS[0], contents=prompt
        )
        return (reponse.text or "").strip()
    except Exception:
        for modele in service.MODELS[1:]:
            try:
                reponse = service.client.models.generate_content(
                    model=modele, contents=prompt
                )
                return (reponse.text or "").strip()
            except Exception:
                continue
    return None


def demander_json(service, prompt: str, type_attendu=list):
    """Réponse JSON stricte (tableau ou objet). None si illisible."""
    brut = demander_texte(service, prompt)
    if not brut:
        return None
    match = re.search(r"\[.*\]" if type_attendu is list else r"\{.*\}", brut, re.S)
    if not match:
        return None
    try:
        return json.loads(match.group(0))
    except (json.JSONDecodeError, ValueError):
        return None
