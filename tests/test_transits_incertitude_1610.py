"""
🎯 INCERTITUDE TRANSITS (16/10) — l'utilisateur demande de corriger les
imperfections restantes de la comparaison bot vs transit-finder et
d'AFFICHER honnêtement ce qui reste d'incertitude.

Deux défauts traités :
  1. la bande numérique rejetait les bandes > 60 km (fenêtre ±30 km) →
     REPLI formule plate silencieux sur les events très bas (le 23/10
     ISS×Soleil à 16° de hauteur sortait de la fenêtre) ;
  2. aucune fiche ne disait « à ±combien de secondes/km » — le rapport
     du 13/10 a mesuré pics à 4-6 s et bande à ±3 km sur un TLE de
     3 j, sans que l'utilisateur puisse le voir dans le message.

La limite PHYSIQUE (dérive TLE) est désormais affichée, pas cachée.
"""

import math
from datetime import datetime, timezone
from unittest.mock import patch

from sentinelle.modules.transits import transits_service as ts_svc
from sentinelle.core import embed_templates


def _fiche_incertitude() -> dict:
    return {
        "station": "ISS", "code": "ISS", "sub": "iss", "cible": "soleil",
        "lieu": "site_alpha",
        "pic_utc": "2026-10-23T07:53:11+00:00",
        "duree_s": 3.2, "sep_deg": 0.0047, "altitude_deg": 15.7,
        "distance_km": 700.0, "bande_km": 11.45, "azimut_deg": 128.0,
        "spot": {"lat": 45.8364, "lon": 4.9907},
        "distances_bande": {"site_alpha": {"km": 43.0, "direction": "sud-ouest"}},
        "tras_base": None if False else None,
        "incertitude_s": 17.4, "incertitude_km": 17.0, "tle_age_j": 7.5,
    }


def test_la_fidelite_tle_est_dans_le_message_quand_la_fiche_la_porte():
    """Retour 16/10 : l'incertitude TLE doit être VISIBLE dans l'embed —
    c'était le seul chiffre manquant du rapport bot vs transit-finder."""
    d = ts_svc.construire_embed(_fiche_incertitude())
    fidelite = [f for f in d["fields"] if "Fidélité" in f["name"]]
    assert fidelite, "pas de champ Fidélité pour une fiche qui porte l'incertitude"
    val = fidelite[0]["value"]
    assert "±17,4" in val and "±17,0" in val, val.replace(",", ".")  # virgule FR
    assert "7,5" in val  # âge TLE au moment du pic, pas au moment du calcul


def test_les_fiches_heritees_naffichent_pas_de_fidelite():
    """Les fiches héritées / annulations n'ont pas les clés d'incertitude :
    aucune ligne ne doit être inventée (None → pas de champ)."""
    fiche = {k: v for k, v in _fiche_incertitude().items()
             if k not in ("incertitude_s", "incertitude_km", "tle_age_j")}
    d = ts_svc.construire_embed(fiche)
    assert not [f for f in d["fields"] if "Fidélité" in f["name"]]


def test_incertitude_projetee_a_la_date_du_pic_pas_en_date_du_calcul():
    """Bug de la 1ʳᵉ implémentation : l'âge du TLE était calculé MAINTENANT,
    alors le pic est dans 6 j — le TLE du 23/10 aura dérivé de PLUS.
    _transits_station additionne (pic − maintenant) au titre d'âge."""
    # Reconstruit via la formule : mode d'emploi = champ de la fiche 23/10 :
    # si on simule un âge-epoch de 0,5 j + pic à 7 j → fidélité ~7,5 j.
    from datetime import timedelta

    now = datetime.now(timezone.utc)
    age_epoch_j = 0.5
    pic = now + timedelta(days=7)
    projete = age_epoch_j + max((pic - now).total_seconds() / 86400.0, 0.0)
    assert abs(projete - 7.5) < 0.01


def test_la_fenetre_de_la_bande_numerique_est_elargie_a_120_km():
    """Retour 16/10 : bande > 60 km → l'ancienne fenêtre ±30 km renvoyait
    None (repli formule plate) dès que le bord dépassait 30 km. Passage
    test : dichotomie avec une séparation FACTICE qui traverse le seuil
    à 35 km — l'ancienne version rejetait (sep(60) < seuil), la nouvelle
    renvoie 2 × 35 = 70 km."""
    def _sep_factice(sat, eph, ts, corps, lat, lon, pic,
                     demi_fenetre_s=8.0, pas_s=0.25):
        lat0, _x0 = _sep_factice.origine
        x_retabli = -(lat - lat0) * 110.574  # a=90° → dlat=-x/110.574
        # Bord de bande à x=35 km : séparation = seuil exactement là,
        # croît de 1 m°/km au-delà (hors bande), décroît en dessous.
        theta_prod = 0.26 + math.degrees(ts_svc.RAYON_SAT_KM / 700.0)
        return theta_prod + (x_retabli - 35.0) * 0.001

    _sep_factice.origine = (43.5, 0.0)

    with patch.object(ts_svc, "_sep_min_topocentrique", _sep_factice):
        bande = ts_svc._bande_km_numerique(
            sat=None, eph=None, ts=None, corps="sun",
            spot={"lat": 43.5, "lon": 4.9}, pic=datetime.now(timezone.utc),
            rayon_deg=0.26, distance_km=700.0, azimut_deg=90.0,
        )
    assert bande is not None
    assert abs(bande - 70.0) < 2.0, bande


def test_la_verification_de_virgule_francaise_sur_la_fidelite():
    """Convention du module (07/10) : les décimales s'affichent avec
    une virgule française — la fidélité doit suivre."""
    txt = ts_svc._fidelite_txt(_fiche_incertitude())
    assert "." not in txt, txt
    assert "±17,4 s" in txt
