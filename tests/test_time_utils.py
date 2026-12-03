"""
📡 SENTINELLE SPATIALE · Test gestion du temps
"""

from datetime import datetime, timezone
from sentinelle.utils.time_utils import (
    maintenant_utc,
    vers_paris,
    formater_date_fr,
    calculer_delai,
    formater_delai
)

print("📡 SENTINELLE SPATIALE · Test gestion du temps\n")

# --- Test conversion UTC <-> Paris ---
print("--- Conversion UTC ↔ Paris ---")
now_utc = maintenant_utc()
now_paris = vers_paris(now_utc)
print(f"🕐 Maintenant UTC   : {now_utc}")
print(f"🕑 Maintenant Paris : {now_paris}")
print(f"   Décalage : {now_paris.strftime('%z')}\n")

# --- Test formatage français (cas été) ---
print("--- Formatage français (été) ---")
dt_ete = datetime(2026, 10, 3, 19, 14, 0, tzinfo=timezone.utc)  # UTC -> +2h en été
print(f"UTC: {dt_ete}")
print(f"Formaté : {formater_date_fr(dt_ete)}\n")

# --- Test formatage français (cas hiver) ---
print("--- Formatage français (hiver) ---")
dt_hiver = datetime(2026, 1, 15, 20, 14, 0, tzinfo=timezone.utc)  # UTC -> +1h en hiver
print(f"UTC: {dt_hiver}")
print(f"Formaté : {formater_date_fr(dt_hiver)}\n")

# --- Test calcul de délai (futur) ---
print("--- Calcul de délai (futur) ---")
dt_futur = datetime.now(timezone.utc)
from datetime import timedelta
dt_futur = dt_futur + timedelta(days=3, hours=11, minutes=44)
delai_futur = calculer_delai(dt_futur)
print(f"Délai brut : {delai_futur}")
print(f"Formaté : {formater_delai(delai_futur)}\n")

# --- Test calcul de délai (passé) ---
print("--- Calcul de délai (passé) ---")
dt_passe = datetime.now(timezone.utc) - timedelta(days=2, hours=3)
delai_passe = calculer_delai(dt_passe)
print(f"Délai brut : {delai_passe}")
print(f"Formaté : {formater_delai(delai_passe)}\n")

# --- Vérifications ---
assert now_paris.tzinfo is not None, "❌ Le datetime Paris doit être timezone-aware"
assert "octobre" in formater_date_fr(dt_ete), "❌ Le mois doit être en français"
assert "janvier" in formater_date_fr(dt_hiver), "❌ Le mois doit être en français"
assert delai_futur["est_passe"] is False, "❌ Une date future ne doit pas être 'passée'"
assert delai_passe["est_passe"] is True, "❌ Une date passée doit être marquée comme telle"

print("✅ Tous les tests passent !")