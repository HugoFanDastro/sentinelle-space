"""
Sentinelle Spatiale · Tests générateur de Réf. (XXX-AAAAMMJJ-CCC)
Retour 30/09 : deux récaps générés à la même seconde sur deux machines
de fuseaux différents portaient des dates différentes → la Réf. est
désormais ancrée sur l'UTC, jamais sur l'heure locale de la machine.
"""

import re
from datetime import datetime, timezone

from sentinelle.core.ref_generator import generate_ref, generer_reference_unique


def test_format_ref():
    ref = generate_ref("ciel_du_jour")
    assert re.fullmatch(r"CDJ-\d{8}-GEN", ref)


def test_codes_categorie_et_sous_categorie():
    assert generate_ref("lancements", "spacex").startswith("LNC-")
    assert generate_ref("lancements", "spacex").endswith("-SPX")
    # Sous-catégorie inconnue → 3 premières lettres upper
    assert generate_ref("cometes", "chevelure").endswith("-CHE")


def test_date_explicite_respectee():
    ref = generate_ref(
        "eclipses", "lune", datetime(2026, 2, 20, 23, 30, tzinfo=timezone.utc)
    )
    assert ref == "ECL-20260220-LUN"


def test_ref_ancree_sur_utc_pas_sur_la_locale():
    """22h05 UTC le 29/09 = déjà le 30/09 à Paris+2 → la Réf. doit rester
    sur la date UTC (même seconde, deux machines, même date)."""
    instant = datetime(2026, 9, 29, 22, 5, tzinfo=timezone.utc)
    ref = generate_ref("ciel_du_jour", date=instant)
    assert ref == "CDJ-20260929-GEN"


# ── Références UNIQUES (retour 30/09) ──────────────────────────

def test_reference_unique_format():
    ref = generer_reference_unique("missions")
    assert re.fullmatch(r"MIS-\d{8}-[A-HJ-NP-Z2-9]{6}", ref), ref


def test_deux_references_uniques_ne_se_cotoient_jamais():
    """Toutes les news d'un même salon, même jour : chaque message sa réf."""
    refs = {generer_reference_unique("missions") for _ in range(200)}
    assert len(refs) == 200


def test_builder_genere_une_ref_unique_par_embed():
    """Le défaut d'EmbedBuilder produit désormais une réf unique par message."""
    from sentinelle.core.embed_builder import EmbedBuilder

    b1 = EmbedBuilder(category="missions", subcategory="esa",
                      signal_label="MISSION", event_title="A",
                      narrative="x", fields=[]).build()
    b2 = EmbedBuilder(category="missions", subcategory="esa",
                      signal_label="MISSION", event_title="B",
                      narrative="x", fields=[]).build()
    r1 = b1.footer.text.split("Réf. ")[1]
    r2 = b2.footer.text.split("Réf. ")[1]
    assert r1 != r2
