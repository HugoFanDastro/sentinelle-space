"""
Sentinelle Spatiale · La couleur NOIRE SpaceX partait `color: None`

Retour 13/10 (screenshot + constat « le bandeau latéral n'est même pas
noir ») : le Rappel 1j du Falcon 9 Starlink Group 15-25 (11/10, doublon)
rendait un bandeau gris/blanc au lieu du noir SpaceX.

Cause racine (prouvée à l'API) : les deux messages renvoient `color: None`
— le payload n'a JAMAIS porté de couleur. Or la chaîne côté code était
correcte (config spacex = 0x000000, attention=0 posé le 09/10). Le
coupable est discord.py : `Embed.to_dict()` ne sérialise `color` QUE si
`self.colour` est truthy, et `Colour(0)` (noir 0x000000) est FALSY
(`int(0) == False`) → la couleur noire était silencieusement retirée du
payload. Toutes les fiches noires (SpaceX) rendaient le gris Discord.
"""

import discord

from sentinelle.core.embed_builder import EmbedBuilder


def _builder_spacex() -> EmbedBuilder:
    return EmbedBuilder(
        category="lancements",
        subcategory="spacex",
        signal_label="LANCEMENT",
        event_title="🚀 FALCON 9 BLOCK 5 | STARLINK GROUP 15-25",
        narrative="Dans un déchirement d'acier et de flammes...",
        fields=[("📦", "Opérateur", "SpaceX")],
        signal_level="📶📶📶",
        attention=0,  # le fix 09/10 : le 1j garde la couleur opérateur
    )


def test_le_noir_spacex_arrive_dans_le_payload_reellement_envoye():
    """Le payload webhook porte `color: 0`, pas `color: None` ni absence.

    C'est CE payload qui arrive au POST aiohttp de discord_sender —
    le bug du 11/10 : discord.Embed.to_dict() virait Colour(0).
    """
    payload = _builder_spacex().to_dict()
    assert payload.get("color") == 0, (
        f"color attendu 0 (noir SpaceX), reçu {payload.get('color')!r}"
    )


def test_la_version_discord_py_deploiee_perdait_le_noir():
    """Reconstitution de la chaîne discord.py du 11/10 : sa to_dict()
    virait Colour(0) (falsy). Les versions récentes le gardent — le fix
    ne doit PAS reposer sur ce comportement : on force la clé nous-même."""
    natif = discord.Embed(title="x", color=discord.Colour(0)).to_dict()
    # On n'affirme PAS le comportement de discord.py (déploie sur la VM :
    # absent ; local : présent) — on affirme juste que NOTRE chaîne tient.
    payload = _builder_spacex().to_dict()
    assert payload["color"] == 0


def test_les_autres_couleurs_ne_changent_pas():
    """Non-régression : non-noir reste sérialisé, report jaune intact."""
    payload = _builder_spacex().to_dict()
    assert payload["color"] == 0

    from sentinelle.modules.lancements.launch_service import construire_embed
    l = {
        "mission_name": "Falcon 9 Block 5 | Starlink Group 15-25",
        "rocket": "Falcon 9 Block 5",
        "payload": "Starlink Group 15-25",
        "launch_site": "Vandenberg SFB",
        "orbit": "LEO",
        "operator": "SpaceX",
        "net_utc": "2026-10-13T01:00:00Z",
        "window_start": "2026-10-12T23:00:00Z",
        "window_end": "2026-10-13T03:00:00Z",
        "sous_categorie": "spacex",
    }
    report = construire_embed(l, report_de="2026-10-12T01:00:00Z")
    assert report["color"] == 0xF1C40F


def test_imminent_reste_rouge():
    """Le T-15min rouge urgence n'est pas écrasé par la reprise."""

    class B(EmbedBuilder):
        pass  # même machine : imminent force COULEUR_IMMINENTE

    b = B(
        category="lancements",
        subcategory="spacex",
        signal_label="LANCEMENT",
        event_title="x",
        narrative="n",
        fields=[],
        imminent=True,
    )
    assert b.to_dict()["color"] == 0xE74C3C  # COULEUR_IMMINENTE
