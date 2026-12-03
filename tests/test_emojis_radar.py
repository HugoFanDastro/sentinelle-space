"""Garde-fous sur les émojis personnalisés `radar_*`.

Discord refuse un émoji de plus de 128×128 px ou 256 Ko. Ces assets sont
poussés manuellement sur le serveur public : sans ce test, une régénération
trop lourde ne casserait pas la CI mais ferait échouer l'upload en silence.
"""

from pathlib import Path

from PIL import Image

from sentinelle.core import public_style
from sentinelle.core.config import config

RACINE = Path(__file__).resolve().parent.parent
DOSSIER = RACINE / "assets" / "emojis"
NOMS = (
    "sentinelle",
    "lancements",
    "missions",
    "cometes",
    "meteores",
    "eclipses",
    "geocroiseurs",
    "exoplanetes",
    "aurores",
    "transits",
    "cosmos",
    "apod",
    "recap",
    "anecdotes",
)
CATEGORIES_PUBLIQUES = (
    "sentinelle",
    "lancements",
    "missions",
    "cometes",
    "meteores",
    "eclipses",
    "geocroiseurs",
    "exoplanetes",
    "aurores",
    "transits",
    "cosmos_violent",
    "apod",
    "recap",
    "anecdotes",
)


def test_les_quatorze_emojis_radar_respectent_les_limites_discord():
    for nom in NOMS:
        chemin = DOSSIER / f"radar_{nom}.png"
        assert chemin.exists(), f"asset manquant : {chemin}"

        with Image.open(chemin) as image:
            assert image.size == (128, 128), f"{nom} doit faire 128×128"
            assert image.mode == "RGBA", f"{nom} doit conserver la transparence"
            assert image.getpixel((0, 0))[3] == 0, f"{nom} doit avoir des coins transparents"

        assert chemin.stat().st_size < 256 * 1024, f"{nom} dépasse la limite Discord"


def test_la_planche_d_apercu_existe():
    """La planche sert de revue visuelle avant l'upload sur Discord."""
    assert (DOSSIER / "apercu.png").exists()


def test_les_categories_publiques_ont_toutes_un_emoji_radar():
    """Les cartes et le digest ne doivent jamais retomber sur un Twemoji."""
    for categorie in CATEGORIES_PUBLIQUES:
        mention = config.EMOJIS_PUBLICS.get(categorie)
        assert mention, f"aucun émoji radar configuré pour {categorie}"
        assert mention.startswith("<:radar_"), mention


def test_prefixe_public_remplace_l_emoji_unicode(monkeypatch):
    """« 🚀 SpaceX » devient l'émoji radar + « SpaceX », sans double fusée."""
    monkeypatch.setattr(
        config, "EMOJIS_PUBLICS", {"lancements": "<:radar_lancements:123>"}
    )

    assert public_style.prefixe_public("lancements", "🚀 SpaceX") == (
        "<:radar_lancements:123> SpaceX"
    )
    assert public_style.prefixe_public("inconnue", "🌌 X") == "🌌 X"


def test_prefixe_public_conserve_l_alerte_exceptionnelle(monkeypatch):
    """Le marqueur ⚡ n'est pas l'émoji de catégorie : il reste en tête."""
    monkeypatch.setattr(
        config, "EMOJIS_PUBLICS", {"lancements": "<:radar_lancements:123>"}
    )

    assert public_style.prefixe_public(
        "lancements", "⚡ ÉVÉNEMENT EXCEPTIONNEL"
    ) == "⚡ ÉVÉNEMENT EXCEPTIONNEL"


def test_le_bandeau_imminent_garde_l_alarme_et_ajoute_le_radar():
    """Un dernier palier reste rouge et garde 🚨 devant le radar."""
    embed = public_style.public_embed(
        "lancements", "Test", palier="T-15min", style_prive=True
    )

    assert "🚨" in embed["description"]
    assert config.EMOJIS_PUBLICS["lancements"] in embed["description"]
