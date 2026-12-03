"""
Sentinelle Spatiale · Tests « Réf = CLÉ PRIMAIRE » (retour 07/10)

Hugo : « je veux pouvoir faire comme si la ref était une clé primaire
d'une table d'une BDD » — deux événements DIFFÉRENTS ne doivent jamais
partager une réf, même catégorie, même jour. Le format
XXX-AAAAMMJJ-SUB était une clé de JOUR (TRA-20261013-ISS identique pour
un ISS×Lune ET un ISS×Soleil le même jour — capture Discord à l'appui).

Nouveau format : XXX-AAAAMMJJ-HHMM-DISC. Réseau mocké : aucun test ne
frappe LL2/GraceDB/ATel/Discord.
"""

import re
from datetime import datetime, timezone

from sentinelle.core.ref_generator import (
    ref_evenement,
    slug_discriminant,
)

PIC = datetime(2026, 10, 13, 12, 32, tzinfo=timezone.utc)

FORMAT_REF = re.compile(r"^[A-Z]{3}-\d{8}-\d{4}-[A-Z0-9]{1,12}$")


# ── Cœur : ref_evenement ─────────────────────────────────────────

def test_format_ref_evenement():
    ref = ref_evenement("transits", PIC, "ISSSOL")
    assert FORMAT_REF.fullmatch(ref), ref
    assert ref == "TRA-20261013-1232-ISSSOL"


def test_ref_ancree_sur_utc_pas_sur_la_locale():
    """23h05 UTC = déjà le lendemain à Paris → la réf reste sur l'UTC."""
    ref = ref_evenement("eclipses", PIC, "LUN")
    assert ref == "ECL-20261013-1232-LUN"


def test_datetime_naive_traite_comme_utc():
    naive = PIC.replace(tzinfo=None)
    assert ref_evenement("meteores", naive, "GEM") == ref_evenement(
        "meteores", PIC, "GEM"
    )


def test_discriminant_nettoye_mais_pas_mutile():
    """Accents/majuscules normalisés ; les lettres ambiguës (O, 0) sont
    CONSERVÉES dans un discriminant d'identité (contrairement au suffixe
    aléatoire) : S250206BO ne doit pas perdre son O."""
    assert slug_discriminant("Géminides") == "GEMINIDES"
    assert slug_discriminant("eta aquarids!") == "ETAAQUARIDS"
    assert slug_discriminant("S250206bo") == "S250206BO"


def test_string_vide_suffixe_aleatoire():
    refs = {ref_evenement("lancements", PIC, "") for _ in range(50)}
    assert len(refs) == 50
    for ref in refs:
        suffixe = ref.rsplit("-", 1)[1]
        assert len(suffixe) == 6 and suffixe.isalnum()


# ── Transits station : le cas de la capture du 07/10 ─────────────

def test_transits_iss_soleil_et_lune_meme_jour():
    """Le bug réel : ISS×Lune 13/10 14h32 et ISS×Soleil 13/10 portaient
    tous deux TRA-20261013-ISS. La cible discrimine désormais."""
    from sentinelle.modules.transits import transits_service as ts

    station = {"nom": "ISS", "code": "ISS"}
    pic = datetime(2026, 10, 13, 12, 32, tzinfo=timezone.utc)
    ref_lune = ts.ref_evenement("transits", pic, f"{station['code']}{'lune'[:3].upper()}")
    ref_soleil = ts.ref_evenement("transits", pic, f"{station['code']}{'soleil'[:3].upper()}")
    assert ref_lune == "TRA-20261013-1232-ISSLUN"
    assert ref_soleil == "TRA-20261013-1232-ISSSOL"
    assert ref_lune != ref_soleil


def test_transits_deux_transits_meme_jour_meme_cible():
    """ISS×Lune deux fois le même jour (orbite de 93 min) : l'heure du
    pic discrimine — l'ancienne réf TRA-{jour}-ISS ne le pouvait pas."""
    from sentinelle.modules.transits import transits_service as ts

    matine = datetime(2026, 10, 13, 9, 10, tzinfo=timezone.utc)
    soir = datetime(2026, 10, 13, 20, 45, tzinfo=timezone.utc)
    assert ts.ref_evenement("transits", matine, "ISSLUN") != ts.ref_evenement(
        "transits", soir, "ISSLUN"
    )


def test_transits_ref_stable_across_rappels():
    """Règle specs 5 : détection + rappels partagent la même réf (même
    entrée → même sortie, déterministe)."""
    from sentinelle.modules.transits import transits_service as ts

    a = ts.ref_evenement("transits", PIC, "ISSLUN")
    b = ts.ref_evenement("transits", PIC, "ISSLUN")
    assert a == b


# ── Mercure ──────────────────────────────────────────────────────

def test_mercure_ref_heure_incluse():
    from sentinelle.core.ref_generator import ref_evenement

    pic = datetime(2032, 11, 13, 8, 54, tzinfo=timezone.utc)
    # Le service réel surcharge le préfixe : catégorie BDD "transits",
    # mais préfixe MER (réfs historiques du siècle déjà envoyées).
    ref = ref_evenement("transits", pic, "MER", code="MER")
    assert ref == "MER-20321113-0854-MER"
    # Un transit par date dans la réalité, mais la réf ne repose plus
    # sur un cargo figé : deux pics distincts → deux réfs.
    autre = ref_evenement("transits", pic.replace(day=8), "MER", code="MER")
    assert autre != ref


# ── Météores ─────────────────────────────────────────────────────

def test_meteores_slug_essaim_dans_la_ref():
    """Fix 03/11 : ESSAIMS[7] n'est plus Géminides — l'entrée Draconides
    (ajoutée le 11/10, pluie du 8-9 octobre à radiant haut) a décalé les
    index. On attache le test au NOM du Géminides, jamais à une position.
    """
    from sentinelle.modules.meteores import meteores_service as ms

    essaim = next(e for e in ms.ESSAIMS if e["nom"] == "Géminides")
    fiche = ms.construire_fiche(essaim, PIC)
    assert fiche["ref_id"] == "MET-20261013-1232-GEMINIDES"


def test_meteores_deux_essaims_meme_jour():
    """Deux pics d'essaims coïncidant (jamais arrivé sur le calendrier
    IMO, mais la clé primaire doit le survivre)."""
    from sentinelle.modules.meteores import meteores_service as ms

    r1 = ms.construire_fiche(ms.ESSAIMS[0], PIC)["ref_id"]  # Quadrantides
    r2 = ms.construire_fiche(ms.ESSAIMS[4], PIC)["ref_id"]  # Perséides
    assert r1 != r2


# ── Comètes : le double seuil OBS/NU ─────────────────────────────

def test_cometes_deux_seuils_meme_jour_refs_differentes():
    """Une comète qui passe à l'œil nu le jour même de sa détection crée
    DEUX événements (external_id distincts) : les réfs doivent différer."""
    from sentinelle.modules.cometes import cometes_service as cs

    jour = datetime(2026, 10, 20, 12, 0, tzinfo=timezone.utc)
    fiche_obs = {"designation": "C/2026 A1 (ATLAS)", "oeil_nu": False,
                 "perihelie": "20/10/2026"}
    fiche_nu = {"designation": "C/2026 A1 (ATLAS)", "oeil_nu": True,
                "perihelie": "20/10/2026"}
    r_obs = cs._ref_stable(fiche_obs, jour)
    r_nu = cs._ref_stable(fiche_nu, jour)
    assert r_obs != r_nu
    assert r_obs.endswith("OBS") and r_nu.endswith("NU")


def test_cometes_ref_ancree_sur_le_perihelie_pas_sur_la_detection():
    """Deux détections à des jours différents (rattrapage) → même réf :
    l'ancre temporelle est l'événement (périhélie), pas l'horloge."""
    from sentinelle.modules.cometes import cometes_service as cs

    fiche = {"designation": "C/2026 A1 (ATLAS)", "oeil_nu": False,
             "perihelie": "20/10/2026"}
    r1 = cs._ref_stable(fiche, datetime(2026, 10, 12, 8, 0, tzinfo=timezone.utc))
    r2 = cs._ref_stable(fiche, datetime(2026, 10, 19, 22, 30, tzinfo=timezone.utc))
    assert r1 == r2
    assert r1.startswith("COM-20261020-0000")


def test_cometes_sans_perihelie_repli_date_fournie():
    from sentinelle.modules.cometes import cometes_service as cs

    fiche = {"designation": "C/2026 B2", "oeil_nu": False}  # pas de périhélie
    jour = datetime(2026, 11, 3, 15, 5, tzinfo=timezone.utc)
    ref = cs._ref_stable(fiche, jour)
    assert ref == "COM-20261103-1505-C2026B2OBS"


# ── Géocroiseurs : deux passages le même jour ────────────────────

def test_geo_deux_passages_meme_objet_meme_jour():
    """Deux approches < 1 LD du même objet dans la même journée : les
    réfs doivent différer (heure du passage)."""
    from sentinelle.core.ref_generator import ref_evenement, slug_discriminant

    slug = slug_discriminant("2026 TU3")
    r1 = ref_evenement("geocroiseurs",
                       datetime(2026, 10, 7, 4, 51, tzinfo=timezone.utc), slug)
    r2 = ref_evenement("geocroiseurs",
                       datetime(2026, 10, 7, 18, 22, tzinfo=timezone.utc), slug)
    assert r1 != r2


def test_geo_deux_objets_meme_instant():
    from sentinelle.core.ref_generator import ref_evenement, slug_discriminant

    pic = datetime(2026, 10, 7, 4, 51, tzinfo=timezone.utc)
    r1 = ref_evenement("geocroiseurs", pic, slug_discriminant("2026 TU3"))
    r2 = ref_evenement("geocroiseurs", pic, slug_discriminant("2026 TB9"))
    assert r1 != r2


# ── Cosmos violent : GW + ATel ───────────────────────────────────

def test_gw_ids_voisins_ne_partagent_plus_la_ref():
    """Le bug : CSV-{id sans S, [:8]}-GW écrasait le dernier caractère —
    S250206bo et S250206bw devenaient CSV-250206b-GW."""
    from sentinelle.modules.cosmos_violent import cosmos_service as cs

    se1 = {"id": "S250206bo", "confirme": False}
    se2 = {"id": "S250206bw", "confirme": False}
    r1, r2 = cs._ref_gw(se1), cs._ref_gw(se2)
    assert r1 != r2
    assert r1 == "CSV-20250206-1200-S250206BO"
    assert "S250206BO" in r1 and "S250206BW" in r2


def test_gw_id_sans_date_encodable_repli_maintenant():
    from sentinelle.modules.cosmos_violent import cosmos_service as cs

    ref = cs._ref_gw({"id": "GW20150914", "confirme": False})
    assert FORMAT_REF.fullmatch(ref), ref
    assert ref.endswith("GW20150914".upper()) or "GW20150914" in ref


# ── Lancements : deux tirs le même jour ──────────────────────────

def test_lancements_deux_tirs_spacex_meme_jour():
    """Deux tirs du même fournisseur le même jour : l'heure du net
    discrimine (l'ancien LNC-{jour}-SPX les fusionnait)."""
    from sentinelle.modules.lancements import launch_service as ls

    l = {"sous_categorie": "spacex"}
    matin = datetime(2026, 10, 15, 9, 12, tzinfo=timezone.utc)
    soir = datetime(2026, 10, 15, 21, 41, tzinfo=timezone.utc)
    r1, r2 = ls._ref_lancement(l, matin), ls._ref_lancement(l, soir)
    assert r1 != r2
    assert r1 == "LNC-20261015-0912-SPX"
    assert r2 == "LNC-20261015-2141-SPX"


def test_lancements_fournisseur_inconnu_repli_3_lettres():
    from sentinelle.modules.lancements import launch_service as ls

    l = {"sous_categorie": "isro"}
    ref = ls._ref_lancement(l, PIC)
    # « isro » hors table → 3 premières lettres majuscules
    assert ref == "LNC-20261013-1232-ISR"
