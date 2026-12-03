"""
Sentinelle Spatiale · Transit de Mercure SPECTACULAIRE (07/10/2026)

Retour utilisateur : « le jour où un transit mercurien arrive
(rarissime), la notif soit spectaculaire — je veux être impressionné ».
Verrouille : gabarit dédié or « ÉVÉNEMENT DU SIÈCLE » (rareté, compte à
rebours, contexte 2019→2032→2039, sécurité ND5), couleur or (rouge
conservé au T-15min), carte PIL du disque solaire avec la VRAIE
trajectoire (contacts + loupe ×10), envoi en grande image intégrée
avec repli sans image.
"""

import io
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest

from sentinelle.core import carte_mercure as cm
from sentinelle.core.embed_templates import OR_MERCURE
from sentinelle.modules.transits import mercure_service as ms

FICHE = {
    "pic_utc": "2032-11-13T10:40:00+00:00",
    "debut_utc": "2032-11-13T08:42:00+00:00",
    "fin_utc": "2032-11-13T13:10:00+00:00",
    "duree_h": 4.47,
    "sep_min_deg": 0.10,
    "planete": "Mercure",
    "hauteurs_soleil": {"site_alpha": 19.0, "site_beta": 18.0},
    "visible_ici": True,
    "ref_id": "MER-TEST",
}


def _fiche_2032():
    """Fiche RÉELLE du transit du 13/11/2032 : la fenêtre est détectée
    par un mini-scan local (±24 h, pas 5 min) autour de la date du
    catalogue NASA — aucune date inventée pour la carte."""
    import numpy as np

    from sentinelle.core.skyfield_engine import _get_ephemerides, _get_ts, get_lieu

    eph, ts = _get_ephemerides(), _get_ts()
    jour = datetime(2032, 11, 13, 0, 0, tzinfo=timezone.utc)
    instants = [jour + timedelta(minutes=5 * k) for k in range(577)]  # ±24 h
    t_g = ts.from_datetimes(instants)
    obs = eph["earth"] + get_lieu("site_alpha")
    p = obs.at(t_g)
    p_mer = p.observe(eph["mercury"]).apparent()
    p_sol = p.observe(eph["sun"]).apparent()
    sep = p_sol.separation_from(p_mer).degrees
    devant = p_mer.distance().au < p_sol.distance().au
    ok = np.where((sep <= ms.SEUIL_SEP_DEG) & devant)[0]
    assert len(ok) >= 2, "le transit du 13/11/2032 doit être dans la fenêtre"
    debut = instants[int(ok[0])]
    fin = instants[int(ok[-1])]
    pic = instants[int(ok[int(np.argmin(sep[ok]))])]
    transit = {
        "pic_utc": pic.isoformat(),
        "debut_utc": debut.isoformat(),
        "fin_utc": fin.isoformat(),
        "duree_h": (fin - debut).total_seconds() / 3600.0,
        "sep_min_deg": float(sep[ok].min()),
    }
    fiche = ms.construire_fiche(transit)
    fiche["ref_id"] = "MER-20321113-MER"
    return fiche


# ── 1. L'embed « ÉVÉNEMENT DU SIÈCLE » ────────────────────────────


def test_titre_et_couleur_or():
    d = ms.construire_embed(FICHE)
    assert "TRANSIT DE MERCURE" in d["title"].upper()
    assert "ÉVÉNEMENT DU SIÈCLE" in d["description"].upper()
    assert d["color"] == OR_MERCURE


def test_rarete_contexte_securite_dans_les_champs():
    d = ms.construire_embed(FICHE)
    champs = {f["name"]: f["value"] for f in d["fields"]}
    rarete = next(v for k, v in champs.items() if "Rareté" in k)
    assert "14 par siècle" in rarete
    contexte = next(v for k, v in champs.items() if "Contexte" in k)
    assert "Précédent : 11/11/2019" in contexte
    assert "suivant : 07/07/2039" in contexte
    securite = next(v for k, v in champs.items() if "Sécurité" in k)
    assert "ND5" in securite


def test_compte_a_rebours_2032_depuis_2026():
    maintenant = datetime(2026, 10, 7, 12, 0, tzinfo=timezone.utc)
    pic = datetime(2032, 11, 13, 10, 40, tzinfo=timezone.utc)
    txt = ms._compte_a_rebours(pic, now=maintenant)
    jours = (pic - maintenant).days
    assert txt.startswith("6 ans")
    assert f"J-{jours:,}".replace(",", " ") in txt


def test_compte_a_rebours_crescendo():
    base = datetime(2032, 11, 13, 10, 40, tzinfo=timezone.utc)
    assert ms._compte_a_rebours(base, now=base - timedelta(days=75)) \
        .startswith("2 mois")
    assert ms._compte_a_rebours(base, now=base - timedelta(days=3)) \
        .startswith("J-3")
    assert ms._compte_a_rebours(base, now=base - timedelta(minutes=18)) \
        .startswith("T-18 min")


def test_t15_passe_en_rouge_imminent():
    d = ms.construire_embed(FICHE, palier="T-15min")
    assert d["color"] == 0xE74C3C
    horodatage = next(f["value"] for f in d["fields"] if "Horodatage" in f["name"])
    assert "ÇA COMMENCE" in horodatage


def test_paliers_or_non_imminents():
    for palier in ("1an", "30j", "10j", "7j", "1j"):
        d = ms.construire_embed(FICHE, palier=palier)
        assert d["color"] == OR_MERCURE
        assert "🚨 SIGNAL IMMINENT" not in d["description"]


# ── 2. La carte du disque solaire ─────────────────────────────────


def test_carte_rend_un_png_aux_bonnes_dimensions():
    png = cm.dessiner_carte_mercure(_fiche_2032())
    assert png is not None and png[:8] == b"\x89PNG\r\n\x1a\n"
    from PIL import Image

    image = Image.open(io.BytesIO(png))
    assert image.size == (cm.LARGEUR_PX, cm.HAUTEUR_PX)


def test_carte_disque_dore_avec_point_noir_et_loupe():
    fiche = _fiche_2032()
    png = cm.dessiner_carte_mercure(fiche)
    from PIL import Image

    import numpy as np

    image = Image.open(io.BytesIO(png)).convert("RGB")

    # le disque est OR au centre (dégradé clair)
    r, g, b = image.getpixel((cm.CENTRE_X, cm.CENTRE_Y))
    assert r > 240 and g > 200 and b < 180

    # le point du maximum (VRAIE trajectoire) est très sombre, bien
    # DANS le disque
    xs, ys, sep_deg, _ = cm._trajectoire(fiche)
    imin = int(np.argmin(sep_deg))
    x_m, y_m = int(xs[imin]), int(ys[imin])
    assert (x_m - cm.CENTRE_X) ** 2 + (y_m - cm.CENTRE_Y) ** 2 \
        < (cm.RAYON_PX - 12) ** 2
    rr, gg, bb = image.getpixel((x_m, y_m))
    assert rr + gg + bb < 200, "le point noir de Mercure doit être dessiné"

    # la loupe ×10 : le point grossi est pile à son centre
    rr, gg, bb = image.getpixel((828, 462))
    assert rr + gg + bb < 150


def test_carte_non_bloquante_si_fiche_cassee():
    assert cm.dessiner_carte_mercure({"pic_utc": "n'importe quoi"}) is None


# ── 3. Envoi : grande image intégrée + repli ──────────────────────


def test_envoi_palier_avec_carte_integree():
    with (
        patch.object(cm, "dessiner_carte_mercure", return_value=b"PNG"),
        patch.object(ms.discord_sender, "send_embed_with_file",
                     AsyncMock(return_value="42")) as mock_file,
        patch.object(ms.discord_sender, "send_embed",
                     AsyncMock(return_value="43")) as mock_seul,
    ):
        message_id = ms._envoyer_avec_carte_mercure(FICHE, {"title": "x"})

    assert message_id == "42"
    mock_file.assert_awaited_once()
    assert mock_file.call_args.args[2] == b"PNG"
    assert mock_file.call_args.kwargs["nom_fichier"] == "carte_mercure.png"
    assert mock_file.call_args.kwargs["subcategory"] == "mercure"
    mock_seul.assert_not_awaited()


def test_envoi_repli_sans_image_si_carte_ko():
    with (
        patch.object(cm, "dessiner_carte_mercure", return_value=None),
        patch.object(ms.discord_sender, "send_embed",
                     AsyncMock(return_value="43")) as mock_seul,
        patch.object(ms.discord_sender, "send_embed_with_file",
                     AsyncMock(return_value="42")) as mock_file,
    ):
        message_id = ms._envoyer_avec_carte_mercure(FICHE, {"title": "x"})

    assert message_id == "43"
    mock_seul.assert_awaited_once()
    mock_file.assert_not_awaited()


# ── 4. Le paramètre couleur d'EmbedBuilder ────────────────────────


def test_builder_couleur_explicite_battue_par_imminent():
    from sentinelle.core.embed_builder import EmbedBuilder

    builder = EmbedBuilder(
        category="transits", signal_label="TEST",
        event_title="TEST", narrative="n", fields=[],
        couleur=0x123456,
    )
    assert builder.to_dict()["color"] == 0x123456
    builder_rouge = EmbedBuilder(
        category="transits", signal_label="TEST",
        event_title="TEST", narrative="n", fields=[],
        couleur=0x123456, imminent=True,
    )
    assert builder_rouge.to_dict()["color"] == 0xE74C3C
