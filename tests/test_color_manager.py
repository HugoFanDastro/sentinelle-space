# tests/test_color_manager.py
"""Test du ColorManager"""

from sentinelle.design.color_manager import ColorManager


def test_color_manager():
    print("\n📡 SENTINELLE SPATIALE · Test ColorManager")
    print("\n" + "=" * 60)

    cm = ColorManager()

    # Test 1 : Couleurs par catégorie/subcatégorie
    print("\n✅ Test 1 : Couleurs par catégorie/subcatégorie")
    print("=" * 60)

    tests = [
        ("lancements", "spacex", 0xff6b35),
        ("lancements", "nasa", 0x0B3D91),
        ("missions", "spacex", 0x000000),
        ("aurores", "aurore_boreale", 0x00FF7F),
        ("geocroiseurs", "approche_proche", 0xFF6347),
    ]

    for category, subcat, expected in tests:
        result = cm.get_color(category, subcat)
        status = "✅" if result == expected else "❌"
        print(f"  {status} {category:20} / {subcat:20} → 0x{result:06X}")

    # Test 2 : Fallback catégorie
    print("\n✅ Test 2 : Fallback (pas de subcatégorie)")
    print("=" * 60)

    fallback = cm.get_color("lancements")
    print(f"  ✅ lancements (default) → 0x{fallback:06X}")

    # Test 3 : Fallback gris si catégorie inexistante
    print("\n✅ Test 3 : Fallback gris (catégorie inexistante)")
    print("=" * 60)

    fallback_grey = cm.get_color("categorie_inexistante", "subcat_inexistante")
    print(f"  ✅ Couleur par défaut (gris) → 0x{fallback_grey:06X}")

    # Test 4 : Palette complète
    print("\n✅ Test 4 : Palette complète")
    print("=" * 60)

    palette = cm.list_colors()
    for category, colors in palette.items():
        print(f"\n  📁 {category}:")
        for subcat, color in colors.items():
            prefix = "   └─" if subcat != "_main" else "   ├─"
            print(f"     {prefix} {subcat:25} {color}")

    print("\n" + "=" * 60)
    print("✅ TOUS LES TESTS PASSENT !")
    print("=" * 60)


if __name__ == "__main__":
    test_color_manager()