"""
Sentinelle Spatiale · Tests GRAPHE Kp (retour 11/10)

Une image PIL jointe aux alertes aurores : bandes G1-G5, courbe du Kp
observé, seuil Kp5 marqué, pic annoté. Même philosophie que les cartes
de transit : toute erreur → None (l'alerte part sans image).
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from sentinelle.core import graphe_kp as gk


def _mesures(nb: int = 300, kp_fn=None, fin: datetime | None = None):
    """Grid 1-min typique : nb minutes avant `fin` (défaut : maintenant)."""
    fin = fin or datetime.now(timezone.utc)
    kp_fn = kp_fn or (lambda i: 2.0 + (i % 20) / 10.0)  # zigzag 2.0-3.9
    return [
        {"time_tag": fin - timedelta(minutes=nb - i), "kp": kp_fn(i)}
        for i in range(nb)
    ]


# ── Cas sains ────────────────────────────────────────────────────

def test_png_valide_avec_donnees():
    png = gk.dessiner_graphe_kp(_mesures(), pic_kp=3.7)
    assert isinstance(png, bytes) and png[:8] == b"\x89PNG\r\n\x1a\n"


def test_courbe_et_bandes_presents():
    """Validation PIXEL : la courbe bleue et la bande verte G1 sont dessinées."""
    from PIL import Image
    import io

    png = gk.dessiner_graphe_kp(_mesures(kp_fn=lambda i: 3.0 + i / 300.0))
    img = Image.open(io.BytesIO(png)).convert("RGB")
    w, h = img.size
    px = img.load()
    bleus = sum(1 for y in range(h) for x in range(0, w, 2)
                if (lambda c: c[2] > 200 and c[1] > 150 and c[0] < 180)(px[x, y]))
    verts = sum(1 for y in range(h) for x in range(0, w, 5)
                if (lambda c: c[1] > 25 and c[1] > c[0] + 5 and c[1] > c[2] + 5)(px[x, y]))
    assert bleus > 100  # la trace du Kp
    assert verts > 300  # les bandes G en fond


def test_seuil_kp5_marque():
    """La ligne du seuil d'alerte (Kp 5) doit être visible (orangée)."""
    from PIL import Image
    import io

    png = gk.dessiner_graphe_kp(_mesures())
    img = Image.open(io.BytesIO(png)).convert("RGB")
    w, h = img.size
    px = img.load()
    oranges = sum(1 for y in range(h) for x in range(0, w, 3)
                  if (lambda c: c[0] > 170 and 120 < c[1] < 190 and c[2] < 110)(px[x, y]))
    assert oranges > 100


def test_marqueur_pic():
    """Le pic est annoté (cercle blanc autour du max)."""
    from PIL import Image
    import io

    png = gk.dessiner_graphe_kp(_mesures(kp_fn=lambda i: 5.0 if i == 150 else 2.5),
                                pic_kp=5.0)
    img = Image.open(io.BytesIO(png)).convert("RGB")
    px = img.load()
    blancs = sum(1 for y in range(img.size[1]) for x in range(img.size[0])
                 if px[x, y] == (255, 255, 255))
    assert blancs > 10  # l'anneau du pic


# ── Cas dégradés (jamais bloquant) ──────────────────────────────

def test_donnees_maigres_none():
    """< 12 min de données : inutile → None."""
    assert gk.dessiner_graphe_kp(_mesures(5)) is None


def test_donnees_vides_none():
    assert gk.dessiner_graphe_kp([]) is None


def test_fenetre_hors_donnees_none():
    """Toutes les mesures vieilles de 24 h : rien dans la fenêtre 6h → None."""
    vieilles = [
        {"time_tag": datetime.now(timezone.utc) - timedelta(hours=24, minutes=i),
         "kp": 2.0}
        for i in range(60)
    ]
    assert gk.dessiner_graphe_kp(vieilles) is None


def test_pil_absent_none(monkeypatch):
    """PIL manquant → None (le graphe ne doit JAMAIS bloquer une alerte)."""
    # Patch ciblé : l'import de PIL est isolé dans _charger_pil(),
    # fonction « interne » testable — pas de mock global de __import__.
    monkeypatch.setattr(gk, "_charger_pil", lambda: None)
    assert gk.dessiner_graphe_kp(_mesures()) is None


def test_crash_rendu_none():
    """Un crash PIL interne → None (trap catch dans _graphe_kp_png du service)."""
    with patch.object(gk, "dessiner_graphe_kp", side_effect=RuntimeError("boom")):
        from sentinelle.modules.aurores import aurores_service as asv

        assert asv._graphe_kp_png(_mesures()) is None


# ── Intégration service ─────────────────────────────────────────

def test_service_graphe_png_passe():
    from sentinelle.modules.aurores import aurores_service as asv

    png = asv._graphe_kp_png(_mesures(), pic_kp=3.0)
    assert isinstance(png, bytes)


def test_service_envoyer_avec_graphe_repli():
    """Si l'envoi multipart échoue → repli sur l'embed seul (le message part)."""
    from sentinelle.modules.aurores import aurores_service as asv

    with (
        patch.object(asv.discord_sender, "send_embed_with_file", return_value=None),
        patch.object(asv.discord_sender, "send_embed", return_value="555") as mock_seul,
        patch.object(asv.db, "enregistrer_message_discord"),
    ):
        assert asv._envoyer({"title": "t"}, 1, graphe_png=b"PNG") == True  # noqa: E712
    mock_seul.assert_called_once()
