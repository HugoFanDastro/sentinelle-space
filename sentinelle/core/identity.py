"""
Identity Manager - Sentinelle Spatiale
Gère les identités visuelles (nom, couleur, avatar, emoji) pour chaque
catégorie et sous-catégorie d'alerte.
"""

from dataclasses import dataclass
from typing import Optional
import yaml
import os
import logging

from sentinelle.design.color_manager import ColorManager

logger = logging.getLogger(__name__)

# Libellés français des sous-identités (en-tête des maquettes, section 5 :
# ex "🚀 SpaceX", "🌑 Éclipse solaire", "☄️ Vespera").
SUB_LABELS = {
    "spacex": "SpaceX",
    "nasa": "NASA",
    "esa": "ESA",
    "ariane": "Arianespace — Kourou",
    "autre": "Autre",
    "soleil": "Éclipse solaire",
    "lune": "Éclipse lunaire",
    "mercure": "Transit de Mercure",
    "venus": "Transit de Vénus",
    "iss": "Transit ISS",
    "tiangong": "Transit Tiangong",
    "aurore_boreale": "Aurore boréale",
    "aurore_australe": "Aurore australe",
    "pluie_principale": "Pluie majeure",
    "pluie_secondaire": "Pluie secondaire",
    "observable": "Vespera",
    "oeil_nu": "Œil nu",
    "approche_proche": "Approche rapprochée",
    "rentree_atmospherique": "Rentrée atmosphérique",
    "observation_facile": "Observation facile",
    "observation_difficile": "Observation difficile",
    "decouverte": "Nouvelle découverte",
    "ondes_gravitationnelles": "Ondes gravitationnelles",
    "supernovae": "Supernova",
    "novae": "Nova",
    "sursauts_gamma": "Sursaut gamma",
    "image": "Image du jour",
    "video": "Vidéo du jour",
    "erreurs": "Erreurs système",
    "resume": "Résumé",
}


def _nom_sous_identite(sub_key: str, sub_values: dict) -> str:
    """Construit le nom d'affichage d'une sous-identité : emoji + libellé."""
    emoji = sub_values.get("emoji") or ""
    label = SUB_LABELS.get(sub_key.lower(), sub_key.replace("_", " ").capitalize())
    return f"{emoji} {label}".strip()


@dataclass
class Identity:
    name: str
    color: int
    avatar_url: Optional[str] = None
    emoji: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "color": self.color,
            "avatar_url": self.avatar_url,
            "emoji": self.emoji,
        }


class IdentityManager:
    """
    Gère les identités (catégories + sous-catégories) chargées
    depuis config.yaml, avec un fallback sur des valeurs par défaut.
    """

    DEFAULT_CATEGORIES = {
        "LANCEMENTS": {"name": "🚀 LANCEMENTS", "emoji": "🚀", "avatar_url": None},
        "MISSIONS": {"name": "🛰️ MISSIONS", "emoji": "🛰️", "avatar_url": None},
        "EXOPLANETES": {"name": "🌍 EXOPLANÈTES", "emoji": "🌍", "avatar_url": None},
        "COSMOS_VIOLENT": {"name": "💥 COSMOS VIOLENT", "emoji": "💥", "avatar_url": None},
        "COMETES": {"name": "☄️ COMÈTES", "emoji": "☄️", "avatar_url": None},
        "METEORES": {"name": "🌠 MÉTÉORES", "emoji": "🌠", "avatar_url": None},
        "ECLIPSES": {"name": "🌑 ÉCLIPSES", "emoji": "🌑", "avatar_url": None},
        "TRANSITS": {"name": "🔭 TRANSITS", "emoji": "🔭", "avatar_url": None},
        "AURORES": {"name": "🌌 AURORES", "emoji": "🌌", "avatar_url": None},
        "GEOCROISEURS": {"name": "🪨 GÉOCROISEURS", "emoji": "🪨", "avatar_url": None},
        "APOD": {"name": "🖼️ APOD", "emoji": "🖼️", "avatar_url": None},
        "CIEL_DU_JOUR": {"name": "🔭 CIEL DU JOUR", "emoji": "🔭", "avatar_url": None},
        # 09/10 : les TRANSMISSIONS COSMIQUES anecdotes deviennent une
        # catégorie de première classe — leur salon dédié a maintenant
        # SA PROPRE identité (author, couleur, réf ANE-…), au lieu
        # d'emprunter celle de CIEL_DU_JOUR.
        "ANECDOTES": {"name": "🌌 TRANSMISSION COSMIQUE", "emoji": "🌌", "avatar_url": None},
        "LOGS": {"name": "⚙️ LOGS", "emoji": "⚙️", "avatar_url": None},
    }

    def __init__(self, config_path: str = "config.yaml"):
        self.config_path = config_path
        self.color_manager = ColorManager(config_path)
        self.categories: dict = {}
        self.sub_categories: dict = {}
        self._load_config()

    def _load_config(self):
        config = {}
        if os.path.exists(self.config_path):
            with open(self.config_path, "r", encoding="utf-8") as f:
                config = yaml.safe_load(f) or {}

        identities_config = config.get("identities", {})
        categories_config = identities_config.get("categories", {})
        avatars_config = config.get("avatars", {})

        # Charger les catégories (défaut + override config si présent)
        categories_yaml = config.get("categories", {})
        for key, default_values in self.DEFAULT_CATEGORIES.items():
            custom_values = categories_config.get(key, {})
            merged = {**default_values, **custom_values}

            color = self.color_manager.get_color(key.lower())

            # Avatar : priorité à identities > section avatars: > None
            avatar_url = merged.get("avatar_url") or avatars_config.get(key.lower())

            # 02/10 : l'emoji d'une catégorie est défini dans
            # `categories.<clé>.emoji` (config.yaml) — c'est LA source de
            # vérité, celle qui alimente déjà les couleurs et le journal
            # #logs. Les valeurs par défaut ci-dessus avaient divergé :
            # ☄️ sur les GÉOCROISEURS (c'est celui des comètes), 🛰️ sur les
            # TRANSITS (celui des missions), comètes/météores échangées…
            # Le nom affiché — l'AUTHOR de chaque embed et le username du
            # webhook — suivait alors le mauvais emoji.
            emoji_cat = (categories_yaml.get(key.lower()) or {}).get("emoji")
            nom_affiche = merged["name"]
            if emoji_cat:
                libelle = nom_affiche.split(" ", 1)[1] if " " in nom_affiche else nom_affiche
                nom_affiche = f"{emoji_cat} {libelle}".strip()

            self.categories[key] = Identity(
                name=nom_affiche,
                color=color,
                avatar_url=avatar_url,
                emoji=emoji_cat or merged.get("emoji"),
            )

        # Charger les sous-catégories
        sub_categories_config = identities_config.get("sub_categories", {})
        if not sub_categories_config:
            # Pas de section identities.sub_categories dans config.yaml : on
            # DÉRIVE les sous-identités de la section categories.sub_categories
            # (couleurs et emojis déjà définies là-bas).
            categories_yaml = config.get("categories", {})
            for parent_key, cat_data in categories_yaml.items():
                subs_yaml = (cat_data or {}).get("sub_categories", {})
                if not subs_yaml:
                    continue
                self.sub_categories[parent_key] = {}
                for sub_key, sub_values in subs_yaml.items():
                    self.sub_categories[parent_key][sub_key] = Identity(
                        name=_nom_sous_identite(sub_key, sub_values),
                        color=self.color_manager.get_color(
                            parent_key.lower(), sub_key.lower()
                        ),
                        avatar_url=avatars_config.get(parent_key.lower()),
                        emoji=(sub_values or {}).get("emoji"),
                    )
            if not self.sub_categories:
                logger.warning("Aucune sous-catégorie dérivée de config.yaml")
        else:
            for parent_key, subs in sub_categories_config.items():
                self.sub_categories[parent_key] = {}
                for sub_key, sub_values in subs.items():
                    # ColorManager.get_color attend (category, subcategory)
                    # séparés, pas une clé composée "parent.sous".
                    color = self.color_manager.get_color(
                        parent_key.lower(), sub_key.lower()
                    )
                    avatar_url = sub_values.get("avatar_url") or avatars_config.get(
                        parent_key.lower()
                    )

                    self.sub_categories[parent_key][sub_key] = Identity(
                        name=sub_values["name"],
                        color=color,
                        avatar_url=avatar_url,
                        emoji=sub_values.get("emoji"),
                    )

        # Log de chargement (robuste aux consoles Windows en cp1252)
        message = f"{len(self.categories)} catégories chargées par défaut"
        try:
            print(f"✅ {message}")
        except UnicodeEncodeError:
            print(message)

    def get_category(self, category_key: str) -> Identity:
        """Récupère l'identité d'une catégorie. Fallback sur LOGS si introuvable."""
        return self.categories.get(category_key.upper(), self.categories["LOGS"])

    def get_sub_category(self, category_key: str, sub_key: str) -> Identity:
        """
        Récupère l'identité d'une sous-catégorie (ex: SpaceX dans LANCEMENTS).
        Fallback automatique sur la catégorie parente si la sous-catégorie
        n'existe pas.
        """
        category_key = category_key.upper()
        # Les clés stockées suivent la casse du config.yaml (minuscules)
        subs = self.sub_categories.get(category_key) or self.sub_categories.get(
            category_key.lower(), {}
        )
        if sub_key in subs:
            return subs[sub_key]
        return self.get_category(category_key)

    def list_categories(self) -> list:
        return list(self.categories.keys())

    def list_sub_categories(self, category_key: str) -> list:
        subs = self.sub_categories.get(category_key.upper()) or self.sub_categories.get(
            category_key.lower(), {}
        )
        return list(subs.keys())
