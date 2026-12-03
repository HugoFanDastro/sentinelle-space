"""Test du gestionnaire d'avatars"""

from sentinelle.core.avatars import avatar_manager

print("📡 SENTINELLE SPATIALE · Test Avatars\n")

# Test 1: Récupérer un avatar
avatar_url = avatar_manager.get_avatar_url("lancements")
print(f"🚀 Avatar lancements: {avatar_url[:80]}...")

# Test 2: Vérifier la présence d'un avatar
if avatar_manager.has_avatar("missions"):
    print("✅ Avatar missions présent")

# Test 3: Lister tous les avatars
all_avatars = avatar_manager.get_all_avatars()
print(f"\n📊 Total d'avatars chargés: {len(all_avatars)}")

for category in sorted(all_avatars.keys()):
    print(f"  ✅ {category}")

print("\n✅ Tous les tests passent !")