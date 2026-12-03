"""
tests/test_identity.py
Vérification du IdentityManager
"""

import sys
import os

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from sentinelle.core.identity import Identity, IdentityManager


def test_identity():
    print("📡 SENTINELLE SPATIALE · Test Identity Manager\n")

    # Test 1: Création d'une Identity
    print("=" * 50)
    print("🧪 Test 1: Création d'une Identity")
    identity = Identity(
        name="🚀 SPACEX",
        color=0xFF6B35,
        avatar_url="https://example.com/spacex.png",
        emoji="🚀",
    )
    assert identity.name == "🚀 SPACEX"
    assert identity.color == 0xFF6B35
    print(f"✅ Identity créée: {identity.name}\n")

    # Test 2: Conversion Identity → dict
    print("=" * 50)
    print("🧪 Test 2: Conversion Identity → dict")
    identity_dict = identity.to_dict()
    assert identity_dict["name"] == "🚀 SPACEX"
    assert identity_dict["color"] == 0xFF6B35
    print(f"✅ Dict généré: {identity_dict}\n")

    # Test 3: IdentityManager avec defaults (config vide)
    print("=" * 50)
    print("🧪 Test 3: IdentityManager avec defaults (config vide)")
    manager = IdentityManager(config_path="config.yaml")
    # 09/10 : + ANECDOTES (transmissions cosmiques, première classe)
    assert len(manager.categories) == 14
    print(f"✅ 14 catégories chargées par défaut")
    anecdotes = manager.get_category("anecdotes")
    assert anecdotes.name == "🌌 TRANSMISSION COSMIQUE"
    print(f"✅ Catégorie ANECDOTES: {anecdotes.name}")

    lancements = manager.get_category("lancements")
    assert lancements.name == "🚀 LANCEMENTS"
    assert lancements.emoji == "🚀"
    print(f"✅ Catégorie LANCEMENTS: {lancements.name} (couleur: #{lancements.color:06X})\n")

    # Test 4: IdentityManager avec config custom
    print("=" * 50)
    print("🧪 Test 4: IdentityManager avec config custom")
    manager_custom = IdentityManager(config_path="config.yaml")

    # Vérifier qu'on peut récupérer une sous-catégorie
    spacex = manager_custom.get_sub_category("LANCEMENTS", "spacex")
    print(f"✅ Sous-catégorie trouvée: {spacex.name}")

    # Vérifier que la liste des sub-catégories fonctionne
    sub_list = manager_custom.list_sub_categories("LANCEMENTS")
    print(f"✅ {len(sub_list)} sous-catégories listées: {sub_list}\n")

    # Test 5: Fallback catégorie si sous-catégorie introuvable
    print("=" * 50)
    print("🧪 Test 5: Fallback catégorie si sous-catégorie introuvable")
    unknown_sub = manager.get_sub_category("LANCEMENTS", "unknown_agency")
    assert unknown_sub.name == "🚀 LANCEMENTS"
    print(f"✅ Fallback sur catégorie: {unknown_sub.name}\n")

    # Test 6: Lister toutes les catégories/sous-catégories
    print("=" * 50)
    print("🧪 Test 6: Lister toutes les catégories/sous-catégories")
    all_cats = manager.list_categories()
    assert len(all_cats) == 14
    assert "ANECDOTES" in all_cats
    print(f"✅ {len(all_cats)} catégories listées")

    all_subs = manager.list_sub_categories("LANCEMENTS")
    print(f"✅ {len(all_subs)} sous-catégories listées: {all_subs}\n")

    print("=" * 50)
    print("✅ Tous les tests passent !")
    print("=" * 50)


if __name__ == "__main__":
    test_identity()

# ════════════════════════════════════════════════════════════════
# 02/10/2026 — l'emoji d'identité doit venir de config.yaml
# ════════════════════════════════════════════════════════════════

def test_emoji_identite_vient_du_config_yaml():
    """L'emoji d'une catégorie est déclaré UNE fois dans
    `categories.<clé>.emoji` (config.yaml). Les valeurs par défaut
    d'identity.py avaient divergé : ☄️ (celui des comètes) sur les
    GÉOCROISEURS, 🛰️ (celui des missions) sur les TRANSITS, comètes et
    météores échangées. Or ce nom est l'AUTHOR de chaque embed et le
    username du webhook — l'erreur était visible dans tous les salons.
    """
    import yaml
    from pathlib import Path

    from sentinelle.core.identity import IdentityManager

    racine = Path(__file__).resolve().parents[1]
    with open(racine / "config.yaml", encoding="utf-8") as f:
        categories = (yaml.safe_load(f) or {}).get("categories", {})

    manager = IdentityManager(str(racine / "config.yaml"))
    for key in manager.list_categories():
        emoji = (categories.get(key.lower()) or {}).get("emoji")
        if not emoji:
            continue
        nom = manager.get_category(key).name
        assert nom.startswith(f"{emoji} "), (
            f"{key} : le nom affiché '{nom}' ne commence pas par l'emoji "
            f"'{emoji}' du config.yaml"
        )
        assert manager.get_category(key).emoji == emoji


def test_chaque_categorie_a_son_propre_emoji():
    """Deux catégories ne peuvent pas partager le même emoji : c'est
    exactement le symptôme du mélange comètes/météores."""
    from sentinelle.core.identity import IdentityManager

    manager = IdentityManager("config.yaml")
    vus: dict = {}
    for key in manager.list_categories():
        emoji = manager.get_category(key).emoji
        if emoji is None:
            continue
        assert emoji not in vus, f"emoji {emoji} partagé avec {vus[emoji]} ({key})"
        vus[emoji] = key
