"""
Sentinelle Spatiale — Gestion des avatars Discord
Charge les URLs des avatars depuis config.yaml ou fichiers locaux
"""

from pathlib import Path
from sentinelle.core.config import config

class AvatarManager:
    """Gestionnaire centralisé des avatars"""

    def __init__(self):
        # Essaie d'abord config.yaml, sinon fichiers locaux
        self._avatars = config._yaml_data.get("avatars", {})
        # sentinelle/core/avatars.py → remonter de 3 niveaux jusqu'à la racine
        self._local_path = Path(__file__).resolve().parent.parent.parent / "assets" / "avatars"

    def get_avatar_url(self, category: str) -> str:
        """Récupère l'URL de l'avatar pour une catégorie"""
        # D'abord config.yaml
        if category in self._avatars:
            return self._avatars[category]

        # Sinon fichier local
        local_file = self._local_path / f"{category}.png"
        if local_file.exists():
            return str(local_file)

        return ""

    def get_all_avatars(self) -> dict:
        """Retourne tous les avatars"""
        return self._avatars.copy()

    def has_avatar(self, category: str) -> bool:
        """Vérifie si une catégorie a un avatar"""
        if category in self._avatars:
            return True
        local_file = self._local_path / f"{category}.png"
        return local_file.exists()

# Instance globale
avatar_manager = AvatarManager()