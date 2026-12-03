# sentinelle/cache/cache_manager.py

import json
import os
from pathlib import Path
from datetime import datetime, timedelta


class CacheManager:
    """Gestionnaire de cache simple avec fichiers JSON"""

    def __init__(self, cache_dir: str = ".cache"):
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(exist_ok=True)
        self.ttl_hours = 24  # TTL par défaut

    def _get_cache_file(self, key: str) -> Path:
        """Retourne le chemin du fichier cache"""
        return self.cache_dir / f"{key}.json"

    def set(self, key: str, value: str, ttl_hours: int = None) -> None:
        """Stocke une valeur en cache"""
        ttl = ttl_hours or self.ttl_hours
        data = {
            "value": value,
            "expires_at": (datetime.now() + timedelta(hours=ttl)).isoformat()
        }
        cache_file = self._get_cache_file(key)
        with open(cache_file, 'w', encoding='utf-8') as f:
            json.dump(data, f)

    def get(self, key: str) -> str | None:
        """Récupère une valeur du cache"""
        cache_file = self._get_cache_file(key)

        if not cache_file.exists():
            return None

        try:
            with open(cache_file, 'r', encoding='utf-8') as f:
                data = json.load(f)

            # Vérifier l'expiration
            expires_at = datetime.fromisoformat(data["expires_at"])
            if datetime.now() > expires_at:
                cache_file.unlink()  # Supprimer le fichier expiré
                return None

            return data["value"]
        except (json.JSONDecodeError, KeyError):
            return None

    def delete(self, key: str) -> None:
        """Supprime une entrée du cache"""
        cache_file = self._get_cache_file(key)
        if cache_file.exists():
            cache_file.unlink()

    def clear(self) -> None:
        """Vide tout le cache"""
        for cache_file in self.cache_dir.glob("*.json"):
            cache_file.unlink()