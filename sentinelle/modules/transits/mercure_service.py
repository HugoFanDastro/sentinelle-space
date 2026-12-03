"""
🪐 SENTINELLE SPATIALE — Module TRANSITS PLANÉTAIRES (3.5 : Mercure)

Mercure devant le Soleil, calcul 100 % Skyfield (specs 4.7). Vénus
existe aussi dans ce module (identité, réfs MER/VEN) mais son prochain
transit est en 2117 : aucune alerte concrète attendue — le module est
prêt quand même.

Physique :
  - Scan grossier (pas 6 h) de la séparation apparente Soleil-Mercure
    vue du site principal sur 10 ans → contact si sep ≤ Soleil + Mercure
  - Affinage du groupe à 30 s : contacts (début/fin), minimum (miroir),
    durée totale (le transit de Mercure dure plusieurs heures)
  - Visibilité locale : hauteur du Soleil à l'instant du max pour
    les deux sites configurés (specs : règle des 50 km → on alerte
    seulement ce qui est calculé POUR nos deux points ; si le Soleil
    est sous l'horizon chez nous, pas de notification)

Paliers type éclipses (specs 506-507) : J-365 → J-30 → J-10 → J-7 →
J-1 → T-15min. Signal 📶📶📶 (calcul déterministe, comme les éclipses).
"""

import logging
from datetime import datetime, timedelta, timezone

import numpy as np

from sentinelle.core import database as db
from sentinelle.core.discord_sender import discord_sender
from sentinelle.core.embed_templates import mercure_embed
from sentinelle.core.ref_generator import ref_evenement
from sentinelle.core.sites import cle_principale, cle_secondaire, cles_lieux, nom_lieu
from sentinelle.core.skyfield_engine import (
    _get_ephemerides,
    _get_ts,
    get_lieu,
)
from sentinelle.utils.time_utils import JOURS_FR, MOIS_FR, vers_paris

logger = logging.getLogger(__name__)

# Les deux premiers sites déclarés dans config.yaml servent au calcul ; les
# fiches héritées portant la clé 'montpellier' restent lisibles ci-dessous.

SCAN_ANNEES = 10          # Mercure 2032 doit être capté dès maintenant
PAS_GROSSIER_H = 1        # grille de détection : 1 h — INDISPENSABLE car la
                          # fenêtre de transit ne dure que 3-6 h (à 6 h de
                          # pas, le transit 2032 passait ENTRE deux points !)
PAS_FIN_S = 30.0          # affinage des contacts (secondes)
SOL_TAILLE_DEG = 0.2665   # demi-diamètre apparent du Soleil
MER_TAILLE_DEG = 0.0047   # demi-diamètre apparent de Mercure (au périhélie)
SEUIL_SEP_DEG = SOL_TAILLE_DEG + MER_TAILLE_DEG
SUN_ALT_MIN_VISIBLE = 0.0  # Soleil au-dessus de l'horizon = visible (partiel)

# Paliers specs (type éclipses — calcul certain)
PALIERS_PLANETAIRE = [
    ("1an", timedelta(days=365)),
    ("30j", timedelta(days=30)),
    ("10j", timedelta(days=10)),
    ("7j", timedelta(days=7)),
    ("1j", timedelta(days=1)),
    ("T-15min", timedelta(minutes=15)),
]


def _sep_soleil_mercure(ts, t) -> float:
    """Séparation apparente (deg) Soleil-Mercure vue du site principal."""
    eph = _get_ephemerides()
    obs = eph["earth"] + get_lieu(cle_principale())
    p = obs.at(t)
    return float(p.observe(eph["sun"]).apparent().separation_from(
        p.observe(eph["mercury"]).apparent()
    ).degrees)


def detecter_transits_mercure(nb_annees: float = SCAN_ANNEES) -> list[dict]:
    """Les transits de Mercure visibles de nos positions dans la fenêtre.

    Piège subtil : une CONJONCTION SUPÉRIEURE (Mercure derrière le
    Soleil) minimise la séparation angulaire exactement comme un
    transit — sep ≈ 0° dans les deux cas. Le critère discriminant :
    Mercure doit être PLUS PROCHE que le Soleil (elle est devant).
    Vérifié le 07/05/2033 : sep 0.04° mais d≈1.4 UA = derrière → PAS
    un transit (le catalogue NASA liste 2032 puis 2039).
    """
    eph, ts = _get_ephemerides(), _get_ts()
    now = datetime.now(timezone.utc)
    t0 = ts.from_datetime(now)
    t1 = ts.tt_jd(t0.tt + 365.25 * nb_annees)

    nb_points = int((t1.tt - t0.tt) * 24 / PAS_GROSSIER_H) + 1
    grille = ts.tt_jd(np.linspace(t0.tt, t1.tt, nb_points))

    obs = eph["earth"] + get_lieu(cle_principale())
    p = obs.at(grille)
    p_mer = p.observe(eph["mercury"]).apparent()
    p_sol = p.observe(eph["sun"]).apparent()
    sep = p_sol.separation_from(p_mer).degrees
    alt_sol = p_sol.altaz()[0].degrees
    devant = p_mer.distance().au < p_sol.distance().au  # Mercure devant !

    contact = (sep <= SEUIL_SEP_DEG) & (alt_sol > -6.0) & devant  # + tolérance aube/crépuscule

    transits = []
    n = len(contact)
    i = 0
    while i < n:
        if not contact[i]:
            i += 1
            continue
        j = i
        while j + 1 < n and contact[j + 1]:
            j += 1
        # Affinage à 30 s autour du groupe
        t_grp = ts.tt_jd(np.linspace(grille[i].tt - PAS_GROSSIER_H / 24, grille[j].tt + PAS_GROSSIER_H / 24,
                                     int((grille[j].tt - grille[i].tt) * 86400 / PAS_FIN_S) + 40))
        p2 = obs.at(t_grp)
        p_mer2 = p2.observe(eph["mercury"]).apparent()
        p_sol2 = p2.observe(eph["sun"]).apparent()
        sep2 = p_sol2.separation_from(p_mer2).degrees
        devant2 = p_mer2.distance().au < p_sol2.distance().au
        ok2 = np.where((sep2 <= SEUIL_SEP_DEG) & devant2)[0]
        if len(ok2) >= 2:
            debut = t_grp[ok2[0]].utc_datetime().replace(tzinfo=timezone.utc)
            fin = t_grp[ok2[-1]].utc_datetime().replace(tzinfo=timezone.utc)
            imil = int(ok2.mean())
            pic = t_grp[imil].utc_datetime().replace(tzinfo=timezone.utc)
            transits.append({
                "pic_utc": pic.isoformat(),
                "debut_utc": debut.isoformat(),
                "fin_utc": fin.isoformat(),
                "duree_h": (fin - debut).total_seconds() / 3600.0,
                "sep_min_deg": float(sep2[ok2].min()),
            })
        i = j + 1
    return transits


def construire_fiche(transit: dict) -> dict:
    """Fiche enrichie : hauteur du Soleil au pic pour nos 2 villes."""
    eph, ts = _get_ephemerides(), _get_ts()
    pic = datetime.fromisoformat(transit["pic_utc"])
    t = ts.from_datetime(pic)
    hauteurs = {}
    for lieu_key in cles_lieux()[:2]:
        obs = eph["earth"] + get_lieu(lieu_key)
        alt = obs.at(t).observe(eph["sun"]).apparent().altaz()[0].degrees
        hauteurs[lieu_key] = round(float(alt), 1)

    # Visible = Soleil au-dessus de l'horizon chez nous au moment du pic
    visible = any(v > SUN_ALT_MIN_VISIBLE for v in hauteurs.values())
    return {
        **transit,
        "planete": "Mercure",
        "hauteurs_soleil": hauteurs,
        "visible_ici": visible,
        "ref_id": None,  # posé par le cycle
    }


# Catalogue NASA des transits de Mercure du siècle (référence figée) :
# le scan Skyfield DÉTECTE le nôtre, la table donne le CONTEXTE
# « précédent / suivant » et la rareté affichée.
TRANSITS_MERCURE_SIECLE = (
    (2003, 5, 7), (2006, 11, 8), (2016, 5, 9), (2019, 11, 11),
    (2032, 11, 13), (2039, 7, 7), (2049, 5, 7), (2052, 11, 10),
    (2062, 5, 10), (2065, 11, 11), (2078, 11, 7), (2085, 11, 15),
    (2095, 5, 8), (2098, 5, 10),
)


def _voisins_historiques(pic: datetime):
    """(transit précédent, transit suivant) du catalogue, None aux bouts."""
    # Comparaison par DATE (pas datetime) : l'entrée du catalogue du
    # jour même est L'ÉVÉNEMENT lui-même — ni précédent ni suivant.
    jour_pic = pic.date()
    precedents = [t for t in TRANSITS_MERCURE_SIECLE
                  if datetime(*t, tzinfo=timezone.utc).date() < jour_pic]
    suivants = [t for t in TRANSITS_MERCURE_SIECLE
                if datetime(*t, tzinfo=timezone.utc).date() > jour_pic]
    return (precedents[-1] if precedents else None,
            suivants[0] if suivants else None)


def _contexte_historique(pic: datetime) -> str:
    precedent, suivant = _voisins_historiques(pic)
    morceaux = []
    if precedent:
        morceaux.append(
            f"Précédent : {precedent[2]:02d}/{precedent[1]:02d}/{precedent[0]}")
    else:
        morceaux.append("Premier du siècle")
    if suivant:
        morceaux.append(
            f"suivant : {suivant[2]:02d}/{suivant[1]:02d}/{suivant[0]}")
    else:
        morceaux.append("aucun autre avant 2100")
    return " · ".join(morceaux)


def _compte_a_rebours(pic: datetime, now: datetime | None = None) -> str:
    """« 6 ans — J-2 229 » / « 1 mois — J-45 » / « J-3 » / « T-18 min »."""
    now = now or datetime.now(timezone.utc)
    delta = pic - now
    jours = delta.days
    if jours >= 365:
        ans = jours // 365
        mois = (jours % 365) // 30
        base = f"{ans} an{'s' if ans > 1 else ''}"
        if mois:
            base += f" et {mois} mois"
        return f"{base} — J-{jours:,}".replace(",", " ")
    if jours >= 60:
        return f"{jours // 30} mois — J-{jours}"
    if jours >= 1:
        return f"J-{jours} — prenez vos marques"
    total_s = max(int(delta.total_seconds()), 0)
    if total_s >= 3600:
        return f"T-{total_s // 3600} h — c'est en route"
    return f"T-{total_s // 60} min — regardez le Soleil (FILTRE !)"


def _date_pic_fr(pic: datetime) -> str:
    """« Vendredi 13 novembre 2032 » — la date seule pour le titre."""
    p = vers_paris(pic)
    return (f"{JOURS_FR[p.weekday()].capitalize()} {p.day} "
            f"{MOIS_FR[p.month - 1]} {p.year}")


def _duree_txt(fiche: dict) -> str:
    debut = datetime.fromisoformat(fiche["debut_utc"])
    fin = datetime.fromisoformat(fiche["fin_utc"])
    h = int(fiche["duree_h"])
    m = int(round((fiche["duree_h"] - h) * 60))
    if m == 60:
        h, m = h + 1, 0
    return (f"{h} h {m:02d} min (de {vers_paris(debut):%Hh%M} "
            f"à {vers_paris(fin):%Hh%M} heure de Paris)")


def _timestamp_palier(palier: str | None) -> str | None:
    """Horodatage SPECTACULAIRE par palier (retour 07/10)."""
    if not palier:
        return None
    return {
        "1an": "J-365 — l'événement du siècle entre dans la fenêtre",
        "30j": "J-30 — sortez les filtres solaires",
        "10j": "J-10 — la répétition générale commence",
        "7j": "J-7 — la semaine du siècle est là",
        "1j": "⚠️ C'EST DEMAIN — vérifiez votre filtre ND5 ce soir",
        "T-15min": "🚨 ÇA COMMENCE — Soleil sous filtre, MAINTENANT",
    }.get(palier, f"Rappel {palier}")


def _envoyer_avec_carte_mercure(fiche: dict, payload: dict):
    """Annonce Mercure AVEC la carte spectaculaire en grande image
    intégrée (comme #lancements et les transits de station). Repli
    propre : carte KO → embed seul, jamais bloquant."""
    import asyncio

    from sentinelle.core.carte_mercure import dessiner_carte_mercure

    png = dessiner_carte_mercure(fiche)
    if png:
        message_id = asyncio.run(discord_sender.send_embed_with_file(
            "transits", payload, png,
            nom_fichier="carte_mercure.png", subcategory="mercure",
        ))
        if message_id:
            return message_id
        logger.warning("Carte Mercure non envoyée — annonce sans image")
    return asyncio.run(
        discord_sender.send_embed("transits", payload, subcategory="mercure")
    )


def construire_embed(fiche: dict, palier: str | None = None) -> dict:
    """Embed SPECTACULAIRE dédié (retour 07/10 : « je veux être
    impressionné ») : gabarit or « ÉVÉNEMENT DU SIÈCLE », rareté,
    compte à rebours, contexte 2019→2032→2039, sécurité ND5 — et la
    carte du disque solaire en grande image intégrée (voir
    _envoyer_avec_carte_mercure)."""
    pic = datetime.fromisoformat(fiche["pic_utc"])

    principale = cle_principale()
    secondaire = cle_secondaire()
    h_m = fiche["hauteurs_soleil"].get(principale, fiche["hauteurs_soleil"].get("montpellier"))
    h_r = fiche["hauteurs_soleil"].get(secondaire) if secondaire else None
    visibilite = (
        f"Soleil à {h_m:.0f}° ({nom_lieu(principale)}) et "
        f"{h_r:.0f}° ({nom_lieu(secondaire)}) au maximum"
        if fiche["visible_ici"]
        else "Soleil sous l'horizon chez nous au maximum — non visible"
    )

    builder = mercure_embed(
        date=_date_pic_fr(pic),
        duree=_duree_txt(fiche),
        visibilite=visibilite,
        compte_a_rebours=_compte_a_rebours(pic),
        contexte_historique=_contexte_historique(pic),
        palier=palier,
        timestamp_text=_timestamp_palier(palier),
        ref_id=fiche.get("ref_id"),
    )
    return builder.to_dict()


def _paliers_depuis(pic: datetime) -> list[tuple[str, str]]:
    now = datetime.now(timezone.utc)
    return [
        (nom, (pic - delta).isoformat())
        for nom, delta in PALIERS_PLANETAIRE
        if pic - delta > now
    ]


def run_transits_mercure(dry_run: bool = False) -> int:
    """Cycle : détection (10 ans) → création silencieuse + paliers ; échéances."""
    actions = 0
    now = datetime.now(timezone.utc)

    for transit in detecter_transits_mercure():
        pic = datetime.fromisoformat(transit["pic_utc"])
        external_id = f"mercure-{pic:%Y%m%d}"
        if db.get_event_par_source("calcul", external_id):
            continue

        fiche = construire_fiche(transit)
        if not fiche["visible_ici"]:
            # Specs 4.7 : pas de fausse alerte — on note seulement en log
            logger.info("Transit Mercure %s non visible de nos positions — ignoré", external_id)
            continue

        if dry_run:
            logger.info(
                "[DRY-RUN] Transit MERCURE %s — %.1f h — sep min %.2f°",
                fiche["pic_utc"][:16], fiche["duree_h"], fiche["sep_min_deg"],
            )
            actions += 1
            continue

        # Ref clé primaire (retour 07/10) : heure incluse, format commun
        # ref_evenement — un transit Mercure n'a qu'un pic, mais au moins
        # la réf ne repose plus sur un cargo figé ("MER-MER"). Le préfixe
        # MER reste le sien (réfs historiques du siècle déjà envoyées).
        fiche["ref_id"] = ref_evenement("transits", pic, "MER", code="MER")
        event_id = db.creer_event(
            categorie="transits",
            titre=f"Transit de Mercure — {pic.strftime('%d/%m/%Y')}",
            sous_categorie="mercure",
            description=f"Durée {fiche['duree_h']:.1f} h — séparation min {fiche['sep_min_deg']:.2f}°",
            date_evenement=fiche["pic_utc"],
            statut="a_venir",
            donnees_brutes=fiche,
            source="calcul",
            external_id=external_id,
        )
        paliers = _paliers_depuis(pic)
        if paliers:
            db.creer_paliers_multiples(event_id, paliers)
        actions += 1
        logger.info(
            "Transit de Mercure enregistré : %s (%d palier(s))",
            fiche["pic_utc"][:10], len(paliers),
        )
        # Retour utilisateur 29/09 : "petit message discret dans les logs,
        # détection effectuée, en attente de J-xxx"
        from sentinelle.core.journal_silencieux import noter_mouvement_discret

        noter_mouvement_discret(
            "transits",
            f"Transit de MERCURE détecté — {pic.strftime('%d/%m/%Y')} "
            f"({fiche['duree_h']:.1f} h, visible chez nous) — "
            f"enregistré en base, {len(paliers)} rappel(s) programmé(s), "
            f"première alerte au palier {paliers[0][0] if paliers else 'J-365'}",
            "transits",
        )

    # Échéances atteintes (moteur partagé, source="calcul" = planétaire)
    for palier_row in db.get_paliers_a_envoyer(now.isoformat()):
        event = db.get_event(palier_row["event_id"])
        if not event or event["categorie"] != "transits" or event["source"] != "calcul":
            continue
        if event["statut"] != "a_venir":
            db.marquer_palier_envoye(palier_row["id"])
            continue
        fiche = event["donnees_brutes"]
        if isinstance(fiche, str):
            import json

            fiche = json.loads(fiche)
        payload = construire_embed(fiche, palier=palier_row["palier"])
        if dry_run:
            logger.info("[DRY-RUN] Palier %s — transit Mercure", palier_row["palier"])
            actions += 1
            continue
        import asyncio

        message_id = _envoyer_avec_carte_mercure(fiche, payload)
        if message_id:
            db.enregistrer_message_discord(
                event["id"], palier_row["palier"], message_id, "transits"
            )
            db.marquer_palier_envoye(palier_row["id"])
            actions += 1
            logger.info("Palier %s envoyé — transit Mercure", palier_row["palier"])

    # Journal silencieux : détections Mercure regroupées en un message #logs
    from sentinelle.core.journal_silencieux import flush

    flush("transits", dry_run=dry_run)

    # Réveils à l'échéance exacte (fix 02/10) — même catégorie BDD que les
    # stations (« transits ») : les paliers Mercure partent donc pile aussi.
    from sentinelle.core.scheduler import programmer_reveils_categorie

    programmer_reveils_categorie("transits", "transits")

    return actions
