"""
Sentinelle Spatiale · Les 4 retouches du 15/10 sur #cosmos-violent

Retour 15/10 (screenshot ATel #18103, message H. « Modifications à
faire ») : sur la fiche « Photométrie Sloan g'r'i' de la supernova de
type Ic-BL SN 2026acxa » —
  1. Retirer la distance (« Voir le télégramme (distance en cours
     d'estimation) » = field inventé, l'ATel ne la donne que rarement) ;
  2. Ajouter la magnitude (elle EST dans le corps du télégramme, table
     photométrique : r' = 14.830, g' = 15.069, i' = 14.973) ;
  3. Ajouter la date de découverte (« SN 2026acxa … was discovered on
     2026 September 25 by the Zwicky Transient Facility ») ;
  4. Corriger les entités HTML de l'encadré Source (« g&#39;r&#39;i&#39; »
     sortait littéralement dans le salon).

Le corps RÉEL d'ATel #18103 a été téléchargé le 15/10 et sert de
fixture (structure exacte : table <tr>…<td>14.830</td> + phrase
« discovered on 2026 September 25 »).
"""

import re
import requests

import pytest

from sentinelle.modules.cosmos_violent import cosmos_service as cs


# ── Fixture : corps RÉEL d'ATel #18103 (téléchargé 15/10) ─────────
# Seul le squelette utile est conservé ; les regex du service sont
# tolérantes (pas de dépendance aux espaces exacts).
_CORPS_REEL_18103 = """Titre et navigation ignorés
<p>We report optical photometric observations of SN 2026acxa, obtained
on 2026 October 01 UT with the 0.6m telescope at Ckoirama Observatory,
Universidad de Antofagasta, Chile.</p>
<p>SN 2026acxa (ZTF26abxkuhv) was discovered on 2026 September 25 by
the Zwicky Transient Facility (ZTF; TNS Discovery Report No. 324888).
The transient is associated with the galaxy ESO 598-017 (z = 0.008089)
and was classified as a Type Ic-BL supernova by Balcon.</p>
<table> <tr><th>Date</th><th>JD</th><th>Filter</th><th>Exp</th>
<th>Magnitude</th><th>Error</th></tr>
<tr><td>2026 Oct 01.15505</td><td>2461314.65834</td><td>r'</td>
<td>2x300</td><td>14.830</td><td>0.009</td></tr>
<tr><td>2026 Oct 01.16311</td><td>2461314.66641</td><td>g'</td>
<td>2x300</td><td>15.069</td><td>0.007</td></tr>
<tr><td>2026 Oct 01.17036</td><td>2461314.67365</td><td>i'</td>
<td>2x300</td><td>14.973</td><td>0.012</td></tr>
</table>"""


def test_fix1_plus_de_field_distance_mensonger():
    """Le field « Voir le télégramme (distance en cours d'estimation) »
    disparaît : c'était un remplissage inventé, pas une donnée."""
    item = {"tel": 18103, "titre": "Sloan g'r'i' Photometry of the Type Ic-BL SN 2026acxa"}
    embed = cs.construire_embed_atel(item, "supernova", "📶📶📶")
    noms = [f["name"] for f in embed["fields"]]
    assert not any("Distance" in n for n in noms), noms


def test_fix2_magnitude_extraite_du_corps_reel():
    mags = cs._extraire_magnitude(_CORPS_REEL_18103)
    assert mags is not None
    # La plus BRIGHT des lignes = 14.830 (r') : min numérique, pas la 1ère.
    assert mags.startswith("14.8")


def test_fix3_date_de_découverte_extraite_du_corps_reel():
    date = cs._extraire_date_decouverte(_CORPS_REEL_18103)
    assert date == "25/09/2026", date


def test_fix4_source_sans_entites_html():
    item = {
        "tel": 18103,
        "titre": "Sloan g&#39;r&#39;i&#39; Photometry of the Type Ic-BL SN 2026acxa",
    }
    embed = cs.construire_embed_atel(item, "supernova", "📶📶📶")
    src = next(f["value"] for f in embed["fields"] if "Source" in f["name"])
    assert "g'r'i'" in src, src
    assert "&#39;" not in src, src


def test_la_fiche_complete_porte_magnitude_et_decouverte():
    """La fiche du grief exact (dès le prochain télégramme supernova)."""
    item = {"tel": 18103, "titre": "Sloan g'r'i' Photometry of the Type Ic-BL SN 2026acxa"}
    embed = cs.construire_embed_atel(
        item, "supernova", "📶📶📶",
        magnitude=cs._extraire_magnitude(_CORPS_REEL_18103),
        date_decouverte=cs._extraire_date_decouverte(_CORPS_REEL_18103),
    )
    noms = [f["name"] for f in embed["fields"]]
    valeurs = {f["name"]: f["value"] for f in embed["fields"]}
    assert "📡 Distance" not in noms
    assert "✨ Magnitude" in noms
    assert "📅 Découverte" in noms
    assert valeurs["📅 Découverte"] == "25/09/2026"


def test_le_cycle_fetch_le_corps_uniquement_pour_les_nouvelles_annonces():
    """UUNE requête par NOUVELLE annonce, jamais pour les déjà-vus ni en
    dry-run — et un corps KO ne bloque PAS l'annonce (dégradation)."""
    item = {"tel": 18103, "titre": "Spectroscopic Classification of Supernova 2026acxa"}
    with (
        __import__("unittest.mock", fromlist=["patch"]).patch.object(
            cs, "fetch_gw", return_value=[]
        ),
        __import__("unittest.mock", fromlist=["patch"]).patch.object(
            cs, "fetch_atel", return_value=[item]
        ),
        __import__("unittest.mock", fromlist=["patch"]).patch.object(
            cs, "_etat", return_value={}
        ),
        __import__("unittest.mock", fromlist=["patch"]).patch.object(
            cs, "_traduire_titres_atel", return_value={}
        ),
        __import__("unittest.mock", fromlist=["patch"]).patch.object(
            cs, "fetch_atel_body", side_effect=requests.RequestException("timeout")
        ) as mock_body,
        __import__("unittest.mock", fromlist=["patch"]).patch.object(
            cs.db, "creer_event", return_value=3
        ),
        __import__("unittest.mock", fromlist=["patch"]).patch.object(
            cs.db, "enregistrer_message_discord"
        ),
        __import__("unittest.mock", fromlist=["patch"]).patch.object(cs, "_sauver_etat"),
        __import__("unittest.mock", fromlist=["patch"]).patch.object(
            cs.discord_sender, "send_embed", return_value="778"
        ) as mock_send,
    ):
        actions = cs.run_cosmos_violent(dry_run=False)
    assert actions == 1
    mock_body.assert_called_once_with(18103)
    # Dégradation : l'annonce part quand même, SANS magnitude ni date.
    payload = mock_send.call_args.args[1]
    noms = [f["name"] for f in payload["fields"]]
    assert not any("Magnitude" in n for n in noms)
    assert not any("Découverte" in n for n in noms)
