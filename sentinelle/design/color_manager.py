# sentinelle/design/color_manager.py
"""
Sentinelle Spatiale — Gestionnaire de couleurs
Charge les couleurs depuis config.yaml (format 0xRRGGBB)
"""

import yaml
from pathlib import Path
from typing import Optional


class ColorManager:
    """Gère la palette de couleurs pour chaque catégorie/sous-catégorie"""

    def __init__(self, config_path: str = "config.yaml"):
        """Charge les couleurs depuis la config"""
        base_dir = Path(__file__).resolve().parent.parent.parent
        config_file = base_dir / config_path

        with open(config_file, 'r', encoding='utf-8') as f:
            config = yaml.safe_load(f)

        self.categories = config.get("categories", {})

    def get_color(self, category: str, subcategory: str = "default") -> int:
        """
        Récupère la couleur d'une catégorie/sous-catégorie

        Args:
            category: "lancements", "missions", etc.
            subcategory: "spacex", "nasa", etc. (default = couleur de la catégorie)

        Returns:
            int: couleur en format Discord (0xRRGGBB)

        Exemple:
            >>> cm = ColorManager()
            >>> cm.get_color("lancements", "spacex")
            16739125  # 0xFF6B35
            >>> cm.get_color("lancements")  # fallback à la catégorie
            16739125
        """
        # Chercher dans la catégorie
        if category not in self.categories:
            return 0x808080  # Gris par défaut

        cat_data = self.categories[category]

        # Si une sous-catégorie est demandée
        if subcategory != "default":
            sub_categories = cat_data.get("sub_categories", {})
            if subcategory in sub_categories:
                return sub_categories[subcategory].get("color", cat_data.get("color", 0x808080))

        # Fallback : couleur de la catégorie
        return cat_data.get("color", 0x808080)

    def list_colors(self) -> dict:
        """Retourne toutes les couleurs organisées par catégorie"""
        result = {}

        for category, cat_data in self.categories.items():
            result[category] = {}

            # Ajouter la couleur de la catégorie
            result[category]["_main"] = f"0x{cat_data.get('color', 0x808080):06X}"

            # Ajouter les sous-catégories
            for subcat, subcat_data in cat_data.get("sub_categories", {}).items():
                color = subcat_data.get("color", cat_data.get("color", 0x808080))
                result[category][subcat] = f"0x{color:06X}"

        return result