"""
📈 SENTINELLE SPATIALE — Graphe d'évolution du Kp observé (6 h)

Une image PIL (comme les cartes de transit — PAS de matplotlib, une
dépendance de moins sur la VM), jointe aux alertes aurores :
  - bandes de niveau G1→G5 en fond (le code couleur NOAA, lisible
    immédiatement : où se situe le pic mesuré sans lire un chiffre)
  - courbe du Kp OBSERVÉ (grille 1-min SWPC) sur 6 h glissantes
  - marqueurs du pic de l'épisode en cours
Toute erreur renvoie None — l'alerte part sans image (jamais bloquant).
"""

import logging
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)


def _charger_pil():
    """Import paresseux de PIL. ↔ None si absent — patchable en test."""
    try:
        from PIL import Image, ImageDraw, ImageFont  # noqa: F401
    except ImportError:
        # Tenter avec le nom historique (vieilles versions Pillow)
        try:
            from PIL import Image  # type: ignore[misc]
            from PIL import ImageDraw  # type: ignore[misc]
            from PIL import ImageFont  # type: ignore[misc]
        except ImportError:
            return None
    return Image, ImageDraw, ImageFont

# Palette (fond sombre type console SWPC, distinct du fond Discord)
FOND = (24, 26, 32)
GRILLE = (52, 56, 66)
TEXTE = (228, 230, 235)
TEXTE_FAIBLE = (120, 124, 134)

# Bandes G : la couleur « veille météo » de chaque palier (approx du
# code couleur NOAA : G1 vert → G5 violet/rouge extrême)
BANDES_G = [
    (5, (64, 148, 84), "G1"),   # vert
    (6, (206, 158, 60), "G2"),  # jaune-orangé
    (7, (212, 96, 58), "G3"),   # orange-rouge
    (8, (188, 56, 56), "G4"),   # rouge
    (9, (150, 52, 128), "G5"),  # magenta
]

COURBE = (120, 200, 255)   # bleu clair : la trace du Kp mesuré
PIC = (255, 255, 255)

LARGEUR = 640               # embed Discord ~500px affiché : source nette
HAUTEUR = 300
MARGE_G = 60                # axe Y (labels Kp 0-9)
MARGE_D = 16
MARGE_H = 26                # titre
MARGE_B = 34                # axe X (heures)


def dessiner_graphe_kp(mesures_kp: list[dict], pic_kp: float | None = None,
                       fenetre_h: float = 6.0) -> bytes | None:
    """PNG du Kp observé sur les `fenetre_h` dernières heures.

    mesures_kp : [{time_tag: datetime UTC, kp: float}] (grille 1-min).
    pic_kp : si fourni, marqué (le pic de l'épisode en cours).
    """
    pil = _charger_pil()
    if pil is None:
        return None
    Image, ImageDraw, ImageFont = pil
    if not mesures_kp:
        return None

    now = datetime.now(timezone.utc)
    t0 = now - timedelta(hours=fenetre_h)
    points = [
        (m["time_tag"], float(m["kp"]))
        for m in mesures_kp
        if t0 <= m["time_tag"] <= now
    ]
    if len(points) < 12:  # moins de 12 min de données : graphe inutile
        return None

    img = Image.new("RGB", (LARGEUR, HAUTEUR), FOND)
    d = ImageDraw.Draw(img)
    _font, _font_petite = _fonts(ImageFont)

    x0, x1 = MARGE_G, LARGEUR - MARGE_D
    y0, y1 = MARGE_H + 14, HAUTEUR - MARGE_B  # zone du tracé

    def kp_vers_y(kp: float) -> float:
        # Échelle 0 → 9 (le Kp officiel s'arrête à 9 = G5)
        return y1 - (kp / 9.0) * (y1 - y0)

    def t_vers_x(t: datetime) -> float:
        frac = (t - t0).total_seconds() / (fenetre_h * 3600.0)
        return x0 + frac * (x1 - x0)

    # ── Bandes G en fond (rectangles translucides simulés : couleur
    #    sombre = mix du fond, PIL sans alpha sur mode RGB) ─────────
    bornes = [0.0] + [b[0] for b in BANDES_G] + [9.0] if not any(
        b[0] == 9.0 for b in BANDES_G
    ) else [0.0] + [b[0] for b in BANDES_G]
    for i, (seuil, couleur, label) in enumerate(BANDES_G):
        haut = kp_vers_y(9.0 if i == len(BANDES_G) - 1 else BANDES_G[i + 1][0])
        bas = kp_vers_y(seuil)
        sombre = tuple(int(c * 0.28) for c in couleur)  # teinte discrète
        d.rectangle([x0, haut, x1, bas], fill=sombre)
        d.text((x0 + 4, haut + 2), label, fill=couleur, font=_font_petite)

    # Ligne Kp 5 : le SEUIL d'alerte — marquée plus franchement
    y_kp5 = kp_vers_y(5.0)
    d.line([(x0, y_kp5), (x1, y_kp5)], fill=(206, 158, 60), width=2)

    # ── Grille + axe Y (Kp 0..9) ────────────────────────────────
    for kp in range(0, 10):
        y = kp_vers_y(kp)
        d.line([(x0, y), (x1, y)], fill=GRILLE, width=1)
        d.text((MARGE_G - 24, y - 7), str(kp), fill=TEXTE_FAIBLE, font=_font_petite)

    # ── Axe X (heures, toutes les heures) ───────────────────────
    minute_depart = t0.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    t_tick = minute_depart
    from sentinelle.core.skyfield_engine import PARIS

    while t_tick <= now:
        x = t_vers_x(t_tick)
        d.line([(x, y0), (x, y1)], fill=GRILLE, width=1)
        local = t_tick.astimezone(PARIS)
        d.text((x - 12, y1 + 6), f"{local.hour}h", fill=TEXTE_FAIBLE, font=_font_petite)
        t_tick += timedelta(hours=1)

    # ── Courbe du Kp mesuré ─────────────────────────────────────
    pts = [(t_vers_x(t), kp_vers_y(kp)) for t, kp in points]
    d.line(pts, fill=COURBE, width=3, joint="curve")

    # Point courant (dernier point) : petit rond plein
    d.ellipse([pts[-1][0] - 4, pts[-1][1] - 4, pts[-1][0] + 4, pts[-1][1] + 4],
              fill=COURBE)

    # ── Marqueur du pic (si fourni et dans la fenêtre) ──────────
    if pic_kp is not None:
        t_pic, _kp = max(points, key=lambda p: p[1])
        x_pic, y_pic = t_vers_x(t_pic), kp_vers_y(_kp)
        d.ellipse([x_pic - 6, y_pic - 6, x_pic + 6, y_pic + 6],
                  outline=PIC, width=3)
        label = f"pic {_kp:.1f}"
        d.text((min(x_pic + 8, x1 - 46), max(y_pic - 18, y0)), label,
               fill=PIC, font=_font_petite)

    # ── Titre ───────────────────────────────────────────────────
    d.text((MARGE_G, MARGE_H - 16),
           f"Kp OBSERVÉ — {fenetre_h:.0f} dernières heures (SWPC 1-min)",
           fill=TEXTE, font=_font)

    # ── Légende seuil (petit, en bas à droite) ──────────────────
    d.text((x1 - 170, y1 + 18), "— seuil d'alerte Kp 5",
           fill=(206, 158, 60), font=_font_petite)

    import io

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _fonts(font_module):
    """Deux polices : titre / labels. Repli bitmap si TTF absent."""
    import os

    chemins = [
        "C:/Windows/Fonts/consola.ttf",
        "C:/Windows/Fonts/arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    for chemin in chemins:
        try:
            if os.path.exists(chemin):
                return (
                    font_module.truetype(chemin, 16),
                    font_module.truetype(chemin, 12),
                )
        except OSError:
            continue
    return font_module.load_default(), font_module.load_default()
