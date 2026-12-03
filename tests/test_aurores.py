"""
Sentinelle Spatiale · Tests module AURORES (2.4)
Réseau mocké : aucun test ne frappe NOAA ni Discord.
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

from sentinelle.modules.aurores.aurores_service import (
    detecter_tempete,
    pic_eruption_courant,
    gerer_eruption,
    coincident,
    gerer_episode,
    _niveau_g,
    _niveau_g_int,
    _situation_globale,
    _ovation_txt,
    fetch_ovation,
    construire_embed_tempete,
    construire_embed_episode,
    construire_embed_cloture,
    construire_embed_eruption,
    SEUIL_CLASSE_X,
    SEUIL_CLASSE_M,
    SEUIL_PLANCHER,
    CLASSE_C_W_M2,
    KP_SEUIL_OBSERVE,
)


NOW = datetime.now(timezone.utc)


def _kp(t, kp):
    return {"time_tag": t, "kp": kp}


# ── Détection tempête (Kp ≥ 7) ───────────────────────────────────

def test_pas_de_tempete_sous_le_seuil():
    entries = [_kp(NOW + timedelta(hours=3 * i), 4.3) for i in range(5)]
    assert detecter_tempete(entries) is None


def test_tempete_detectee_pic():
    entries = [
        _kp(NOW + timedelta(hours=3), 6.3),
        _kp(NOW + timedelta(hours=6), 7.33),
        _kp(NOW + timedelta(hours=9), 8.2),   # pic
        _kp(NOW + timedelta(hours=12), 7.1),
    ]
    t = detecter_tempete(entries)
    assert t is not None
    assert t["pic_kp"] == 8.2
    assert t["debut"] == NOW + timedelta(hours=6)   # premier bucket ≥ 7
    assert t["cle"] == f"kp-{(NOW + timedelta(hours=6)).strftime('%Y%m%dT%H%M')}"


def test_anti_spam_meme_episode_meme_cle():
    """Plusieurs buckets consécutifs ≥ 7 = UNE tempête = UNE alerte (4.9)."""
    entree1 = [_kp(NOW + timedelta(hours=6), 7.1), _kp(NOW + timedelta(hours=9), 7.4)]
    entree2 = [_kp(NOW + timedelta(hours=6), 7.1), _kp(NOW + timedelta(hours=9), 7.9)]
    assert detecter_tempete(entree1)["cle"] == detecter_tempete(entree2)["cle"]
    # ... mais un NOUVEL épisode (autre jour) a une autre clé
    entree3 = [_kp(NOW + timedelta(days=2, hours=6), 7.2)]
    assert detecter_tempete(entree3)["cle"] != detecter_tempete(entree1)["cle"]


# ── Éruptions classe X ───────────────────────────────────────────

def test_pas_d_alerte_sous_plancher():
    """Sous le PLANCHER D'ALERTE — C5 depuis la demande 05/11 (retour
    utilisateur : le fond C actif au-dessus de C1 spamait #aurores
    nuit 04→05/11, et SpaceWeatherLive ne référence même pas ces
    éruptions C1-C4) — le pic de fenêtre est None : jamais mémorisé
    ni alerté. Une C4.3 (4.3e-6, réelle le 03/10 23h45 Paris) est
    désormais SILENCIEUSE ; à la frontière exacte C5.0, elle passe.
    Les définitions NOAA des classes restent INTACTES (étiquettes) :"""
    assert pic_eruption_courant([_xm(NOW, 4.3e-6)]) is None   # C4.3 : sous plancher
    e5 = pic_eruption_courant([_xm(NOW, 5e-6)])               # frontière C5.0
    assert e5 is not None and e5["classe"] == "C5.0"
    assert SEUIL_PLANCHER == 5e-6
    assert SEUIL_CLASSE_M == 1e-5 and CLASSE_C_W_M2 == 1e-6 and SEUIL_CLASSE_X == 1e-4


def _xm(t, flux):
    """Mesure X-ray GOES minimaliste (time_tag aware + flux)."""
    return {"time_tag": t, "flux": flux}


def test_pic_fenetre_couple_classe_et_cle():
    """Le pic de fenêtre est TOUJOURS qualifié par sa classe NOAA
    (M6.2 ici) et porte la clé-minute du pic : l'anti-doublon des
    éruptions reste inchangé (détection 10/10, demande 03/11).
    (Contrat 04/11 : remplace test_eruption_m5_detectee — la décision
    d'alerter appartient à la machine à états gerer_eruption.)"""
    pic = NOW + timedelta(minutes=5)
    mesures = [_xm(NOW, 2e-5), _xm(pic, 6.2e-5)]  # M6.2
    e = pic_eruption_courant(mesures)
    assert e is not None
    assert e["classe"] == "M6.2"
    assert e["cle"] == f"x-{pic.strftime('%Y%m%dT%H%M')}"


def test_pic_fenetre_m_basse_et_c_haute():
    """Une M1.2 et une C7.4 (au-dessus du plancher C5, demande 05/11)
    sont identifiables par leur classe — l'étiquette C reste calculée
    sur la définition NOAA (diviseur 1e-6) même quand une autre C
    basse (C4.3) est silencieuse."""
    e_m = pic_eruption_courant([_xm(NOW, 1.2e-5)])   # M1.2
    assert e_m is not None and e_m["classe"] == "M1.2"
    e_c = pic_eruption_courant([_xm(NOW, 7.4e-6)])   # C7.4 ≥ plancher
    assert e_c is not None and e_c["classe"] == "C7.4"


def test_pic_fenetre_classe_x():
    """(Ancien test_eruption_x_detectee, contrat 04/11.)"""
    e = pic_eruption_courant(
        [_xm(NOW, 3e-5), _xm(NOW + timedelta(minutes=12), 2.4e-4)]
    )
    assert e is not None and e["classe"] == "X2.4"




# ── Machine à états ÉRUPTIONS : UNE alerte, à la fin, au max ─────

def test_fenetre_vide_aucune_decision(fake_db, monkeypatch):
    """GOES KO (fenêtre vide) : gerer_eruption ne décide RIEN — on ne
    clôture JAMAIS une éruption faute de données ; l'état d'une
    éruption en cours est conservé tel quel."""
    from sentinelle.modules.aurores import aurores_service as asv

    monkeypatch.setattr(asv, "_envoyer", lambda p, eid, graphe_png=None: True)
    gerer_eruption([_xm(NOW, 6e-6)], NOW)          # éruption en cours (C6.0)
    etat_avant = fake_db.charger_state("swpc_eruption")["donnees_etat"]
    assert etat_avant["pic"]["flux"] == 6e-6

    assert gerer_eruption([], NOW) == 0            # fenêtre vide
    etat_apres = fake_db.charger_state("swpc_eruption")["donnees_etat"]
    assert etat_apres["pic"]["flux"] == 6e-6       # conservé


def test_une_seule_alerte_sur_une_eruption_longue(fake_db, monkeypatch):
    """LE scénario anti-spam demandé 04/11 (spam réel 03/11 dans
    #aurores) : pendant une éruption le flux GOES reste au-dessus du
    plancher (C5 depuis le 05/11). Contrat du 19/11 : AUCUN message
    pendant la montée ; dès que deux mesures montrent une descente
    nette sous 80 % du pic, UNE seule alerte part avec la classe du
    maximum. Le verrou d'épisode empêche tout second message, même si
    le flux remonte ensuite."""
    from sentinelle.modules.aurores import aurores_service as asv

    envois = []
    monkeypatch.setattr(
        asv, "_envoyer",
        lambda p, eid, graphe_png=None: envois.append(p) or True,
    )

    t0 = NOW
    # Cycle 1 : pic C6.3 → aucun message pendant la montée.
    assert gerer_eruption([_xm(t0, 6.3e-6)], t0) == 0
    assert envois == []
    # Cycle 2 : pic monte à C9.1 → toujours rien.
    assert gerer_eruption([_xm(t0 + timedelta(minutes=20), 9.1e-6)],
                          t0 + timedelta(minutes=20)) == 0
    # Cycle 3 : pic monte à M1.4 → l'éruption continue, toujours rien.
    assert gerer_eruption([_xm(t0 + timedelta(minutes=45), 1.4e-5)],
                          t0 + timedelta(minutes=45)) == 0
    assert envois == []

    # Descente encore au-dessus de C5 : deux mesures sous 80 % du pic.
    t_d1 = t0 + timedelta(minutes=52)
    t_d2 = t0 + timedelta(minutes=62)
    assert gerer_eruption([_xm(t_d1, 8.0e-6), _xm(t_d2, 7.5e-6)], t_d2) == 1
    assert len(envois) == 1
    assert "M1.4" in envois[0]["title"]
    assert "MAXIMUM ATTEINT" in envois[0]["title"]
    cle_pic_max = f"x-{(t0 + timedelta(minutes=45)).strftime('%Y%m%dT%H%M')}"
    assert fake_db.get_event_par_source("swpc", cle_pic_max) is not None

    # Le verrou tient : même une remontée locale ne crée pas de doublon.
    assert gerer_eruption([_xm(t_d2 + timedelta(minutes=2), 8.5e-6)],
                          t_d2 + timedelta(minutes=2)) == 0
    assert len(envois) == 1

    # Fin sous C5 : l'état est vidé, sans nouvelle alerte.
    assert gerer_eruption([_xm(t_d2 + timedelta(minutes=4), 2.0e-6)],
                          t_d2 + timedelta(minutes=4)) == 0
    assert not (fake_db.charger_state("swpc_eruption") or {}).get("donnees_etat")
    assert len(envois) == 1


def test_une_seule_mesure_basse_ne_confirme_pas_le_maximum(fake_db, monkeypatch):
    """Une seule mesure plus basse ne prouve pas que le maximum est
    atteint : il faut deux mesures consécutives sous 80 % du pic."""
    from sentinelle.modules.aurores import aurores_service as asv

    envois = []
    monkeypatch.setattr(
        asv, "_envoyer",
        lambda p, eid, graphe_png=None: envois.append(p) or True,
    )

    t0 = NOW
    assert gerer_eruption([_xm(t0, 1.2e-5)], t0) == 0
    t1 = t0 + timedelta(minutes=10)
    assert gerer_eruption([_xm(t1, 8.0e-6)], t1) == 0
    assert envois == []

    # Deuxième mesure basse : la descente est maintenant confirmée.
    t2 = t0 + timedelta(minutes=20)
    assert gerer_eruption([_xm(t1, 8.0e-6), _xm(t2, 7.8e-6)], t2) == 1
    assert len(envois) == 1
    assert "M1.2" in envois[0]["title"]


def test_fenetre_tronquee_ne_fabrique_pas_un_faux_pic(fake_db, monkeypatch):
    """Retour réel 07/11 : GOES a servi une fenêtre commençant en pleine
    retombée du M1.3 (pic 12:43 UTC). Son maximum, C6.8 à 12:48, a été
    annoncé à 15:20 comme une éruption distincte — SpaceWeatherLive ne
    montre qu'un seul pic. Un maximum AU BORD de la fenêtre n'est pas
    prouvé : mieux vaut manquer une alerte que d'en inventer une."""
    from sentinelle.modules.aurores import aurores_service as asv

    envois = []
    monkeypatch.setattr(
        asv, "_envoyer",
        lambda p, eid, graphe_png=None: envois.append(p) or True,
    )

    pic = datetime(2026, 11, 7, 12, 43, tzinfo=timezone.utc)
    fenetre_tronquee = [
        _xm(pic + timedelta(minutes=5), 6.85e-6),   # C6.8 : retombée
        _xm(pic + timedelta(minutes=10), 2.50e-6),
        _xm(pic + timedelta(minutes=20), 1.60e-6),
    ]
    fin = pic + timedelta(minutes=20)

    assert gerer_eruption(fenetre_tronquee, fin) == 0
    assert envois == []
    etat = fake_db.charger_state("swpc_eruption")
    assert not (etat or {}).get("donnees_etat")


def test_le_vrai_pic_reste_livre_quand_la_montee_est_visible(fake_db, monkeypatch):
    """Le garde-fou du 07/11 ne doit pas rendre le module muet : avec la
    montée réelle (fond C puis M1.3), le pic reste un maximum prouvé et
    l'alerte part normalement."""
    from sentinelle.modules.aurores import aurores_service as asv

    envois = []
    monkeypatch.setattr(
        asv, "_envoyer",
        lambda p, eid, graphe_png=None: envois.append(p) or True,
    )

    pic = datetime(2026, 11, 7, 12, 43, tzinfo=timezone.utc)
    fenetre = [
        _xm(pic - timedelta(minutes=50), 8.1e-7),
        _xm(pic - timedelta(minutes=10), 8.0e-6),
        _xm(pic, 1.292e-5),                        # M1.3
        _xm(pic + timedelta(minutes=5), 6.85e-6),
        _xm(pic + timedelta(minutes=15), 2.50e-6),
    ]
    fin = pic + timedelta(minutes=15)

    assert gerer_eruption(fenetre, fin) == 1
    assert "M1.3" in envois[0]["title"]


def test_aucune_alerte_avant_le_maximum(fake_db, monkeypatch):
    """Demande 19/11 : pas de message de DÉBUT, pas d'édition. Le module
    reste muet pendant toute la montée, puis envoie UNE alerte quand la
    descente est visible ; l'event final porte la clé du pic, pas un
    suffixe `-debut`."""
    from sentinelle.modules.aurores import aurores_service as asv

    envois = []
    monkeypatch.setattr(
        asv, "_envoyer",
        lambda p, eid, graphe_png=None: envois.append(p) or True,
    )

    t0 = NOW
    assert gerer_eruption([_xm(t0, 6.3e-6)], t0) == 0
    assert envois == []

    # Nouveau sommet : toujours aucun message avant la descente.
    t_pic = t0 + timedelta(minutes=20)
    assert gerer_eruption([_xm(t_pic, 9.1e-6)], t_pic) == 0
    assert envois == []

    # Descente nette, encore au-dessus du plancher C5.
    t_d1 = t0 + timedelta(minutes=38)
    t_d2 = t0 + timedelta(minutes=40)
    assert gerer_eruption([_xm(t_d1, 7.0e-6), _xm(t_d2, 6.8e-6)], t_d2) == 1
    assert len(envois) == 1
    assert "C9.1" in envois[0]["title"]
    assert "MAXIMUM ATTEINT" in envois[0]["title"]
    horodatage = [f for f in envois[0]["fields"]
                  if f["name"] == "🕐 Horodatage"][0]
    assert "Pic mesuré à" in horodatage["value"]

    # Aucun event de début, et l'event final est bien tracé.
    cle_debut = f"x-{t0.strftime('%Y%m%dT%H%M')}-debut"
    cle_fin = f"x-{t_pic.strftime('%Y%m%dT%H%M')}"
    assert fake_db.get_event_par_source("swpc", cle_debut) is None
    assert fake_db.get_event_par_source("swpc", cle_fin) is not None

    # État vidé après la fin : le cycle calme suivant ne renvoie rien.
    fin = t_d2 + timedelta(minutes=2)
    assert gerer_eruption([_xm(fin, 1e-7)], fin) == 0
    assert len(envois) == 1


def test_deux_eruptions_distinctes_dans_la_meme_periode_sont_annoncees(fake_db, monkeypatch):
    """Retour réel 19/11 : M2.4 à 13:24, creux à C6.5 vers 13:56,
    puis M1.1 à 13:59 — le plancher C5 n'est JAMAIS franchi entre les
    deux. Ce sont deux éruptions distinctes : la première alerte ne doit
    pas verrouiller la seconde. Le creux profond et la nouvelle montée
    doivent au contraire réarmer la machine, tout en gardant une seule
    alerte par éruption (la clé-minute du pic reste l'anti-doublon)."""
    from sentinelle.modules.aurores import aurores_service as asv

    envois = []
    monkeypatch.setattr(
        asv, "_envoyer",
        lambda p, eid, graphe_png=None: envois.append(p) or True,
    )

    t0 = datetime(2026, 11, 19, 13, 0, tzinfo=timezone.utc)
    mesures_premier = [
        _xm(t0 + timedelta(minutes=17), 2.36e-6),
        _xm(t0 + timedelta(minutes=24), 2.40e-5),   # M2.4
        _xm(t0 + timedelta(minutes=32), 1.06e-5),
        _xm(t0 + timedelta(minutes=52), 6.85e-6),   # creux C6.8
        _xm(t0 + timedelta(minutes=56), 6.50e-6),   # creux C6.5
    ]

    # Cycle 1 : maximum M2.4 confirmé, une alerte.
    assert gerer_eruption(mesures_premier, t0 + timedelta(minutes=56)) == 1
    assert len(envois) == 1
    assert "M2.4" in envois[0]["title"]

    # Cycle 2 : la fenêtre contient maintenant le second pic M1.1,
    # après un creux à 27 % du pic précédent. Il doit être annoncé
    # séparément, avec sa propre clé.
    # La fenêtre suivante peut commencer SUR le pic M2.4 (limite des
    # 6 h GOES) : la montée du M1.1 doit se juger depuis le creux du
    # sous-segment, pas depuis le premier point de la fenêtre.
    mesures = mesures_premier[1:] + [
        _xm(t0 + timedelta(minutes=58), 9.63e-6),
        _xm(t0 + timedelta(minutes=59), 1.10e-5),   # M1.1
        _xm(t0 + timedelta(minutes=60), 7.27e-6),
        _xm(t0 + timedelta(minutes=63), 6.35e-6),   # descente confirmée
    ]
    assert gerer_eruption(mesures, t0 + timedelta(minutes=63)) == 1
    assert len(envois) == 2
    assert "M1.1" in envois[1]["title"]
    assert fake_db.get_event_par_source("swpc", "x-20261119T1324") is not None
    assert fake_db.get_event_par_source("swpc", "x-20261119T1359") is not None

    # Cycle 3 : la même fenêtre ne doit rien redonner (anti-doublon).
    assert gerer_eruption(mesures, t0 + timedelta(minutes=64)) == 0
    assert len(envois) == 2


def test_decoupage_eruptions_distinctes_et_meme_eruption():
    """Le découpage ne coupe QUE sur un creux profond suivi d'une
    remontée : deux sous-segments pour M2.4 → M1.1, un seul pour une
    éruption avec un simple palier (le verrou d'une alerte par
    éruption reste donc intact)."""
    from sentinelle.modules.aurores import aurores_service as asv

    t0 = datetime(2026, 11, 19, 13, 0, tzinfo=timezone.utc)
    deux_pics = [
        _xm(t0 + timedelta(minutes=17), 2.36e-6),
        _xm(t0 + timedelta(minutes=24), 2.40e-5),   # M2.4
        _xm(t0 + timedelta(minutes=32), 1.06e-5),
        _xm(t0 + timedelta(minutes=52), 6.85e-6),
        _xm(t0 + timedelta(minutes=56), 6.50e-6),   # creux C6.5
        _xm(t0 + timedelta(minutes=58), 9.63e-6),
        _xm(t0 + timedelta(minutes=59), 1.10e-5),   # M1.1
        _xm(t0 + timedelta(minutes=63), 6.35e-6),
    ]
    sous = asv._sous_segments_eruption(deux_pics)
    assert len(sous) == 2
    assert asv.pic_eruption_courant(sous[0])["classe"] == "M2.4"
    assert asv.pic_eruption_courant(sous[1])["classe"] == "M1.1"
    # Le creux appartient au second segment (la montée se juge depuis lui).
    assert sous[1][0]["flux"] == 6.50e-6

    une_seule = [
        _xm(t0, 8.0e-6),
        _xm(t0 + timedelta(minutes=10), 1.40e-5),   # M1.4
        _xm(t0 + timedelta(minutes=20), 9.0e-6),    # 64 % : pas un creux
        _xm(t0 + timedelta(minutes=30), 1.20e-5),   # simple rebond
        _xm(t0 + timedelta(minutes=40), 8.0e-6),
    ]
    assert len(asv._sous_segments_eruption(une_seule)) == 1


def test_redemarrage_fenetre_sans_ancien_pic_ne_reste_pas_verrouille(fake_db, monkeypatch):
    """Reprise après redémarrage : la fenêtre GOES de 6 h ne contient plus
    le pic M2.4 déjà annoncé, mais son événement est bien en BDD. Une
    nouvelle éruption dans la fenêtre suivante ne doit pas rester bloquée
    par le verrou `annonce_envoyee` de l'ancien pic."""
    from sentinelle.modules.aurores import aurores_service as asv

    envois = []
    monkeypatch.setattr(
        asv, "_envoyer",
        lambda p, eid, graphe_png=None: envois.append(p) or True,
    )

    t0 = datetime(2026, 11, 19, 13, 0, tzinfo=timezone.utc)
    # Première éruption, réellement annoncée et tracée en BDD.
    assert gerer_eruption([
        _xm(t0 + timedelta(minutes=17), 2.36e-6),
        _xm(t0 + timedelta(minutes=24), 2.40e-5),   # M2.4
        _xm(t0 + timedelta(minutes=32), 1.06e-5),
        _xm(t0 + timedelta(minutes=52), 6.85e-6),
        _xm(t0 + timedelta(minutes=56), 6.50e-6),
    ], t0 + timedelta(minutes=56)) == 1
    assert len(envois) == 1
    assert fake_db.get_event_par_source("swpc", "x-20261119T1324") is not None

    # Redémarrage : la fenêtre suivante commence APRÈS l'ancien pic.
    # Le nouveau maximum M1.6 n'a pas encore d'événement.
    nouveau = [
        _xm(t0 + timedelta(minutes=90), 6.00e-6),
        _xm(t0 + timedelta(minutes=100), 1.60e-5),  # M1.6
        _xm(t0 + timedelta(minutes=108), 8.00e-6),
        _xm(t0 + timedelta(minutes=110), 7.00e-6),
    ]
    assert gerer_eruption(nouveau, t0 + timedelta(minutes=110)) == 1
    assert len(envois) == 2
    assert "M1.6" in envois[1]["title"]
    cle_nouveau = f"x-{(t0 + timedelta(minutes=100)).strftime('%Y%m%dT%H%M')}"
    assert fake_db.get_event_par_source("swpc", cle_nouveau) is not None


def test_redemarrage_eruption_longue_ancien_pic_hors_fenetre_ne_reposte_pas(
    fake_db, monkeypatch
):
    """Régression 19/11 : une éruption peut durer plus de 6 h. Après un
    redémarrage, la fenêtre GOES ne contient plus son ancien pic ; le pic
    courant, encore dans la MÊME éruption, ne doit pas être réannoncé.

    Le state annoncé et l'événement BDD de l'ancien pic restent la
    continuité de l'épisode : aucune nouvelle clé ni second message.
    """
    from sentinelle.modules.aurores import aurores_service as asv

    envois = []
    monkeypatch.setattr(
        asv, "_envoyer",
        lambda p, eid, graphe_png=None: envois.append(p) or True,
    )

    t0 = datetime(2026, 11, 19, 13, 0, tzinfo=timezone.utc)
    # Éruption longue : premier pic M2.4 déjà annoncé et tracé.
    assert gerer_eruption([
        _xm(t0 + timedelta(minutes=17), 2.36e-6),
        _xm(t0 + timedelta(minutes=24), 2.40e-5),   # M2.4
        _xm(t0 + timedelta(minutes=32), 1.06e-5),
        _xm(t0 + timedelta(minutes=52), 6.85e-6),
        _xm(t0 + timedelta(minutes=56), 6.50e-6),
    ], t0 + timedelta(minutes=56)) == 1
    assert len(envois) == 1
    assert fake_db.get_event_par_source("swpc", "x-20261119T1324") is not None

    # Redémarrage plus de 6 h après le pic : le nouveau maximum local
    # M1.2 est dans la fenêtre, mais l'ancien pic M2.4 n'y est plus.
    # C'est la continuité de la même éruption, pas une seconde.
    reprise = [
        _xm(t0 + timedelta(hours=6, minutes=30), 6.00e-6),
        _xm(t0 + timedelta(hours=6, minutes=40), 1.20e-5),  # M1.2 local
        _xm(t0 + timedelta(hours=6, minutes=50), 7.00e-6),
        _xm(t0 + timedelta(hours=6, minutes=52), 6.20e-6),
    ]
    assert gerer_eruption(reprise, t0 + timedelta(hours=6, minutes=52)) == 0
    assert len(envois) == 1
    assert fake_db.get_event_par_source("swpc", "x-20261119T1940") is None
    etat = fake_db.charger_state("swpc_eruption")["donnees_etat"]
    assert etat["annonce_envoyee"] is True
    assert etat["pic"]["cle"] == "x-20261119T1324"


def test_redemarrage_etat_annonce_sans_evenement_bdd_rearme(fake_db, monkeypatch):
    """Panne/incohérence après redémarrage : l'état dit `annonce_envoyee`
    mais aucun événement `swpc` correspondant n'existe en BDD (état
    corrompu, event supprimé, sauvegarde interrompue). Le verrou ne doit
    pas empêcher à jamais le nouvel envoi ; la BDD est la référence."""
    from sentinelle.modules.aurores import aurores_service as asv

    envois = []
    monkeypatch.setattr(
        asv, "_envoyer",
        lambda p, eid, graphe_png=None: envois.append(p) or True,
    )

    t0 = datetime(2026, 11, 19, 15, 0, tzinfo=timezone.utc)
    pic_time = t0 + timedelta(minutes=10)
    cle = f"x-{pic_time.strftime('%Y%m%dT%H%M')}"
    fake_db.sauvegarder_state(
        module="swpc_eruption",
        dernier_id_traite=t0.isoformat(),
        donnees_etat={
            "pic": {
                "classe": "C8.4",
                "flux": 8.4e-6,
                "cle": cle,
                "pic_time": pic_time.isoformat(),
            },
            "debut": t0.isoformat(),
            "annonce_envoyee": True,
        },
    )
    assert fake_db.get_event_par_source("swpc", cle) is None

    mesures = [
        _xm(t0, 6.0e-6),
        _xm(pic_time, 8.4e-6),
        _xm(t0 + timedelta(minutes=20), 6.0e-6),
        _xm(t0 + timedelta(minutes=22), 5.5e-6),
    ]
    assert gerer_eruption(mesures, t0 + timedelta(minutes=22)) == 1
    assert len(envois) == 1
    assert "C8.4" in envois[0]["title"]
    assert fake_db.get_event_par_source("swpc", cle) is not None


def test_redemarrage_panne_avant_envoi_et_ancien_pic_hors_fenetre_livre_le_nouveau(
    fake_db, monkeypatch
):
    """Panne avant l'envoi (état non annoncé, aucun event) puis longue
    coupure : l'ancien pic M2.4 a quitté la fenêtre. Il ne faut pas
    envoyer une alerte M2.4 fantôme avec six heures de retard : le pic
    courant M1.6 doit être livré."""
    from sentinelle.modules.aurores import aurores_service as asv

    envois = []
    monkeypatch.setattr(
        asv, "_envoyer",
        lambda p, eid, graphe_png=None: envois.append(p) or True,
    )

    t0 = datetime(2026, 11, 19, 17, 0, tzinfo=timezone.utc)
    ancien_temps = t0 - timedelta(hours=2)
    ancien_cle = f"x-{ancien_temps.strftime('%Y%m%dT%H%M')}"
    fake_db.sauvegarder_state(
        module="swpc_eruption",
        dernier_id_traite=t0.isoformat(),
        donnees_etat={
            "pic": {
                "classe": "M2.4",
                "flux": 2.4e-5,
                "cle": ancien_cle,
                "pic_time": ancien_temps.isoformat(),
            },
            "debut": ancien_temps.isoformat(),
            "annonce_envoyee": False,
        },
    )
    assert fake_db.get_event_par_source("swpc", ancien_cle) is None

    nouveau = [
        _xm(t0, 6.0e-6),
        _xm(t0 + timedelta(minutes=10), 1.60e-5),   # M1.6
        _xm(t0 + timedelta(minutes=18), 8.0e-6),
        _xm(t0 + timedelta(minutes=20), 7.0e-6),
    ]
    assert gerer_eruption(nouveau, t0 + timedelta(minutes=20)) == 1
    assert len(envois) == 1
    assert "M1.6" in envois[0]["title"]
    assert fake_db.get_event_par_source("swpc", ancien_cle) is None


def test_redemarrage_evenement_deja_cree_sans_etat_ne_renvoie_pas(fake_db, monkeypatch):
    """Panne entre la création de l'événement et la sauvegarde de l'état :
    l'event existe, mais `swpc_eruption` dit encore `annonce_envoyee=False`.
    Au redémarrage, l'anti-doublon BDD doit gagner et aucun second message
    ne doit partir."""
    from sentinelle.modules.aurores import aurores_service as asv

    envois = []
    monkeypatch.setattr(
        asv, "_envoyer",
        lambda p, eid, graphe_png=None: envois.append(p) or True,
    )

    t0 = datetime(2026, 11, 19, 16, 0, tzinfo=timezone.utc)
    pic_time = t0 + timedelta(minutes=10)
    cle = f"x-{pic_time.strftime('%Y%m%dT%H%M')}"
    fake_db.creer_event(
        categorie="aurores",
        titre="Éruption solaire — maximum atteint — classe C8.4",
        sous_categorie="aurore_boreale",
        description="événement déjà créé avant la panne",
        date_evenement=pic_time.isoformat(),
        statut="termine",
        donnees_brutes={"type": "flare"},
        source="swpc",
        external_id=cle,
    )
    fake_db.sauvegarder_state(
        module="swpc_eruption",
        dernier_id_traite=t0.isoformat(),
        donnees_etat={
            "pic": {
                "classe": "C8.4",
                "flux": 8.4e-6,
                "cle": cle,
                "pic_time": pic_time.isoformat(),
            },
            "debut": t0.isoformat(),
            "annonce_envoyee": False,
        },
    )

    mesures = [
        _xm(t0, 6.0e-6),
        _xm(pic_time, 8.4e-6),
        _xm(t0 + timedelta(minutes=20), 6.0e-6),
        _xm(t0 + timedelta(minutes=22), 5.5e-6),
    ]
    assert gerer_eruption(mesures, t0 + timedelta(minutes=22)) == 0
    assert envois == []
    etat = fake_db.charger_state("swpc_eruption")["donnees_etat"]
    assert etat["annonce_envoyee"] is True


def test_envoi_rate_ne_perd_pas_l_eruption(fake_db, monkeypatch):
    """Garde héritée du fix 01/10 (curseur) : si Discord refuse, l'état
    du pic est CONSERVÉ — le prochain cycle réessaie et l'alerte ne
    peut pas être perdue à jamais."""
    from sentinelle.modules.aurores import aurores_service as asv

    t_montee = NOW
    t_d1 = t_montee + timedelta(minutes=20)
    t_d2 = t_montee + timedelta(minutes=30)
    monkeypatch.setattr(asv, "_envoyer", lambda p, eid, graphe_png=None: True)
    assert gerer_eruption([_xm(t_montee, 8.4e-6)], t_montee) == 0

    # Descente nette MAIS Discord refuse : état conservé, verrou ouvert.
    monkeypatch.setattr(asv, "_envoyer", lambda p, eid, graphe_png=None: False)
    assert gerer_eruption([_xm(t_d1, 6.0e-6), _xm(t_d2, 5.5e-6)], t_d2) == 0
    etat = fake_db.charger_state("swpc_eruption")["donnees_etat"]
    assert etat["pic"]["classe"] == "C8.4"
    assert etat["annonce_envoyee"] is False

    # Discord accepte : le cycle suivant livre l'alerte unique.
    monkeypatch.setattr(asv, "_envoyer", lambda p, eid, graphe_png=None: True)
    assert gerer_eruption([_xm(t_d1 + timedelta(minutes=2), 6.0e-6),
                           _xm(t_d2 + timedelta(minutes=2), 5.5e-6)],
                          t_d2 + timedelta(minutes=2)) == 1


def test_eruption_entiere_dans_une_fenetre(fake_db, monkeypatch):
    """Petite éruption TOUTE ENTIÈRE contenue dans une fenêtre (montée
    + retombée entre deux cycles de 2 h) : UNE alerte immédiate —
    pic mémorisé puis retombée constatée DANS le même cycle."""
    from sentinelle.modules.aurores import aurores_service as asv

    envois = []
    monkeypatch.setattr(
        asv, "_envoyer",
        lambda p, eid, graphe_png=None: envois.append(p) or True,
    )
    nb = gerer_eruption([
        _xm(NOW, 6.0e-6),
        _xm(NOW + timedelta(minutes=10), 8.6e-6),   # pic C8.6
        _xm(NOW + timedelta(minutes=25), 3.0e-6),   # retombée sous C5
    ], NOW)
    assert nb == 1
    assert "C8.6" in envois[0]["title"]


def test_une_nouvelle_eruption_ne_reprend_pas_le_pic_de_la_precedente(fake_db, monkeypatch):
    """Retour réel 07/11 (18:40) : la fenêtre GOES de 6 h contenait encore
    l'éruption M1.4 de 17:17, clôturée à 17:35. À la reprise du flux
    (18:36), le début de la NOUVELLE éruption a été annoncé « M1.4 » avec
    la date de 17:17 — un pic qui n'était plus le sien, et une heure plus
    tôt. Le pic se lit dans le SEGMENT courant, jamais dans la fenêtre.
    """
    from sentinelle.modules.aurores import aurores_service as asv

    envois = []
    monkeypatch.setattr(
        asv, "_envoyer",
        lambda p, eid, graphe_png=None: envois.append(p) or True,
    )

    t0 = NOW
    t_fin = t0 + timedelta(minutes=16)
    assert gerer_eruption([
        _xm(t0, 5.0e-6),
        _xm(t0 + timedelta(minutes=2), 1.45e-5),   # pic M1.4
        _xm(t_fin, 3.0e-6),                        # retombée sous C5
    ], t_fin) == 1
    assert "M1.4" in envois[0]["title"]

    # Nouvelle montée, plus faible que le pic de la précédente, suivie
    # d'une descente nette : elle ne doit pas reprendre le pic M1.4.
    t1 = t_fin + timedelta(minutes=37)
    t2 = t1 + timedelta(minutes=12)
    assert gerer_eruption([
        _xm(t0, 5.0e-6),
        _xm(t0 + timedelta(minutes=2), 1.45e-5),
        _xm(t_fin, 3.0e-6),
        _xm(t1 - timedelta(minutes=1), 5.5e-6),
        _xm(t1, 7.0e-6),                           # pic C7.0
        _xm(t1 + timedelta(minutes=6), 5.5e-6),
        _xm(t2, 5.2e-6),                           # descente confirmée
    ], t2) == 1
    assert "C7.0" in envois[1]["title"]
    assert "M1.4" not in envois[1]["title"]
    assert fake_db.get_event_par_source(
        "swpc", f"x-{t1.strftime('%Y%m%dT%H%M')}"
    ) is not None


def test_dry_run_ne_marque_rien(fake_db, monkeypatch):
    """Charte §9 : le dry-run n'envoie rien ET ne marque rien — l'état
    d'éruption doit rester prêt pour le cycle RÉEL du Cron suivant.
    (Cas réel du §5 : un dry-run vert ne prouve que ce qu'il montre.)"""
    from sentinelle.modules.aurores import aurores_service as asv

    monkeypatch.setattr(asv, "_envoyer", lambda p, eid, graphe_png=None: True)
    gerer_eruption([_xm(NOW, 6.4e-6)], NOW)             # pic mémorisé (C6.4)
    nb = gerer_eruption([_xm(NOW + timedelta(minutes=5), 2e-6)],
                        NOW + timedelta(minutes=5), dry_run=True)   # retombée sous C5
    assert nb == 0
    etat = fake_db.charger_state("swpc_eruption")["donnees_etat"]
    assert etat["pic"]["classe"] == "C6.4"               # état intact


# ── Échelle NOAA + visibilité ────────────────────────────────────

def test_le_payload_d_episode_porte_le_kp_pour_le_seuil_public(fake_db, monkeypatch):
    """Retour réel 07/11 20:35 : l'alerte G1 (Kp 5.0) est partie sur le
    serveur public alors que son seuil était Kp ≥ 8, parce que le payload
    `kp_obs` ne portait pas `pic_kp` — le filtre public ne pouvait pas
    lire le niveau et laissait tout passer. Le Kp doit voyager DANS le
    payload, pas seulement dans le titre.
    """
    from sentinelle.modules.aurores import aurores_service as asv

    monkeypatch.setattr(asv, "fetch_kp_forecast", lambda: [])
    monkeypatch.setattr(asv, "fetch_kp_observe",
                        lambda: [{"time_tag": NOW, "kp": 5.0}])
    monkeypatch.setattr(asv, "fetch_vent_solaire", lambda: None)
    monkeypatch.setattr(asv, "fetch_xrays", lambda: [])
    monkeypatch.setattr(asv, "_graphe_kp_png", lambda kp: None)

    capture = {}

    def faux(n, payload, dry_run, graphe_png=None):
        capture.update(n)
        return 1, False

    monkeypatch.setattr(asv, "_creer_et_envoyer", faux)

    assert asv.run_aurores() == 1
    assert capture["type"] == "kp_obs"
    assert capture["pic_kp"] == 5.0


def test_le_payload_de_tempete_prevue_porte_le_kp_pour_le_seuil_public(fake_db, monkeypatch):
    """Retour réel 07/11 : une prévision G3 (Kp 7) partait dans #alertes
    alors que le seuil public était Kp ≥ 8, parce que le payload `kp` ne
    portait pas `pic_kp` — le filtre public ne pouvait pas lire le niveau
    et laissait passer. Même défaut que l'alerte G1 de 20:35, sur l'autre
    chemin : le Kp doit voyager DANS le payload.
    """
    from sentinelle.modules.aurores import aurores_service as asv

    monkeypatch.setattr(asv, "fetch_kp_forecast",
                        lambda: [{"time_tag": NOW + timedelta(hours=1), "kp": 7.2}])
    monkeypatch.setattr(asv, "fetch_kp_observe",
                        lambda: [{"time_tag": NOW, "kp": 4.0}])
    monkeypatch.setattr(asv, "fetch_vent_solaire", lambda: None)
    monkeypatch.setattr(asv, "fetch_xrays", lambda: [])
    monkeypatch.setattr(asv, "_graphe_kp_png", lambda kp: None)

    capture = {}

    def faux(n, payload, dry_run, graphe_png=None):
        capture.update(n)
        return 1, False

    monkeypatch.setattr(asv, "_creer_et_envoyer", faux)

    assert asv.run_aurores() == 1
    assert capture["type"] == "kp"
    assert capture["pic_kp"] == 7.2


def test_niveaux_g_et_contexte_global_sans_visibilite_locale():
    assert "G3" in _niveau_g(7.3)
    assert "G4" in _niveau_g(8.0)
    assert "G5" in _niveau_g(9.5)
    for kp in (5.0, 6.0, 7.2, 9.1):
        texte = _situation_globale(kp, prevu=None)
        assert "Nord de la France" not in texte
        assert "France entière" not in texte
    assert "aucune" in _situation_globale(5.0, prevu=False).lower()
    assert "aucune" in _situation_globale(6.0, prevu=False).lower()
    assert "Kp seul" in _situation_globale(7.0, prevu=True)
    assert "Prévision géomagnétique" in _situation_globale(7.0, prevu=True)
    assert "Observation géomagnétique" in _situation_globale(7.0, prevu=False)


def _ovation_test(probabilite=75.0, frais=True):
    return {
        "frais": frais,
        "observation_time": NOW - timedelta(minutes=20),
        "forecast_time": NOW + timedelta(minutes=40),
        "lieux": {
            "site_alpha": {
                "nom": "Site Alpha",
                "probabilite_pct": probabilite,
                "lat": 44, "lon": 4,
            }
        },
    }


def test_ovation_affiche_une_probabilite_de_modele_pas_une_observation():
    texte = _ovation_txt(_ovation_test(75.0))
    assert "Site Alpha 75 %" in texte
    assert "prévision ciblée" in texte
    assert "probabilité DÉRIVÉE du modèle" in texte
    assert "pas une probabilité calibrée d'observation" in texte
    assert "0 % ne prouve pas" in texte


def test_ovation_indisponible_ou_perimee_n_invente_rien():
    assert "indisponible" in _ovation_txt(None).lower()
    perimee = _ovation_txt(_ovation_test(80.0, frais=False))
    assert "ignorée" in perimee
    assert "80" not in perimee


def test_fetch_ovation_lit_la_grille_et_ignore_les_cellules_invalides():
    from sentinelle.modules.aurores import aurores_service as asv

    reponse = MagicMock()
    reponse.raise_for_status.return_value = None
    reponse.json.return_value = {
        "Observation Time": NOW.isoformat().replace("+00:00", "Z"),
        "Forecast Time": (NOW + timedelta(minutes=40)).isoformat().replace(
            "+00:00", "Z"
        ),
        "coordinates": [
            [4, 44, 62], [5, 46, 8], [999, 999, "ko"],
        ],
    }
    with patch.object(asv.requests, "get", return_value=reponse):
        ovation = fetch_ovation()
    assert ovation is not None and ovation["frais"] is True
    assert ovation["lieux"]["site_alpha"]["probabilite_pct"] == 62.0
    assert ovation["lieux"]["site_beta"]["probabilite_pct"] == 8.0


def test_fetch_ovation_reponse_invalide_est_une_indisponibilite():
    from sentinelle.modules.aurores import aurores_service as asv

    reponse = MagicMock()
    reponse.raise_for_status.return_value = None
    reponse.json.return_value = {"coordinates": []}
    with patch.object(asv.requests, "get", return_value=reponse):
        assert fetch_ovation() is None


def test_fetch_ovation_coordonnees_et_valeurs_invalides_sont_rejetees():
    """La grille officielle est 0-359° ; une longitude 360/999 ne doit
    pas retomber sur 0/279 par modulo, et une valeur hors 0-100 ne doit
    pas être écrasée à 0/100 (ce serait inventer une donnée NOAA)."""
    from sentinelle.modules.aurores import aurores_service as asv

    assert asv._cellule_ovation_coordonnees(-5, 44) == (355, 44)
    assert asv._cellule_ovation_coordonnees(4, 44) == (4, 44)
    assert asv._cellule_ovation_coordonnees(360, 44) is None
    assert asv._cellule_ovation_coordonnees(999, 44) is None
    assert asv._cellule_ovation_coordonnees(4, 91) is None
    assert asv._cellule_ovation_coordonnees(4, 44.5) is None
    assert asv._cellule_ovation_valeur(-1) is None
    assert asv._cellule_ovation_valeur(101) is None
    assert asv._cellule_ovation_valeur("ko") is None

    reponse = MagicMock()
    reponse.raise_for_status.return_value = None
    reponse.json.return_value = {
        "Observation Time": NOW.isoformat().replace("+00:00", "Z"),
        "Forecast Time": (NOW + timedelta(minutes=40)).isoformat().replace(
            "+00:00", "Z"
        ),
        "coordinates": [
            [4, 44, 62], [4, 44, 101], [4, 44, -1], [360, 44, 99],
            [999, 999, 50], [5, 46, 8],
        ],
    }
    with patch.object(asv.requests, "get", return_value=reponse):
        ovation = fetch_ovation()
    assert ovation["lieux"]["site_alpha"]["probabilite_pct"] == 62.0
    assert ovation["lieux"]["site_beta"]["probabilite_pct"] == 8.0


def test_fraicheur_ovation_refuse_futur_perime_et_horizon_incoherent():
    from sentinelle.modules.aurores import aurores_service as asv

    now = datetime.now(timezone.utc)
    obs = now - timedelta(minutes=20)
    assert asv._fraicheur_ovation(obs, now + timedelta(minutes=40), now)[0] is True
    assert "futur" in asv._fraicheur_ovation(
        now + timedelta(minutes=10), now + timedelta(minutes=40), now
    )[1]
    assert "trop ancienne" in asv._fraicheur_ovation(
        now - timedelta(hours=4), now + timedelta(minutes=40), now
    )[1]
    assert "dépassée" in asv._fraicheur_ovation(
        obs, now - timedelta(minutes=6), now
    )[1]
    assert "trop lointaine" in asv._fraicheur_ovation(
        obs, now + timedelta(hours=3), now
    )[1]
    assert "antérieure" in asv._fraicheur_ovation(
        now - timedelta(minutes=10), now - timedelta(minutes=30), now
    )[1]
    assert "écart observation/prévision" in asv._fraicheur_ovation(
        obs, obs + timedelta(minutes=asv.OVATION_ECART_MAX_MIN + 1), now
    )[1]


def test_fetch_ovation_sans_heures_est_ignore_et_non_affiche():
    from sentinelle.modules.aurores import aurores_service as asv

    reponse = MagicMock()
    reponse.raise_for_status.return_value = None
    reponse.json.return_value = {"coordinates": [[4, 44, 50]]}
    with patch.object(asv.requests, "get", return_value=reponse):
        ovation = fetch_ovation()
    assert ovation is not None and ovation["frais"] is False
    assert "absentes" in ovation["motif"]
    assert "ignorée" in _ovation_txt(ovation)
    assert "50" not in _ovation_txt(ovation)


# ── Embeds ───────────────────────────────────────────────────────

def test_embed_tempete_maquette_9():
    tempete = {
        "pic_kp": 7.33,
        "pic_time": NOW + timedelta(hours=9),
        "debut": NOW + timedelta(hours=6),
        "cle": "kp-test",
    }
    payload = construire_embed_tempete(tempete)
    assert "🌌 AURORES POLAIRES EN APPROCHE" == payload["title"]
    assert "MÉTÉO SPATIALE" in payload["description"]
    assert "📡 SIGNAL DÉTECTÉ" in payload["description"]
    assert "📶📶" in payload["description"]      # prévu = probable
    assert "📶📶📶" not in payload["description"]
    noms = [f["name"] for f in payload["fields"]]
    assert "📶 Indice Kp" in noms
    assert payload["fields"][-1]["name"] == "🕐 Horodatage"
    assert "Pic Kp prévu" in payload["fields"][-1]["value"]


def test_embed_eruption_signal_max():
    eruption = {"classe": "X2.4", "pic_time": NOW, "flux": 2.4e-4, "cle": "x-test"}
    payload = construire_embed_eruption(eruption)
    assert "📶📶📶" in payload["description"]    # observation certaine
    noms = [f["name"] for f in payload["fields"]]
    assert "☀️ Éruption" in noms
    assert "X2.4" in [f["value"] for f in payload["fields"] if f["name"] == "☀️ Éruption"][0]


def test_embed_eruption_titre_dedie_et_sans_kp():
    """Retour utilisateur 03/11 (capture réelle, alerte C1.2 à 23h45) :
    l'embed d'éruption héritait du titre par défaut « AURORES POLAIRES
    EN APPROCHE » alors qu'il ne parle QUE d'une éruption, et affichait
    « 📶 Indice Kp — » — un Kp vide, sans rapport avec le contenu.

    Contrat : titre ÉRUPTION SOLAIRE (jamais « aurores »), AUCUN champ
    Indice Kp, et un horodatage qui dit quand le pic a été MESURÉ.
    """
    eruption = {"classe": "C1.2", "pic_time": NOW, "flux": 1.2e-6, "cle": "x-test"}
    payload = construire_embed_eruption(eruption)
    assert "ÉRUPTION SOLAIRE" in payload["title"]
    assert "AURORES" not in payload["title"]
    noms = [f["name"] for f in payload["fields"]]
    assert "📶 Indice Kp" not in noms
    horodatage = [f for f in payload["fields"] if f["name"] == "🕐 Horodatage"][0]
    assert "Pic mesuré à" in horodatage["value"]


# ── Suivi d'ÉPISODE (machine à états, fix spam 10/10 soir) ────

def test_niveau_g_int_echelle_complete():
    """Fix 10/10 : l'échelle G doit couvrir G1-G5, pas G3-G5 uniquement
    (un Kp 6,67 retombait sur « G5 extrême » !)."""
    assert _niveau_g_int(5.0) == 1   # G1
    assert _niveau_g_int(6.67) == 2  # G2 — le cas exact de la capture
    assert _niveau_g_int(7.3) == 3   # G3
    assert _niveau_g_int(8.0) == 4   # G4
    assert _niveau_g_int(9.1) == 5   # G5


def test_episode_ouverture_sous_seuil_rien(fake_db):
    alerte, cloture = gerer_episode(4.5, NOW, None, NOW)
    assert alerte is None and cloture is None


def test_episode_ouverture_puis_silence_puis_suivi(fake_db):
    """LE scénario anti-spam : ouverture UNE fois, silence en dessous de
    1 h, rappel horaire seulement. L'ancien code repartait une alerte
    toutes les 5 min (fix spam 10/10)."""
    t0 = NOW
    alerte, _ = gerer_episode(6.2, t0, None, t0)
    assert alerte is not None and alerte["type"] == "ouverture"

    # +5 min, même niveau G : SILENCE (l'ancien bug envoyait ici)
    alerte, _ = gerer_episode(6.3, t0 + timedelta(minutes=5), None,
                              t0 + timedelta(minutes=5))
    assert alerte is None

    # +65 min, même niveau G : rappel horaire
    alerte, _ = gerer_episode(6.1, t0 + timedelta(minutes=65), None,
                              t0 + timedelta(minutes=65))
    assert alerte is not None and alerte["type"] == "suivi"


def test_episode_montee_g_declenche_alerte_immediate(fake_db):
    t0 = NOW
    gerer_episode(6.2, t0, None, t0)              # ouverture G1... non : Kp 6,2 → G2
    # Montée en G3 : alerte immédiate (pas d'attente du rappel horaire)
    alerte, _ = gerer_episode(7.4, t0 + timedelta(minutes=10), None,
                              t0 + timedelta(minutes=10))
    assert alerte is not None and alerte["type"] == "montee"


def test_episode_retombee_apres_1h_de_calme(fake_db):
    """Clôture = 1 h de calme CONSÉCUTIVES mesurées (retour 08/11 :
    les 6 h de calme faisaient arriver la fin 6 h après la retombée)."""
    t0 = NOW
    gerer_episode(6.2, t0, None, t0)              # ouverture
    # 1er cycle sous le seuil : le chronomètre de retombée démarre
    t_chrono = t0 + timedelta(hours=1)
    alerte, cloture = gerer_episode(4.0, t_chrono, None, t_chrono)
    assert alerte is None and cloture is None
    # 30 min de calme : pas encore de clôture
    t_30 = t_chrono + timedelta(minutes=30)
    alerte, cloture = gerer_episode(4.0, t_30, None, t_30)
    assert alerte is None and cloture is None
    # 1 h de calme écoulée → clôture + récap
    t_fin = t_chrono + timedelta(hours=1, minutes=1)
    alerte, cloture = gerer_episode(4.0, t_fin, None, t_fin)
    assert alerte is None
    assert cloture is not None
    assert cloture["pic_kp"] >= 6.2
    assert cloture["fin"] == t_chrono
    # État effacé : un nouveau pic → nouvelle OUVERTURE (pas un suivi)
    alerte, _ = gerer_episode(6.0, t_fin + timedelta(hours=1), None,
                              t_fin + timedelta(hours=1))
    assert alerte is not None and alerte["type"] == "ouverture"


def test_episode_pas_de_cloture_avant_1h(fake_db):
    t0 = NOW
    gerer_episode(6.2, t0, None, t0)
    # Chronomètre démarré mais seulement 30 min de calme : pas de clôture
    t1 = t0 + timedelta(hours=1)
    gerer_episode(4.0, t1, None, t1)              # démarre le chrono
    alerte, cloture = gerer_episode(4.0, t1 + timedelta(minutes=30), None,
                                    t1 + timedelta(minutes=30))
    assert alerte is None and cloture is None


def test_coincidence_totale():
    """Les 3 paramètres ensemble = alerte maximale (demande 10/10)."""
    vent_ok = {"vitesse_kms": 780.0, "bz_nt": -15.0, "bt_nt": 20.0}
    assert coincident(6.5, vent_ok) is True


def test_pas_de_coincidence_si_un_parametre_manque():
    vent_bz_positif = {"vitesse_kms": 780.0, "bz_nt": +2.0, "bt_nt": 20.0}
    vent_lent = {"vitesse_kms": 400.0, "bz_nt": -15.0, "bt_nt": 20.0}
    assert coincident(6.5, vent_bz_positif) is False
    assert coincident(6.5, vent_lent) is False
    assert coincident(5.0, {"vitesse_kms": 780.0, "bz_nt": -15.0, "bt_nt": 20.0}) is False
    assert coincident(6.5, None) is False   # source muette = jamais maxi


def test_embed_episode_maximale_et_cloture():
    alerte = {"type": "ouverture", "pic_kp": 6.67, "pic_time": NOW}
    vent = {"vitesse_kms": 786.5, "bz_nt": -15.0, "bt_nt": 20.0}
    payload = construire_embed_episode(alerte, 6.67, vent, maximale=True)
    assert "ALERTE MAXIMALE" in payload["title"]
    assert "📶📶📶" in payload["description"]
    assert "G2" in " ".join(f["value"] for f in payload["fields"])  # échelle complète

    clot = {"pic_kp": 7.4, "pic_time": NOW, "debut": NOW - timedelta(hours=9), "g_max": 3}
    payload_clot = construire_embed_cloture(clot)
    assert "TERMINÉ" in payload_clot["title"]
    assert "plus d'une heure" in payload_clot["description"]


def test_kp_prevu_et_kp_observe_sont_identifies_separement():
    tempete = {
        "pic_kp": 7.33, "pic_time": NOW + timedelta(hours=3),
        "debut": NOW, "cle": "kp-test",
    }
    prevu = construire_embed_tempete(tempete)
    valeurs = {f["name"]: f["value"] for f in prevu["fields"]}
    assert "prévu" in valeurs["📶 Indice Kp"]
    assert "prévue" in valeurs["⚡ Niveau d'alerte"]

    alerte = {"type": "ouverture", "pic_kp": 6.67, "pic_time": NOW}
    observe = construire_embed_episode(alerte, 6.67, None, False)
    valeurs = {f["name"]: f["value"] for f in observe["fields"]}
    assert "observé" in valeurs["📶 Indice Kp"]
    assert "observée" in valeurs["⚡ Niveau d'alerte"]


def test_kp_observe_perime_ne_ferme_pas_un_episode(fake_db, monkeypatch):
    """Un silence de NOAA n'est pas une retombée : une dernière mesure
    trop ancienne ne doit ni ouvrir ni clore un épisode."""
    from sentinelle.modules.aurores import aurores_service as asv

    gerer_episode(6.2, NOW, None, NOW)
    monkeypatch.setattr(asv, "fetch_kp_forecast", lambda: [])
    monkeypatch.setattr(
        asv, "fetch_kp_observe",
        lambda: [{"time_tag": NOW - timedelta(hours=2), "kp": 4.0}],
    )
    monkeypatch.setattr(asv, "fetch_vent_solaire", lambda: None)
    monkeypatch.setattr(asv, "fetch_xrays", lambda: [])
    monkeypatch.setattr(asv, "fetch_ovation", lambda: None)
    monkeypatch.setattr(asv, "_graphe_kp_png", lambda kp: None)
    envois = []
    monkeypatch.setattr(
        asv, "_creer_et_envoyer",
        lambda n, p, d, graphe_png=None: envois.append(n) or (1, False),
    )

    assert asv.run_aurores() == 0
    assert not any(n.get("type") == "kp_cloture" for n in envois)


# ── Cycle complet (réseau mocké) ─────────────────────────────────

@pytest.fixture
def fake_db(monkeypatch, tmp_path):
    import sentinelle.core.database as database

    monkeypatch.setattr(database, "DB_PATH", tmp_path / "test_aurores.db")
    database.appliquer_migrations()
    yield database


def test_cycle_tempete_anti_doublon(fake_db, monkeypatch):
    from sentinelle.modules.aurores import aurores_service as asv

    envois = []
    monkeypatch.setattr(asv, "_envoyer", lambda p, eid, graphe_png=None: envois.append(p) or True)
    monkeypatch.setattr(
        asv, "fetch_kp_forecast",
        lambda timeout=30: [_kp(NOW + timedelta(hours=6), 7.33)],
    )
    monkeypatch.setattr(asv, "fetch_xrays", lambda timeout=30: [])
    # Sources 10/10 : muettes (le cycle doit rester fonctionnel sans elles)
    monkeypatch.setattr(asv, "fetch_kp_observe", lambda timeout=30: [])
    monkeypatch.setattr(asv, "fetch_vent_solaire", lambda timeout=30: None)

    assert asv.run_aurores() == 1          # alerte envoyée
    assert asv.run_aurores() == 0          # même épisode → anti-spam
    assert len(envois) == 1


def test_cycle_episode_alerte_puis_spam_elimine(fake_db, monkeypatch):
    """LE test du bug 10/10 soir : Kp 6,7 mesuré + coïncidence totale →
    1 alerte d'ouverture + 1 alerte directe de vent rapide, puis des
    cycles toutes les 5 min SILENCIEUX (l'ancien code repartait une
    alerte maximale à chaque cycle)."""
    from sentinelle.modules.aurores import aurores_service as asv

    envois = []
    monkeypatch.setattr(asv, "_envoyer", lambda p, eid, graphe_png=None: envois.append(p) or True)
    monkeypatch.setattr(asv, "fetch_kp_forecast", lambda timeout=30: [])
    monkeypatch.setattr(asv, "fetch_xrays", lambda timeout=30: [])
    monkeypatch.setattr(
        asv, "fetch_kp_observe",
        lambda timeout=30: [
            _kp(NOW - timedelta(minutes=40), 6.0),
            _kp(NOW - timedelta(minutes=10), 6.67),
        ],
    )
    monkeypatch.setattr(
        asv, "fetch_vent_solaire",
        lambda timeout=30: {"vitesse_kms": 786.5, "bz_nt": -15.0,
                            "bt_nt": 20.0, "time_tag": NOW},
    )

    # Cycle 1 : vent direct + ouverture en coïncidence totale
    assert asv.run_aurores() == 2
    assert len(envois) == 2
    assert any("VENT SOLAIRE RAPIDE" in p["title"] for p in envois)
    assert any("ALERTE MAXIMALE" in p["title"] for p in envois)

    # Cycles 2 et 3 (5 min après) : SILENCE — le spam est mort
    assert asv.run_aurores() == 0
    assert asv.run_aurores() == 0
    assert len(envois) == 2


def test_cycle_rien_a_signaler(fake_db, monkeypatch):
    from sentinelle.modules.aurores import aurores_service as asv

    monkeypatch.setattr(
        asv, "fetch_kp_forecast", lambda timeout=30: [_kp(NOW + timedelta(hours=6), 3.0)]
    )
    # 03/11 : le plancher d'alerte est désormais C1 (1e-6) — un mock
    # d'« activité calme » doit rester SOUS ce plancher (classes A/B),
    # sinon le cycle livre une alerte et le test ne teste plus rien.
    monkeypatch.setattr(
        asv, "fetch_xrays", lambda timeout=30: [{"time_tag": NOW, "flux": 9e-7}]
    )
    monkeypatch.setattr(
        asv, "fetch_kp_observe",
        lambda timeout=30: [_kp(NOW - timedelta(minutes=5), 3.2)],
    )
    monkeypatch.setattr(asv, "fetch_vent_solaire", lambda timeout=30: None)
    assert asv.run_aurores() == 0
