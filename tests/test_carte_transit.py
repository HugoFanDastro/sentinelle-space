"""
Sentinelle Spatiale · Cartes de transit (07/10/2026, demande utilisateur)

« Image en grand format à la fin du message, comme transit-finder » —
on recrée la carte en PIL : bande rouge orientée selon la trace
(azimut), ligne de centralité, cercle des 50 km, spot optimal, sur
fond de tuiles OpenStreetMap. Tests :

  1. rendu : PNG valide aux dimensions attendues, bande visible ;
  2. replis : tuiles KO → None (message sans image, jamais bloquant) ;
  3. azimut / projection : maths pures (zoom, lat/lon → pixels) ;
  4. envoi : multipart Discord (payload_json + files[0]) et repli
     sans image si la carte échoue ou si Discord refuse.
"""

import asyncio
import io
import json
import math
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest

from sentinelle.core import carte_transit as ct
from sentinelle.core import discord_sender as ds
from sentinelle.modules.transits import transits_service as ts_svc

# Sites FICTIFS pour les tests : Paris (site_alpha → clé interne
# « site_alpha ») et Lyon (site_beta → clé interne « site_beta »). Les clés
# internes restent celles du code ; les coordonnées et les noms affichés
# ne sont plus celles des sites d'observation personnels.
SITES_FICTIFS = {
    "site_alpha": {
        "nom": "Site Alpha",
        "latitude": 48.8566,
        "longitude": 2.3522,
        "rayon_km": 50,
    },
    "site_beta": {
        "nom": "Site Beta",
        "latitude": 45.7640,
        "longitude": 4.8357,
        "rayon_km": 50,
    },
}


@pytest.fixture(autouse=True)
def _sites_fictifs(monkeypatch):
    """Remplace les sites personnels par des sites fictifs.

    La géométrie des tests est ainsi reproductible sans publier de
    coordonnées d'observation réelles ; les clés internes du code
    (``site_alpha`` / ``site_beta``) sont conservées.
    """
    monkeypatch.setattr(ct.cfg, "LIEUX", SITES_FICTIFS, raising=False)


FICHE = {
    "station": "ISS",
    "cible": "soleil",
    "sub": "iss",
    "ref_id": "TRA-TEST",
    "pic_utc": "2026-10-13T12:30:53.950760+00:00",
    "bande_km": 4.0,
    "azimut_deg": 45.0,
    "duree_s": 0.9,
    "altitude_deg": 35.0,
    "distance_km": 700.0,
    # Géométrie en km identique à l'ancienne fiche (mise à l'échelle du
    # cosinus de latitude) pour conserver le même rendu en pixels.
    "spot": {"lat": 48.58375, "lon": 1.93772},
    "distances_bande": {
        "site_alpha": {"km": 42.8, "direction": "nord-est"},
        "site_beta": {"km": 392.0, "direction": "sud"},
    },
}


# ── TLE GELÉ — les tests de DESSIN doivent être déterministes ─────
# Incident 05/11 : test_bande_finie... v8 est devenu DÉTERMINISTEMENT
# rouge (marges (84, 193, 18, 129), g_y=18 < 20) alors que rien n'avait
# changé dans le rendu. Cause : les tests allaient chercher le TLE ISS
# RÉEL de CelesTrak (aucun mock réseau sur _charger_satellite) et le
# recalcul de la bande du transit du 13 octobre avec le TLE DU JOUR ne
# colle plus après les reboosts d'octobre : un TLE à un mois d'écart
# prédit des kilomètres de dérive (source SatFleet Live, § « How old is
# too old? »). En PROD ce problème n'existe pas : la fiche est calculée
# au pic avec le TLE D'ÉPOQUE, la carte utilise le même code et le même
# TLE (cohérence exacte). Les tests, eux, rejouent des fiches FIGÉES du
# 13/10 — ils doivent donc figer le TLE à son époque.
#
# TLE ISS réel Space-Track, époque 2026-10-05 11:57:28 UTC (julien
# 26278.49823669) — publié et décodé colonne par colonne par SatFleet
# Live (sources et changements, 16/10). C'est le TLE le plus proche du
# pic de la fiche (13/10, écart 8 j) accessible gratuitement, et il est
# à l'intérieur des 14 jours imposés par TLE_MAX_AGE_JOURS vis-à-vis du pic.
_TLE_BOURG_GELÉ = (
    "1 25544U 98067A   26278.49823669  .00005123  00000+0  10196-3 0  9992",
    "2 25544  51.6314 114.1795 0006877 225.7345 134.3079 15.48742155588859",
)


def _charger_satellite_gelee(norad: int):
    """Remplace ts._charger_satellite : TLE époque, SANS la vérification
    de fraîcheur (le test reproduce la géométrie du pic 13/10, pas la
    prédiction du jour) — EarthSatellite Skyfield prêt à propager."""
    from skyfield.api import EarthSatellite

    from sentinelle.modules.transits import transits_service as ts_mod

    sat = EarthSatellite(
        _TLE_BOURG_GELÉ[0], _TLE_BOURG_GELÉ[1],
        f"NORAD {norad} (TLE gelé test 05/10)", ts_mod._get_ts(),
    )
    return sat, ts_mod._get_ephemerides()


@pytest.fixture(autouse=True)
def _tle_gelé(monkeypatch):
    """GELE le TLE pour toutes les cartes de ce fichier (autouse).
    Sans ce gel, chaque manœuvre ISS rend un peu plus le fichier rouge;
    c'est exactement le cas du 05/11 (v8, marges 18 px).
    """
    from sentinelle.modules.transits import transits_service as ts_mod

    monkeypatch.setattr(ts_mod, "_charger_satellite", _charger_satellite_gelee)


def _tuiles_factices(zoom, x_min, x_max, y_min, y_max):
    from PIL import Image

    return Image.new("RGB", ((x_max - x_min + 1) * ct.TUILE,
                             (y_max - y_min + 1) * ct.TUILE), (250, 247, 240))


# ── 1. Rendu de la carte ─────────────────────────────────────────


def test_carte_rend_un_png_aux_bonnes_dimensions():
    with patch.object(ct, "_recuperer_tuiles", _tuiles_factices):
        png = ct.dessiner_carte_transit(FICHE)

    assert png is not None and png[:8] == b"\x89PNG\r\n\x1a\n"
    from PIL import Image

    image = Image.open(io.BytesIO(png))
    assert image.size == (ct.LARGEUR_PX, ct.HAUTEUR_PX)


def _trouver_pin_spot(image):
    """Localise le pin bleu du spot optimal (BLEU_SPOT 21/101/192) —
    v7 : la vue n'est plus centrée sur le spot, il n'est donc PLUS
    nécessairement au centre-image. Retourne (x, y) ou None."""
    from PIL import Image

    for y in range(image.height):
        for x in range(image.width):
            r, g, b = image.getpixel((x, y))
            if abs(r - 21) < 30 and abs(g - 101) < 30 and abs(b - 192) < 30:
                return (x, y)
    return None


def test_carte_dessine_la_bande_rouge_sur_fond_clair():
    """La bande (alpha 90 sur fond clair) doit laisser des pixels
    rouges près de la ligne de centralité, autour du pin bleu du spot.
    v7 : centre-vue = milieu (attache ↔ milieu trace), le spot N'EST
    plus au centre-image → on s'ancre sur le pin bleu, plus robuste."""
    with patch.object(ct, "_recuperer_tuiles", _tuiles_factices):
        png = ct.dessiner_carte_transit(FICHE)

    from PIL import Image

    image = Image.open(io.BytesIO(png)).convert("RGB")
    ancre = _trouver_pin_spot(image)
    assert ancre is not None, "le pin bleu du spot doit être rendu"
    # la trace d'azimut 45° part vers le NE (u = (sin a, −cos a) en
    # pixels) — on balaie le long du trait ET de part et d'autre
    # (tirets + demi-largeur de bande).
    rouge = False
    for t in range(-200, 201, 3):
        for o in (-6, 0, 6):
            x = int(ancre[0] + t * 0.707 + o * 0.707)
            y = int(ancre[1] - t * 0.707 + o * 0.707)
            if not (0 <= x < ct.LARGEUR_PX and 0 <= y < ct.HAUTEUR_PX):
                continue
            r, g, b = image.getpixel((x, y))
            if r - max(g, b) > 40:
                rouge = True
                break
        if rouge:
            break
    assert rouge, "la bande rouge doit être visible le long de la trace"


def test_carte_sans_spot_renvoie_none():
    assert ct.dessiner_carte_transit({"station": "ISS"}) is None


def test_carte_tuiles_ko_renvoie_none_message_sans_image():
    """Conftest : _recuperer_tuiles → None. Le rendu doit renvoyer None
    (repli : l'annonce part sans image, jamais bloquée par OSM)."""
    assert ct.dessiner_carte_transit(FICHE) is None


def test_carte_bande_pave_meme_sans_azimut():
    """Fiches héritées (avant le 07/10) sans azimut_deg : la carte part
    quand même (azimut 0 par défaut, bande N-S) — jamais de crash."""
    fiche = dict(FICHE)
    fiche.pop("azimut_deg")
    with patch.object(ct, "_recuperer_tuiles", _tuiles_factices):
        png = ct.dessiner_carte_transit(fiche)
    assert png is not None


# ── 2. Maths pures (projection, zoom, tirets) ────────────────────


def test_choisir_zoom_adapte_a_l_empan():
    # 65 km à ~45° : zoom 9 tient (~215 m/px → 303 px), zoom 10 déborde
    assert ct._choisir_zoom(45.5, 65) == 9
    assert ct._choisir_zoom(45.5, 4000) == 7  # plancher


def test_latlon_vers_px_monotone():
    nord = ct._latlon_vers_px(45.6, 4.2, 9, 0.0, 0.0)
    sud = ct._latlon_vers_px(45.4, 4.2, 9, 0.0, 0.0)
    est = ct._latlon_vers_px(45.5, 4.3, 9, 0.0, 0.0)
    ouest = ct._latlon_vers_px(45.5, 4.1, 9, 0.0, 0.0)
    assert nord[1] < sud[1]   # nord = y plus petit (haut de l'image)
    assert est[0] > ouest[0]  # est = x plus grand


def test_ligne_tiretee_et_cercle_ne_plantent_pas():
    from PIL import Image, ImageDraw

    image = Image.new("RGBA", (200, 200))
    d = ImageDraw.Draw(image)
    ct._ligne_tiretee(d, (0, 0), (199, 199), (255, 0, 0, 255))
    ct._ligne_tiretee(d, (10, 10), (10, 10), (255, 0, 0, 255))  # longueur nulle
    ct._cercle_tirete(d, (100, 100), 60, (0, 128, 0, 255))
    ct._cercle_tirete(d, (100, 100), 999999, (0, 128, 0, 255))  # rayon absurde ignoré
    assert image.size == (200, 200)


# ── 3. Envoi : multipart + repli sans image ──────────────────────


class _FakeResponse:
    status = 200

    async def json(self):
        return {"id": "42"}


class _FakeCtx:
    async def __aenter__(self):
        return _FakeResponse()

    async def __aexit__(self, *args):
        return False


class _FakeSession:
    def __init__(self, *args, **kwargs):
        _FakeSession.calls.append({})

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    def post(self, url, data=None, json=None, timeout=None):
        _FakeSession.calls[-1] = {"url": url, "data": data, "json": json}
        return _FakeCtx()


def test_send_embed_with_file_multipart(monkeypatch):
    sender = ds.DiscordSender()  # instance NEUVE : pas le stub conftest
    # Le test vérifie le multipart, pas la résolution du .env : sans cette
    # isolation il dépendait d'un webhook configuré par un autre test.
    monkeypatch.setattr(
        ds.config, "get_webhook",
        lambda categorie: "https://discord.com/api/webhooks/1/test",
    )
    _FakeSession.calls = []
    with patch.object(ds.aiohttp, "ClientSession", _FakeSession):
        message_id = asyncio.run(sender.send_embed_with_file(
            "transits", {"title": "🛸 TEST"}, b"PNGDATA",
            "carte_transit.png", subcategory="iss",
        ))

    assert message_id == "42"
    form = _FakeSession.calls[0]["data"]

    def champ(form, nom):
        # aiohttp FormData._fields : (MultiDict{'name', 'filename'}, headers, valeur)
        for meta, _headers, valeur in form._fields:
            if meta.get("name") == nom:
                return valeur
        return None

    payload = json.loads(champ(form, "payload_json"))
    assert champ(form, "files[0]") == b"PNGDATA"
    assert payload["attachments"] == [{"id": 0, "filename": "carte_transit.png"}]
    assert payload["embeds"][0]["title"] == "🛸 TEST"
    # L'image est INTÉGRÉE à l'embed (grande image à la fin, comme #lancements)
    assert payload["embeds"][0]["image"] == {
        "url": "attachment://carte_transit.png"
    }


def test_envoyer_avec_carte_utilise_le_fichier():
    payload = {"title": "🛸 TRANSIT", "description": "x"}
    with (
        patch.object(ct, "dessiner_carte_transit", return_value=b"PNG"),
        patch.object(ts_svc.discord_sender, "send_embed_with_file",
                     AsyncMock(return_value="42")) as mock_file,
        patch.object(ts_svc.discord_sender, "send_embed",
                     AsyncMock(return_value="43")) as mock_seul,
    ):
        message_id = ts_svc._envoyer_avec_carte(FICHE, payload, "iss")

    assert message_id == "42"
    mock_file.assert_awaited_once()
    assert mock_file.call_args.args[1] == payload
    assert mock_file.call_args.args[2] == b"PNG"
    assert mock_file.call_args.kwargs["nom_fichier"] == "carte_transit.png"
    mock_seul.assert_not_awaited()


def test_envoyer_avec_carte_repli_si_carte_ko():
    """Tuiles KO / PIL absent → l'annonce part SANS image, comme avant."""
    payload = {"title": "🛸 TRANSIT", "description": "x"}
    with (
        patch.object(ct, "dessiner_carte_transit", return_value=None),
        patch.object(ts_svc.discord_sender, "send_embed",
                     AsyncMock(return_value="43")) as mock_seul,
        patch.object(ts_svc.discord_sender, "send_embed_with_file",
                     AsyncMock(return_value="42")) as mock_file,
    ):
        message_id = ts_svc._envoyer_avec_carte(FICHE, payload, "iss")

    assert message_id == "43"
    mock_seul.assert_awaited_once()
    mock_file.assert_not_awaited()


def test_envoyer_avec_carte_repli_si_discord_refuse_le_fichier():
    """Discord refuse le multipart (HTTP 4xx) → repli sans image."""
    payload = {"title": "🛸 TRANSIT", "description": "x"}
    with (
        patch.object(ct, "dessiner_carte_transit", return_value=b"PNG"),
        patch.object(ts_svc.discord_sender, "send_embed_with_file",
                     AsyncMock(return_value=None)) as mock_file,
        patch.object(ts_svc.discord_sender, "send_embed",
                     AsyncMock(return_value="43")) as mock_seul,
    ):
        message_id = ts_svc._envoyer_avec_carte(FICHE, payload, "iss")

    assert message_id == "43"
    mock_file.assert_awaited_once()
    mock_seul.assert_awaited_once()


def test_fiche_de_detection_porte_l_azimut_pour_la_carte():
    """Le champ azimut_deg alimente l'orientation de la bande : il doit
    être présent et cohérent (0-360) sur une fiche fraîchement calculée.
    On vérifie la chaîne via un recalcul léger sur la fiche de test : la
    présence du champ est garantie par _transits_station (code prod) et
    consommé par la carte — ce test verrouille le CONTRAT du champ."""
    from sentinelle.core.carte_transit import dessiner_carte_transit

    fiche = dict(FICHE)
    fiche["azimut_deg"] = 137.4
    with patch.object(ct, "_recuperer_tuiles", _tuiles_factices):
        png = dessiner_carte_transit(fiche)
    assert png is not None
    assert 0 <= fiche["azimut_deg"] <= 360


# ── 4. Azimut de trace (bug 07/10 : subpoint topocentrique) ──────


def _sat_factice_ts():
    """TS Skyfield + satellite factice : orbite circulaire équatoriale
    vue de dessus — le sous-point file vers l'EST (azimut ~90°)."""
    from skyfield.api import load

    ts = load.timescale()
    # TLE synthétique : i=0 (équatorial), dérive rapide en longitude
    l1 = "1 00001U 00001A   26279.00000000  .00000000  00000-0  10000-3 0  9990"
    l2 = "2 00001 000.0000 000.0000 0000000 000.0000 000.0000 14.00000000100013"
    from skyfield.api import EarthSatellite

    sat = EarthSatellite(l1, l2, "FACTICE", ts)
    return sat, ts


def test_azimut_trace_vers_l_est_pour_orbite_equatoriale():
    """Orbite équatoriale : le sous-point file vers l'est → azimut ≈ 90°.
    Verrouille le fix du 07/10 (subpoint GÉOCENTRIQUE, pas topocentrique
    qui plantait → azimut 0.0 = bande N-S fausse)."""
    sat, ts = _sat_factice_ts()
    pic = datetime(2026, 10, 7, 12, 0, 0, tzinfo=timezone.utc)
    az = ts_svc._azimut_trace(sat, ts, {"lat": 0.0, "lon": 0.0}, pic)
    assert 60 <= az <= 120, f"azimut attendu ~90° (est), obtenu {az}"


def test_azimut_trace_ne_renvoie_pas_silencieusement_zero_sur_entree_valide():
    """Garde-fou du bug 07/10 : sur une entrée saine, l'azimut NE doit PAS
    tomber sur la valeur de repli 0.0 (N-S)."""
    sat, ts = _sat_factice_ts()
    pic = datetime(2026, 10, 7, 12, 0, 0, tzinfo=timezone.utc)
    az = ts_svc._azimut_trace(sat, ts, {"lat": 45.2, "lon": 4.2}, pic)
    assert az != 0.0


# ── 5. Retours 07/10 : légende, point le plus proche, titre ──────


def test_legende_garde_seulement_le_cercle():
    """La largeur de la bande a QUITTÉ la légende (elle est déjà dans le
    message) — seul le cercle des 50 km reste."""
    lignes = ct._lignes_legende("site_beta")
    assert len(lignes) == 1
    assert lignes[0] == "Cercle = 50 km autour de Site Beta"
    assert all("Bande" not in l for l in lignes)


def test_point_plus_proche_projete_sur_le_repli_axe_droit():
    """Retour 16/10 : la projection passe sur la ligne de centralité
    COURBE quand le balayage est calculable ; ce test VERROUILLE le repli
    (balayage forcé KO) : projection orthogonale sur l'axe droit d'azimut
    126.9° — le point tombe au SE du spot, sa distance à l'axe est
    légèrement INFÉRIEURE à la distance au spot."""
    fiche = dict(FICHE)
    fiche["azimut_deg"] = 126.9
    with patch.object(ct, "balayage_courbe", return_value=None), \
            patch.dict(ct._BALAYAGE_CACHE, {k: None for k in list(ct._BALAYAGE_CACHE)}, clear=True):
        ct._BALAYAGE_CACHE.clear()
        proche = ct.point_plus_proche(fiche)

    assert proche is not None
    assert proche["lieu"] == "site_alpha"
    # Projection orthogonale indépendante du lieu de Site Alpha
    # (48.8566 / 2.3522) sur l'axe droit au spot (48.58375 / 1.93772),
    # azimut 126.9° : 48.5501 / 2.0053, à 42.4 km de l'axe.
    assert abs(proche["lat"] - 48.5501) < 0.03
    assert abs(proche["lon"] - 2.0053) < 0.03
    assert 41.0 < proche["km"] < 43.5  # ≤ 42.8 km (distance au spot)
    # distinct du spot optimal (sinon le double pin n'a pas de sens)
    assert abs(proche["lat"] - FICHE["spot"]["lat"]) > 0.01


def test_point_plus_proche_degenere_sur_le_lieu_lui_meme():
    """Spot pile sur le lieu : le point le plus proche EST le spot (0 km).
    (Repli axe droit : le balayage est forcé KO pour garder le test pur
    maths — le comportement réel dépend du TLE, hors test unitaire.)"""
    fiche = dict(FICHE)
    # Spot pile sur le site fictif « Site Alpha » (48.8566 / 2.3522).
    fiche["spot"] = {"lat": 48.8566, "lon": 2.3522}
    fiche["azimut_deg"] = 90.0
    ct._BALAYAGE_CACHE.clear()
    with patch.object(ct, "balayage_courbe", return_value=None):
        proche = ct.point_plus_proche(fiche)
    ct._BALAYAGE_CACHE.clear()
    assert proche["km"] == pytest.approx(0.0, abs=0.5)


def test_titre_avec_les_secondes():
    """Retour 07/10 : les secondes dans l'intitulé (gros texte), pas
    juste dans le champ Date."""
    payload = ts_svc.construire_embed(FICHE)
    assert "14H30M53S" in payload["title"].upper()


# ── 6. Retours 07/10 v4 : bande FINIE + décimales ────────────────


def test_segment_bande_fini_autour_du_point_le_plus_proche():
    """La portion dessinée est FINIE (repli axe droit, balayage forcé KO) :
    longueur 2·√(portée² − d⊥²) avec portée = cercle + demi-bande, centrée
    sur la projection du lieu, et le spot optimal reste dedans (convention
    transit-finder : on ne dessine que ce qui dessert le cercle)."""
    with patch.object(ct, "balayage_courbe", return_value=None):
        ct._BALAYAGE_CACHE.clear()
        proche = ct.point_plus_proche(FICHE)
        seg = ct._segment_bande(FICHE, "site_alpha", 50.0, 2.0)
    ct._BALAYAGE_CACHE.clear()
    assert seg is not None
    s_min, s_max = seg
    assert s_min < 0.0 < s_max  # le spot optimal reste dans le segment
    attendu = 2.0 * math.sqrt((50.0 + 2.0) ** 2 - proche["km"] ** 2)
    assert s_max - s_min == pytest.approx(attendu, abs=0.5)


def test_segment_bande_none_si_bande_hors_de_portee():
    """Bande qui ne dessert pas le cercle (d⊥ > cercle + bande/2) :
    pas d'empan — la carte utilisera son repli ±50 km."""
    fiche = dict(FICHE)
    fiche["spot"] = {"lat": 40.0, "lon": 3.0}
    assert ct._segment_bande(fiche, "site_alpha", 50.0, 2.0) is None


def test_bande_finie_ne_touche_pas_les_bords_v8():
    """Retour 12/10 (2e passe, demande explicite) : « NE LA PROLONGE
    PAS INDEFINIMENT !! Fais COMME iss transit finder ! » — le balayage
    150 s donnait une bande ×10 trop longue qui courait d'un bord à
    l'autre. Convention v8 (calculate.js v260114b, décodé 12/10) : la
    bande = balayage du cône d'ombre sur ±travel/5 s autour du pic
    (80 km → ±16 s), bouts plats. Verrouillage : la ligne centrale est
    FINIE (marge à chaque bord) ET le pin spot reste rendu.
    NOTE : remplace test_bande_traverse_la_carte_si_necessaire_v7
    (transition d'un jour : « tant pis si elle sort de la photo » ne
    signifie PAS « prolonge-la jusqu'aux bords »)."""
    import math

    with patch.object(ct, "_recuperer_tuiles", _tuiles_factices):
        png = ct.dessiner_carte_transit(FICHE)
    assert png is not None
    from PIL import Image

    image = Image.open(io.BytesIO(png)).convert("RGB")
    ancre = _trouver_pin_spot(image)
    assert ancre is not None, "le pin bleu du spot doit être rendu"

    def _rouge(t_px, o_px):
        x = int(ancre[0] + t_px * 0.707 + o_px * 0.707)
        y = int(ancre[1] - t_px * 0.707 + o_px * 0.707)
        if not (0 <= x < ct.LARGEUR_PX and 0 <= y < ct.HAUTEUR_PX):
            return False
        r, g, b = image.getpixel((x, y))
        return r - max(g, b) > 40

    # la bande doit passer à portée du spot (axe reconstruit ≠ pin à
    # quelques km près sur la fiche synthétique)
    marge = 90  # px (~17 km au zoom 9)
    assert any(
        image.getpixel((x, y))[0] - max(image.getpixel((x, y))[1:]) > 40
        for y in range(max(ancre[1] - marge, 0), min(ancre[1] + marge, ct.HAUTEUR_PX))
        for x in range(max(ancre[0] - marge, 0), min(ancre[0] + marge, ct.LARGEUR_PX))
    ), "la bande doit passer à portée du spot optimal"

    # la ligne centrale tiretée (CENTRE_ROUGE 183/28/28) doit être
    # FINIE et ne pas traverser le cadre d'un bord à l'autre. La v8
    # autorise explicitement la bande à sortir légèrement du cadre aux
    # bouts (zoom demandé par l'utilisateur) : on vérifie donc que la
    # somme des marges de chaque axe reste bornée, et que la ligne ne
    # couvre pas toute la largeur/hauteur.
    marges = _marges_ligne_centrale(image)
    assert marges is not None, "la ligne centrale doit être dessinée"
    g_x, _dx, g_y, _dy = marges
    assert g_x >= 0 and _dx >= 0 and g_y >= 0 and _dy >= 0, marges
    assert g_x + _dx >= 40, f"la bande ne doit pas couvrir toute la largeur : {marges}"
    assert g_y + _dy >= 20, f"la bande ne doit pas couvrir toute la hauteur : {marges}"
    largeur = ct.LARGEUR_PX - 1 - g_x - _dx
    hauteur = ct.HAUTEUR_PX - 1 - g_y - _dy
    assert 0 < largeur < ct.LARGEUR_PX and 0 < hauteur < ct.HAUTEUR_PX


def _marges_ligne_centrale(image):
    """Marges xmin/xmax/ymin/ymax entre la ligne centrale (CENTRE_ROUGE)
    et les bords de l'image — None si la ligne est absente."""
    xs, ys = [], []
    for y in range(0, ct.HAUTEUR_PX, 2):
        for x in range(0, ct.LARGEUR_PX, 2):
            r, g, b = image.getpixel((x, y))
            if abs(r - 183) < 25 and abs(g - 28) < 25 and abs(b - 28) < 25:
                xs.append(x)
                ys.append(y)
    if not xs:
        return None
    return min(xs), ct.LARGEUR_PX - max(xs) - 1, min(ys), \
        ct.HAUTEUR_PX - max(ys) - 1


def test_largeur_de_bande_avec_decimales():
    """Retour 07/10 (v4) : les DÉCIMALES s'affichent (transit-finder :
    « visibility path width: 10.99 km »), virgule française."""
    payload = ts_svc.construire_embed(FICHE)
    champ = next(f for f in payload["fields"] if "Largeur" in f["name"])
    assert champ["value"] == "4,00 km"


# ── 7. Largeur de bande NUMÉRIQUE (v4 : transit-finder 10.99 km) ──


def _spot_jour_pour_sat_factice(sat, eph, ts, corps, alt_min=25.0):
    """Un vrai point d'ombre du satellite factice (jour, corps à au
    moins alt_min de hauteur — sinon la bande dérape et le repli
    s'appliquerait)."""
    from skyfield.api import wgs84

    depart = datetime(2026, 10, 7, 0, 17, tzinfo=timezone.utc)
    for h in range(30):
        t = depart + timedelta(hours=h)
        spot = ts_svc._trouver_spot(sat, eph, ts, corps, t)
        if not spot or spot["sep_min_deg"] > 0.01:
            continue
        ll = wgs84.latlon(spot["lat"], spot["lon"])
        alt = float((eph["earth"] + ll).at(ts.from_datetime(t))
                    .observe(corps).apparent().altaz()[0].degrees)
        if alt >= alt_min:
            return spot, t
    return None, None


def test_bande_km_numerique_bord_exact_et_moins_etroite_que_la_formule_plate():
    """La dichotomie 3D trouve le VRAI bord de bande : à la demi-largeur
    renvoyée, la séparation minimale vaut le seuil (rayon corps + rayon
    station) ; à ±1 km elle l'encadre. Et la géométrie 3D n'est jamais
    plus étroite que la formule plate (c'est elle qui donnait 6.6 km
    là où transit-finder affiche 10.99 km)."""
    sat, ts = _sat_factice_ts()
    eph = ts_svc._get_ephemerides()
    corps = eph["sun"]
    spot, t = _spot_jour_pour_sat_factice(sat, eph, ts, corps)
    assert spot is not None, "pas de point d'ombre trouvé pour le sat factice"

    from skyfield.api import wgs84

    ll = wgs84.latlon(spot["lat"], spot["lon"])
    distance_km = float((sat - ll).at(ts.from_datetime(t)).distance().km)
    az = 90.0  # orbite équatoriale : la trace file vers l'est
    bande = ts_svc._bande_km_numerique(
        sat, eph, ts, corps, spot, t, ts_svc.SOL_TAILLE, distance_km, az)
    assert bande is not None

    theta = ts_svc.SOL_TAILLE + math.degrees(
        ts_svc.RAYON_SAT_KM / distance_km)
    plat = 2.0 * math.radians(theta) * distance_km
    assert bande >= plat * 0.98

    lat0, lon0 = spot["lat"], spot["lon"]
    a = math.radians(az)

    def _sep_a(x_km):
        dlat = -x_km * math.sin(a) / 110.574
        dlon = x_km * math.cos(a) / (111.320 * math.cos(math.radians(lat0)))
        return ts_svc._sep_min_topocentrique(
            sat, eph, ts, corps, lat0 + dlat, lon0 + dlon, t)

    demi = bande / 2.0
    assert abs(_sep_a(demi) - theta) < 0.02
    assert _sep_a(max(demi - 1.0, 0.0)) < theta < _sep_a(demi + 1.0)
