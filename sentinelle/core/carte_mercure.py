"""
☄️ SENTINELLE SPATIALE — Carte SPECTACULAIRE du transit de Mercure

Retour utilisateur 07/10 : « le jour où un transit mercurien arrive
(rarissime), la notif soit spectaculaire — je veux être impressionné ».
On ne réutilise PAS la carte OSM des transits de station (la bande d'un
transit planétaire couvre tout l'hémisphère jour) : on dessine le
SPECTACLE lui-même —

  - disque solaire en dégradé (assombrissement centre-bord) + halo doux
    sur un champ d'étoiles déterministe ;
  - VRAIE trajectoire de Mercure : différence des directions
    topocentriques Mercure/Soleil (Skyfield) projetée sur le plan du
    disque — nord en haut, est à GAUCHE (convention des images
    solaires) ;
  - contacts C1→C4 horodatés (heure de Paris) + instant du maximum ;
  - point noir de Mercure à l'ÉCHELLE RÉELLE (~4 px) + LOUPE ×10 pour
    voir le ballet de près ;
  - bande de sécurité : jamais sans filtre ND5.

100 % PIL + Skyfield, ZÉRO requête réseau : déterministe, testable,
jamais bloquant (échec → None → l'embed part sans image).
"""

import logging
import math
import random
from datetime import datetime

logger = logging.getLogger(__name__)

LARGEUR_PX = 1000
HAUTEUR_PX = 640
CENTRE_X = 500
CENTRE_Y = 330
RAYON_PX = 232

# Demi-diamètres apparents (deg) — répliqués de mercure_service pour
# éviter la dépendance croisée (le service importe la carte, pas l'inverse).
SOL_TAILLE_DEG = 0.2665
MER_TAILLE_DEG = 0.0047

FOND = (11, 9, 26)
OR = (255, 196, 60)
OR_CLAIR = (255, 238, 170)
OR_SOMBRE = (232, 128, 18)
ENCRE = (26, 20, 8)
TEXTURE = (255, 244, 214)


def _police(taille: int):
    """DejaVu (VM Linux) avec replis Windows/tests — jamais bloquant."""
    from PIL import ImageFont

    for chemin in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "C:/Windows/Fonts/segoeuib.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
    ):
        try:
            return ImageFont.truetype(chemin, taille)
        except OSError:
            continue
    return ImageFont.load_default()


def _trajectoire(fiche: dict):
    """Vraie trajectoire de Mercure sur le disque (nord en haut, est à
    gauche) : offsets topocentriques projetés sur le plan ⊥ à la visée.
    Retourne (xs, ys, sep_deg, instants)."""
    import numpy as np

    from sentinelle.core.skyfield_engine import _get_ephemerides, _get_ts, get_lieu
    from sentinelle.core.sites import cle_principale

    eph, ts = _get_ephemerides(), _get_ts()
    debut = datetime.fromisoformat(fiche["debut_utc"])
    fin = datetime.fromisoformat(fiche["fin_utc"])
    n = 240
    instants = [debut + (fin - debut) * k / (n - 1) for k in range(n)]
    t_g = ts.from_datetimes(instants)
    p = (eph["earth"] + get_lieu(cle_principale())).at(t_g)
    v_sol = p.observe(eph["sun"]).apparent().xyz.au
    v_mer = p.observe(eph["mercury"]).apparent().xyz.au
    u_sol = v_sol / np.linalg.norm(v_sol, axis=0)
    u_mer = v_mer / np.linalg.norm(v_mer, axis=0)

    # base du disque : « est » céleste (⊥ visée, ⊥ pôle) et « nord » céleste
    pole = np.array([0.0, 0.0, 1.0])
    e_est = np.cross(pole[None, :], u_sol.T).T
    e_est = e_est / np.linalg.norm(e_est, axis=0)
    e_nord = np.cross(u_sol.T, e_est.T).T

    delta = u_mer - u_sol
    delta_perp = delta - np.sum(delta * u_sol, axis=0) * u_sol
    dx_deg = np.degrees(np.sum(delta_perp * e_est, axis=0))
    dy_deg = np.degrees(np.sum(delta_perp * e_nord, axis=0))
    sep_deg = np.hypot(dx_deg, dy_deg)

    echelle = RAYON_PX / SOL_TAILLE_DEG  # px par degré
    xs = CENTRE_X - dx_deg * echelle     # est à GAUCHE
    ys = CENTRE_Y - dy_deg * echelle     # nord en HAUT
    return xs, ys, sep_deg, instants


def dessiner_carte_mercure(fiche: dict) -> bytes | None:
    """La carte du spectacle. Toute erreur → None (jamais bloquant)."""
    try:
        import io

        import numpy as np
        from PIL import Image, ImageDraw, ImageFilter

        from sentinelle.utils.time_utils import JOURS_FR, MOIS_FR, vers_paris

        xs, ys, sep_deg, instants = _trajectoire(fiche)
        pic = datetime.fromisoformat(fiche["pic_utc"])
        p_paris = vers_paris(pic)
        date_txt = (
            f"{JOURS_FR[p_paris.weekday()].capitalize()} {p_paris.day} "
            f"{MOIS_FR[p_paris.month - 1]} {p_paris.year}"
        )

        # ── fond étoilé (déterministe) ────────────────────────────────
        base = Image.new("RGB", (LARGEUR_PX, HAUTEUR_PX), FOND)
        d = ImageDraw.Draw(base)
        rng = random.Random(20321113)
        for _ in range(160):
            x = rng.uniform(4, LARGEUR_PX - 4)
            y = rng.uniform(4, HAUTEUR_PX - 4)
            if math.hypot(x - CENTRE_X, y - CENTRE_Y) < RAYON_PX + 46:
                continue
            l = rng.randint(60, 220)
            r = 1 if rng.random() < 0.86 else 2
            d.ellipse([x - r, y - r, x + r, y + r],
                      fill=(l, l, min(255, l + 26)))

        # ── halo doux (calque flou alpha-composé) ─────────────────────
        calque = Image.new("RGBA", (LARGEUR_PX, HAUTEUR_PX), (0, 0, 0, 0))
        dc = ImageDraw.Draw(calque)
        for k in range(30, 0, -2):
            alpha = int(16 + 64 * (1 - k / 30.0))
            dc.ellipse(
                [CENTRE_X - RAYON_PX - k * 2, CENTRE_Y - RAYON_PX - k * 2,
                 CENTRE_X + RAYON_PX + k * 2, CENTRE_Y + RAYON_PX + k * 2],
                fill=OR_SOMBRE + (alpha,),
            )
        calque = calque.filter(ImageFilter.GaussianBlur(9))
        image = Image.alpha_composite(base.convert("RGBA"), calque)
        d = ImageDraw.Draw(image)

        # ── disque solaire : dégradé centre → bord ────────────────────
        for r in range(RAYON_PX, 0, -3):
            t = r / RAYON_PX
            col = tuple(
                int(OR_CLAIR[i] + (OR_SOMBRE[i] - OR_CLAIR[i]) * (t ** 0.85))
                for i in range(3)
            )
            d.ellipse([CENTRE_X - r, CENTRE_Y - r, CENTRE_X + r, CENTRE_Y + r],
                      fill=col)

        # ── vraie trajectoire ─────────────────────────────────────────
        d.line(list(zip(xs, ys)), fill=ENCRE + (210,), width=3)

        police_petite = _police(15)

        def _h(instant):
            return f"{vers_paris(instant):%Hh%M}"

        def _radial(x, y):
            ddx, ddy = x - CENTRE_X, y - CENTRE_Y
            n = math.hypot(ddx, ddy) or 1.0
            return x + 34 * ddx / n, y + 34 * ddy / n

        # ── contacts C1→C4 + maximum ──────────────────────────────────
        imin = int(np.argmin(sep_deg))
        dans = np.where(sep_deg <= SOL_TAILLE_DEG - MER_TAILLE_DEG)[0]
        contacts = [("C1", 0), ("C4", len(xs) - 1)]
        if len(dans) >= 2:
            contacts += [("C2", int(dans[0])), ("C3", int(dans[-1]))]
        for nom, idx in contacts:
            x, y = float(xs[idx]), float(ys[idx])
            lx, ly = _radial(x, y)
            d.ellipse([x - 5, y - 5, x + 5, y + 5],
                      outline=TEXTURE + (255,), width=2)
            d.text((lx, ly), f"{nom} {_h(instants[idx])}",
                   fill=TEXTURE + (255,), font=police_petite, anchor="mm",
                   stroke_width=2, stroke_fill=(0, 0, 0, 170))

        # ── Mercure à l'ÉCHELLE RÉELLE (~4 px) + étiquettes ───────────
        r_mer_px = max(3.0, MER_TAILLE_DEG / SOL_TAILLE_DEG * RAYON_PX)
        x_m, y_m = float(xs[imin]), float(ys[imin])
        d.ellipse([x_m - r_mer_px, y_m - r_mer_px,
                   x_m + r_mer_px, y_m + r_mer_px], fill=(14, 13, 18))
        d.line([(x_m + r_mer_px + 2, y_m - 2), (x_m + 16, y_m - 26)],
               fill=ENCRE + (220,), width=2)
        d.text((x_m + 20, y_m - 30), "MERCURE — taille réelle",
               fill=ENCRE + (255,), font=police_petite)
        d.text((x_m + 20, y_m + 14), f"max {_h(instants[imin])}",
               fill=ENCRE + (255,), font=police_petite)

        # ── LOUPE ×10 : le point noir de près ─────────────────────────
        # (la zone du maximum est toujours bien DANS le disque —
        # sep_min < R_sol − R_mer pour un transit complet — donc le
        # remplissage or du cadre loupe est garanti juste)
        LCX, LCY, LR, ZOOM = 828, 462, 96, 10.0
        d.ellipse([LCX - LR - 3, LCY - LR - 3, LCX + LR + 3, LCY + LR + 3],
                  fill=FOND + (255,))
        d.ellipse([LCX - LR, LCY - LR, LCX + LR, LCY + LR],
                  fill=OR_CLAIR + (255,))
        pts_loupe = []
        for k in range(len(xs)):
            lx = LCX - (float(xs[k]) - x_m) * ZOOM
            ly = LCY - (float(ys[k]) - y_m) * ZOOM
            if math.hypot(lx - LCX, ly - LCY) <= LR - 4:
                pts_loupe.append((lx, ly))
        if len(pts_loupe) >= 2:
            d.line(pts_loupe, fill=ENCRE + (220,), width=3)
        d.ellipse([LCX - r_mer_px * ZOOM, LCY - r_mer_px * ZOOM,
                   LCX + r_mer_px * ZOOM, LCY + r_mer_px * ZOOM],
                  fill=(14, 13, 18))
        d.ellipse([LCX - LR, LCY - LR, LCX + LR, LCY + LR],
                  outline=OR + (255,), width=4)
        d.text((LCX, LCY + LR + 16), "LOUPE ×10", fill=TEXTURE + (255,),
               font=police_petite, anchor="mm")

        # ── habillage : titre, rareté, sécurité, cadre ────────────────
        d.text((24, 14), f"TRANSIT DE MERCURE — {date_txt.upper()}",
               fill=TEXTURE + (255,), font=_police(28))
        from sentinelle.modules.transits.mercure_service import (
            TRANSITS_MERCURE_SIECLE,
            _voisins_historiques,
        )

        precedent, suivant = _voisins_historiques(pic)
        ctxt = f"≈ {len(TRANSITS_MERCURE_SIECLE)} PAR SIÈCLE"
        if precedent:
            ctxt += f" · PRÉCÉDENT {precedent[2]:02d}/{precedent[1]:02d}/{precedent[0]}"
        if suivant:
            ctxt += f" · SUIVANT {suivant[2]:02d}/{suivant[1]:02d}/{suivant[0]}"
        d.text((24, 50), ctxt, fill=OR + (255,), font=police_petite)

        d.rectangle([0, HAUTEUR_PX - 52, LARGEUR_PX, HAUTEUR_PX],
                    fill=(0, 0, 0, 190))
        d.text((20, HAUTEUR_PX - 38),
               "JAMAIS sans filtre solaire CERTIFIÉ ND5 — projection solaire conseillée",
               fill=(255, 214, 120), font=police_petite)
        duree_h = float(fiche.get("duree_h") or 0.0)
        hh, mm = int(duree_h), int(round((duree_h - int(duree_h)) * 60))
        if mm == 60:
            hh, mm = hh + 1, 0
        d.text((LARGEUR_PX - 20, HAUTEUR_PX - 38),
               f"Durée : {hh} h {mm:02d} min — {_h(instants[0])} → {_h(instants[-1])}",
               fill=(255, 214, 120), font=police_petite, anchor="ra")

        d.rectangle([0, 0, LARGEUR_PX - 1, HAUTEUR_PX - 1],
                    outline=OR + (255,), width=2)

        buf = io.BytesIO()
        image.convert("RGB").save(buf, "PNG", optimize=True)
        return buf.getvalue()
    except Exception:
        logger.exception("Carte Mercure impossible (non bloquant)")
        return None
