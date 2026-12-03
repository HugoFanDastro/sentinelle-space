"""Tests P09-C2 — GP, analyse locale, filtrage et cycle de vie des rentrées.

Aucun réseau, aucun Discord réel. Les propagations réelles utilisent un TLE
ISS local ; les cas de conditions optiques et de passages multiples utilisent
des tableaux synthétiques pour être déterministes.
"""

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import numpy as np

from sentinelle.modules.rentrees import gp, lifecycle, rentrees_service as svc
from sentinelle.modules.rentrees import visibilite

MAINTENANT = datetime(2026, 11, 22, 12, 0, tzinfo=timezone.utc)
TLE_ISS = (
    "1 25544U 98067A   26278.49823669  .00005123  00000+0  10196-3 0  9992",
    "2 25544  51.6314 114.1795 0006877 225.7345 134.3079 15.48742155588859",
)
GP_ISS = {
    "norad": "25544",
    "l1": TLE_ISS[0],
    "l2": TLE_ISS[1],
    "epoch": "2026-10-05T11:57:27+00:00",
}
# Site FICTIF dérivé du sous-point ISS du TLE ci-dessus à
# 2026-10-05 15:35 UTC (41.361389 / 1.476620) : il garantit un passage
# orbital local reproductible sans publier de coordonnées personnelles.
SITES = {
    "site_synthetique": {
        "nom": "Site Synthetique",
        "latitude": 41.361389,
        "longitude": 1.476620,
    }
}


def _tip(heures=5, norad="25544", lat=-12.5, lon=45.25, window=10, **extra):
    donnees = {
        "NORAD_CAT_ID": norad,
        "OBJECT_NUMBER": f"TIP-{norad}",
        "ID": f"id-{norad}-{heures}",
        "DECAY_EPOCH": (MAINTENANT + timedelta(hours=heures)).isoformat(),
        "MSG_EPOCH": MAINTENANT.isoformat(),
        "INSERT_EPOCH": MAINTENANT.isoformat(),
        "WINDOW": window,
        "DIRECTION": "descending",
        "LAT": lat,
        "LON": lon,
        "INCL": 51.64,
        "HIGH_INTEREST": "Y",
    }
    donnees.update(extra)
    return svc.normaliser_tip(donnees)


def _analyse_simple(tip, gp_entree=None, maintenant=MAINTENANT):
    return svc._analyser_objet(
        tip, {"25544": {"nom": "ISS", "type": "PAYLOAD"}},
        {"tips": {}, "sent": {}, "satcat": {}, "events": {},
         "suivi": {}, "gp": {"25544": gp_entree} if gp_entree else {}},
        maintenant, visibilite.Seuils(),
    )


def _etat_vide():
    return {"tips": {}, "sent": {}, "satcat": {}, "events": {}, "suivi": {}, "gp": {}}


def _cycle(etat, brut, maintenant=MAINTENANT, envoyer="msg-1", edit=True):
    appels = {"send": 0, "edit": 0}

    async def _send(*args, **kwargs):
        appels["send"] += 1
        return envoyer

    async def _edit(*args, **kwargs):
        appels["edit"] += 1
        if callable(edit):
            return edit(*args, **kwargs)
        return edit

    with patch.object(svc, "creer_session", return_value=object()), \
         patch.object(svc, "deconnexion"), \
         patch.object(svc, "fetch_tips", return_value=[brut]), \
         patch.object(svc, "fetch_satcat", return_value={
             "25544": {"nom": "ISS", "type": "PAYLOAD"},
         }), \
         patch.object(svc, "_completer_gp"), \
         patch.object(svc, "_charger_etat", return_value=etat), \
         patch.object(svc, "_graver_etat"), \
         patch.object(svc, "planifier_prochain_passage", return_value=False), \
         patch.object(svc.db, "get_event_par_source", return_value=None), \
         patch.object(svc.db, "creer_event", return_value=42), \
         patch.object(svc.db, "get_event", return_value=None), \
         patch.object(svc.db, "maj_event"), \
         patch.object(svc.db, "compter_messages_apres", return_value=0), \
         patch.object(svc.db, "enregistrer_message_discord"), \
         patch.object(svc.discord_sender, "send_embed", side_effect=_send), \
         patch.object(svc.discord_sender, "edit_embed", side_effect=_edit):
        actions = svc.run_rentrees(maintenant=maintenant)
    return actions, appels


# ── GP : parsing, cohérence, cadence ─────────────────────────────

def test_gp_tle_est_normalise_et_norad_incoherent_refuse():
    fiche = gp.normaliser_gp({
        "NORAD_CAT_ID": "25544",
        "TLE_LINE1": TLE_ISS[0],
        "TLE_LINE2": TLE_ISS[1],
        "EPOCH": "2026-10-05T11:57:27",
    })
    assert fiche["norad"] == "25544"
    assert fiche["l1"] == TLE_ISS[0]
    assert gp.normaliser_gp({
        "NORAD_CAT_ID": "99999",
        "TLE_LINE1": TLE_ISS[0],
        "TLE_LINE2": TLE_ISS[1],
    }, norad_demande="25544") is None


def test_gp_omm_est_accepte_et_champs_incomplets_rejetes():
    omm = {
        "NORAD_CAT_ID": "25544", "EPOCH": "2026-10-05T11:57:27",
        "MEAN_MOTION": "15.48742155", "ECCENTRICITY": "0.0006877",
        "INCLINATION": "51.6314", "RA_OF_ASC_NODE": "114.1795",
        "ARG_OF_PERICENTER": "225.7345", "MEAN_ANOMALY": "134.3079",
        "EPHEMERIS_TYPE": "0", "CLASSIFICATION_TYPE": "U",
        "ELEMENT_SET_NO": "999", "REV_AT_EPOCH": "58885",
        "BSTAR": "0.00010196", "MEAN_MOTION_DOT": "0.00005123",
        "MEAN_MOTION_DDOT": "0",
    }
    fiche = gp.normaliser_gp(omm)
    assert fiche is not None
    assert fiche["omm"]["NORAD_CAT_ID"] == 25544
    resultat = visibilite.analyser_rentree(
        {"norad": "25544", "decay_epoch": "2026-10-05T15:35:00+00:00",
         "window": 1, "lat": 0, "lon": 0},
        gp=fiche, sites=SITES, seuils=visibilite.Seuils(),
    )
    assert resultat["passage_local_pertinent"] is True
    assert gp.normaliser_gp({"NORAD_CAT_ID": "1"}) is None


def test_gp_est_demande_au_plus_une_fois_par_heure():
    tip = _tip()
    etat = _etat_vide()
    etat["tips"]["25544"] = tip
    appels = []

    def _fetch(session, norads, base_url):
        appels.append(list(norads))
        return {"25544": GP_ISS}

    with patch.object(svc.gp_client, "fetch_gp", side_effect=_fetch), \
         patch.object(svc, "_graver_etat"):
        svc._completer_gp(object(), etat, MAINTENANT)
        svc._completer_gp(object(), etat, MAINTENANT + timedelta(minutes=10))
        assert len(appels) == 1
        svc._completer_gp(object(), etat, MAINTENANT + timedelta(hours=1, seconds=1))
        assert len(appels) == 2


def test_gp_tourne_au_dela_de_douze_objets_et_reste_groupe():
    etat = _etat_vide()
    for i in range(13):
        norad = str(1000 + i)
        etat["tips"][norad] = {
            "norad": norad,
            "decay_epoch": (MAINTENANT + timedelta(hours=1, minutes=i)).isoformat(),
            "window": 10, "lat": 0, "lon": 0,
        }
    appels = []

    def _fetch(session, norads, base_url):
        appels.append(list(norads))
        return {n: {"norad": n} for n in norads}

    with (
        patch.object(svc.gp_client, "fetch_gp", side_effect=_fetch),
        patch.object(svc, "_graver_etat"),
    ):
        svc._completer_gp(object(), etat, MAINTENANT, dry_run=False)
        svc._completer_gp(object(), etat, MAINTENANT + timedelta(hours=1, minutes=1), dry_run=False)
    assert len(appels[0]) == 12
    assert len(appels[1]) <= 12
    assert "1012" in appels[1]
    assert len(set(appels[1])) == len(appels[1])


def test_gp_donne_la_priorite_aux_objets_imminents():
    """Un objet à 30 min ne doit pas être écarté par douze objets à 10 h."""
    etat = _etat_vide()
    for i in range(13):
        norad = str(2000 + i)
        heures = 0.5 if i == 12 else 10.0
        etat["tips"][norad] = {
            "norad": norad,
            "decay_epoch": (MAINTENANT + timedelta(hours=heures)).isoformat(),
            "window": 10, "lat": 0, "lon": 0,
        }
    appels = []

    def _fetch(session, norads, base_url):
        appels.append(list(norads))
        return {n: {"norad": n} for n in norads}

    with patch.object(svc.gp_client, "fetch_gp", side_effect=_fetch), \
         patch.object(svc, "_graver_etat"):
        svc._completer_gp(object(), etat, MAINTENANT, dry_run=False)
    assert "2012" in appels[0]
    assert len(appels[0]) == 12


def test_gp_absent_est_mis_en_attente_avant_nouvelle_requete():
    """Un GP absent ne doit pas être redemandé à chaque cycle (famine)."""
    etat = _etat_vide()
    for i in range(13):
        norad = str(3000 + i)
        etat["tips"][norad] = {
            "norad": norad,
            "decay_epoch": (MAINTENANT + timedelta(hours=1, minutes=i)).isoformat(),
            "window": 10, "lat": 0, "lon": 0,
        }
    etat["gp"]["3000"] = {
        "norad": "3000", "absent": True, "fetched_at": MAINTENANT.isoformat(),
    }
    appels = []

    def _fetch(session, norads, base_url):
        appels.append(list(norads))
        return {n: {"norad": n} for n in norads}

    with patch.object(svc.gp_client, "fetch_gp", side_effect=_fetch), \
         patch.object(svc, "_graver_etat"):
        svc._completer_gp(object(), etat, MAINTENANT, dry_run=False)
    assert "3000" not in appels[0]
    assert "3012" in appels[0]  # les autres ne sont pas affamés


def test_gp_ecrit_le_verrou_avant_la_requete():
    """Une coupure pendant l'appel ne doit pas autoriser un second slot."""
    tip = _tip()
    etat = _etat_vide()
    etat["tips"]["25544"] = tip
    vus = []

    def _grave(_etat):
        vus.append("gp_next_allowed" in _etat)

    def _fetch(session, norads, base_url):
        assert vus and vus[-1] is True
        return {"25544": GP_ISS}

    with patch.object(svc.gp_client, "fetch_gp", side_effect=_fetch), \
         patch.object(svc, "_graver_etat", side_effect=_grave):
        svc._completer_gp(object(), etat, MAINTENANT, dry_run=False)
    assert vus and all(vus)


def test_gp_indisponible_degrade_sans_bloquer_le_tip():
    tip = _tip()
    etat = _etat_vide()
    etat["tips"]["25544"] = tip
    with patch.object(svc.gp_client, "fetch_gp", side_effect=RuntimeError("KO")), \
         patch.object(svc, "_graver_etat"):
        svc._completer_gp(object(), etat, MAINTENANT)
    assert "gp_next_allowed" in etat
    assert "gp_derniere_erreur" in etat


# ── Analyse locale ───────────────────────────────────────────────

def test_tip_sans_gp_reste_geographie_seulement():
    # ~65 km du site fictif : dans le corridor, donc « proximité ».
    tip = _tip(lat=41.80, lon=1.90)
    resultat = visibilite.analyser_rentree(tip, gp=None, sites=SITES, seuils=visibilite.Seuils())
    assert resultat["statut"] == "geographie_seulement"
    assert resultat["passage_local_pertinent"] is False
    assert any("proximité" in m for m in svc._motifs_publication(tip, resultat))


def test_tip_eloignee_mais_passage_local_detecte():
    """Le point TIP est loin, mais la trajectoire passe au-dessus du site."""
    tip = {
        "norad": "25544",
        "decay_epoch": "2026-10-05T15:35:00+00:00",
        "window": 1,
        "lat": 0.0,
        "lon": 0.0,
    }
    resultat = visibilite.analyser_rentree(
        tip, gp=GP_ISS, sites=SITES, seuils=visibilite.Seuils()
    )
    assert resultat["passage_local_pertinent"] is True
    assert resultat["sites"]["site_synthetique"]["passages"]
    assert resultat["sites"]["site_synthetique"]["distance_tip_km"] > 300


def test_gp_perime_invalide_ou_incoherent_est_inexploitable():
    tip_perime = {
        "norad": "25544",
        "decay_epoch": "2026-11-30T12:25:00+00:00",
        "window": 60, "lat": 43.7, "lon": 3.9,
    }
    perime = visibilite.analyser_rentree(
        tip_perime, gp=GP_ISS, sites=SITES, seuils=visibilite.Seuils()
    )
    assert perime["statut"] == "donnees_insuffisantes"
    assert perime["gp_statut"] == "perime"

    incoherent = visibilite.analyser_rentree(
        {"norad": "99999", "decay_epoch": "2026-10-05T15:35:00+00:00",
         "window": 1, "lat": 0, "lon": 0},
        gp=GP_ISS, sites=SITES, seuils=visibilite.Seuils(),
    )
    assert incoherent["gp_statut"] == "incoherent"

    invalide = visibilite.analyser_rentree(
        {"norad": "25544", "decay_epoch": "2026-10-05T15:35:00+00:00",
         "window": 1, "lat": 0, "lon": 0},
        gp={"norad": "25544", "l1": "court", "l2": "court"},
        sites=SITES, seuils=visibilite.Seuils(),
    )
    assert invalide["statut"] == "donnees_insuffisantes"
    assert invalide["gp_statut"] == "invalide"


def test_altitude_sous_le_seuil_est_non_modelisable():
    tip = {
        "norad": "25544", "decay_epoch": "2026-10-05T15:35:00+00:00",
        "window": 1, "lat": 0, "lon": 0,
    }
    resultat = visibilite.analyser_rentree(
        tip, gp=GP_ISS, sites=SITES,
        seuils=visibilite.Seuils(altitude_min_km=500),
    )
    assert resultat["statut"] == "non_modelisable"


def test_fenetre_tronquee_est_explicitement_signalee():
    tip = {
        "norad": "25544", "decay_epoch": "2026-10-05T15:35:00+00:00",
        "window": 999, "lat": 0.0, "lon": 0.0,
    }
    resultat = visibilite.analyser_rentree(
        tip, gp=GP_ISS, sites=SITES, seuils=visibilite.Seuils()
    )
    assert resultat["fenetre_analysee_min"] == 240
    assert resultat["fenetre_tronquee"] is True
    assert any("partiellement analysée" in a for a in resultat["avertissements"])


def test_plusieurs_passages_et_optique_hors_du_maximum():
    instants = [MAINTENANT + timedelta(seconds=10 * i) for i in range(11)]
    elevations = np.array([0, 15, 40, 15, 0, 20, 45, 20, 0, 0, 0], dtype=float)
    azimuts = np.full(11, 90.0)
    altitudes = np.full(11, 400.0)
    soleils = np.array([10, 10, 10, -10, -10, -10, 10, -10, -10, -10, -10], dtype=float)
    eclaires = np.ones(11, dtype=bool)
    passages = visibilite.extraire_passages(
        instants, elevations, azimuts, altitudes, soleils, eclaires,
        visibilite.Seuils(),
    )
    assert len(passages) == 2
    second = passages[1]
    assert second["elevation_max_deg"] == 45.0
    assert second["optique"] is True
    # Le maximum (indice 6) est de jour ; les intervalles optiques sont
    # pourtant présents avant et après lui.
    assert second["hauteur_soleil_deg"] == 10.0
    assert len(second["intervalles_optiques"]) == 2


# ── Filtrage ─────────────────────────────────────────────────────

def test_objet_ordinaire_lointain_est_filtre_et_high_interest_publie():
    ordinaire = _tip(HIGH_INTEREST="N")
    analyse = _analyse_simple(ordinaire)
    assert svc._motifs_publication(ordinaire, analyse) == []

    etat = _etat_vide()
    actions, appels = _cycle(etat, {
        "NORAD_CAT_ID": "25544", "ID": "id-n",
        "DECAY_EPOCH": (MAINTENANT + timedelta(hours=5)).isoformat(),
        "MSG_EPOCH": MAINTENANT.isoformat(), "INSERT_EPOCH": MAINTENANT.isoformat(),
        "WINDOW": 10, "DIRECTION": "descending", "LAT": -12.5, "LON": 45.25,
        "INCL": 51.64, "HIGH_INTEREST": "N",
    })
    assert actions == 0
    assert appels["send"] == 0

    etat = _etat_vide()
    actions, appels = _cycle(etat, {
        "NORAD_CAT_ID": "25544", "ID": "id-y",
        "DECAY_EPOCH": (MAINTENANT + timedelta(hours=5)).isoformat(),
        "MSG_EPOCH": MAINTENANT.isoformat(), "INSERT_EPOCH": MAINTENANT.isoformat(),
        "WINDOW": 10, "DIRECTION": "descending", "LAT": -12.5, "LON": 45.25,
        "INCL": 51.64, "HIGH_INTEREST": "Y",
    })
    assert actions == 1
    assert appels["send"] == 1


def test_passage_local_publie_meme_si_le_tip_est_lointain():
    tip = {
        "norad": "25544", "decay_epoch": "2026-10-05T15:35:00+00:00",
        "window": 1, "lat": 0.0, "lon": 0.0, "high_interest": False,
    }
    analyse = visibilite.analyser_rentree(
        tip, gp=GP_ISS, sites=SITES, seuils=visibilite.Seuils()
    )
    analyse["motifs_publication"] = svc._motifs_publication(tip, analyse)
    assert any("passage orbital local" in m for m in analyse["motifs_publication"])


# ── Cycle de vie ────────────────────────────────────────────────

def _analyse(tip, motifs=None):
    return {
        "passages": [], "meilleur_passage": None, "gp_statut": "ok",
        "fenetre_source_min": tip.get("window"), "fenetre_tronquee": False,
        "statut": "passage_non_visible", "qualification": "prevue",
        "qualification_txt": "Prévision TIP.",
        "motifs_publication": motifs or [],
    }


def _snap(tip, statut="passage_non_visible", local=False, optique=False, qualification="prevue"):
    analyse = {
        "statut": statut, "gp_statut": "ok", "gp_age_h": 2.0,
        "fenetre_source_min": tip.get("window"), "fenetre_tronquee": False,
        "passage_local_pertinent": local, "visibilite_optique": optique,
        "qualification": qualification, "qualification_txt": "Prévision TIP.",
        "passages": [], "meilleur_passage": None,
    }
    return lifecycle.instantane(tip, analyse, visibilite.Seuils(), MAINTENANT)


def test_comparaison_cumulee_depuis_la_derniere_notification():
    base = _snap(_tip(heures=5))
    dix = _snap(_tip(heures=5, MSG_EPOCH=(MAINTENANT + timedelta(minutes=10)).isoformat()))
    vingt = _snap(_tip(heures=5, MSG_EPOCH=(MAINTENANT + timedelta(minutes=20)).isoformat()))
    trente = _snap(_tip(heures=5, MSG_EPOCH=(MAINTENANT + timedelta(minutes=30)).isoformat()))
    # Reconstruire les dates de décroissance, pas seulement MSG_EPOCH.
    for snap, minutes in ((dix, 10), (vingt, 20), (trente, 30)):
        snap["decay_epoch"] = (
            MAINTENANT + timedelta(hours=5, minutes=minutes)
        ).isoformat()
    assert lifecycle.comparer(base, dix)["important"] is False
    assert lifecycle.comparer(base, vingt)["important"] is False
    assert lifecycle.comparer(base, trente)["important"] is True


def test_notification_ordinaire_est_differee_puis_envoyee():
    tip = _tip(heures=5)
    snap = _snap(tip)
    fiche = {
        "derniere_notification": {**snap, "at": MAINTENANT.isoformat()},
        "notification_en_attente": {
            "snapshot": snap,
            "diff": {"important": True, "critique": False, "raisons": ["Décalage +35 min"]},
            "depuis": MAINTENANT.isoformat(),
        },
    }
    diff = {"important": True, "critique": False, "raisons": ["Décalage +35 min"]}
    etat = _etat_vide()
    with patch.object(svc.discord_sender, "send_embed", return_value="notif") as send:
        assert svc._notifier(
            tip, {"25544": {"nom": "ISS"}}, fiche, snap, diff, MAINTENANT, etat,
        ) is False
        send.assert_not_called()
        assert "notification_en_attente" in fiche
        assert svc._notifier(
            tip, {"25544": {"nom": "ISS"}}, fiche, snap, diff,
            MAINTENANT + timedelta(hours=1, minutes=1), etat,
        ) is True
        send.assert_called_once()
    assert "notification_en_attente" not in fiche


def test_notification_critique_ignore_la_limite_par_objet():
    tip = _tip(heures=5)
    snap = _snap(tip, local=True)
    fiche = {"derniere_notification": {**snap, "at": MAINTENANT.isoformat()}}
    diff = {"important": True, "critique": True, "raisons": ["Passage local apparu"]}
    etat = _etat_vide()
    etat["_cycle_notifications"] = MAINTENANT.strftime("%Y-%m-%dT%H:%M")
    etat["_cycle_notifications_n"] = 2
    with patch.object(svc.discord_sender, "send_embed", return_value="notif") as send:
        assert svc._notifier(
            tip, {"25544": {"nom": "ISS"}}, fiche, snap, diff, MAINTENANT, etat,
        ) is True
        send.assert_called_once()


def test_rafale_de_confirmations_critiques_est_bornee_par_cycle():
    """Une rafale de confirmations ne part pas en bloc : au-delà du
    plafond, la notification reste en file et repart au cycle suivant."""
    tip = _tip(heures=5)
    snap = _snap(tip, local=True)
    fiche = {}
    diff = {"important": True, "critique": True, "raisons": ["Qualification confirmee"]}
    etat = _etat_vide()
    etat["_cycle_notifications"] = MAINTENANT.strftime("%Y-%m-%dT%H:%M")
    etat["_cycle_critiques_n"] = svc.CRITIQUES_PAR_CYCLE
    with patch.object(svc.discord_sender, "send_embed", return_value="notif") as send:
        assert svc._notifier(
            tip, {"25544": {"nom": "ISS"}}, fiche, snap, diff, MAINTENANT, etat,
        ) is False
        send.assert_not_called()
    assert "notification_en_attente" in fiche


def test_edition_silencieuse_puis_notification_importante():
    etat = _etat_vide()
    actions, appels = _cycle(etat, {
        "NORAD_CAT_ID": "25544", "ID": "id-1",
        "DECAY_EPOCH": (MAINTENANT + timedelta(hours=5)).isoformat(),
        "MSG_EPOCH": MAINTENANT.isoformat(), "INSERT_EPOCH": MAINTENANT.isoformat(),
        "WINDOW": 10, "LAT": -12.5, "LON": 45.25, "INCL": 51.64,
        "HIGH_INTEREST": "Y",
    })
    assert actions == 1 and appels == {"send": 1, "edit": 0}

    # +10 min : sous le seuil cumulé, édition silencieuse.
    actions, appels = _cycle(etat, {
        "NORAD_CAT_ID": "25544", "ID": "id-2",
        "DECAY_EPOCH": (MAINTENANT + timedelta(hours=5, minutes=10)).isoformat(),
        "MSG_EPOCH": (MAINTENANT + timedelta(minutes=10)).isoformat(),
        "INSERT_EPOCH": MAINTENANT.isoformat(),
        "WINDOW": 10, "LAT": -12.5, "LON": 45.25, "INCL": 51.64,
        "HIGH_INTEREST": "Y",
    }, maintenant=MAINTENANT + timedelta(minutes=10))
    assert actions == 1 and appels["send"] == 0 and appels["edit"] == 1

    # +30 min depuis la notification initiale : important, édition + notif
    # différée par la limite d'une par heure.
    actions, appels = _cycle(etat, {
        "NORAD_CAT_ID": "25544", "ID": "id-3",
        "DECAY_EPOCH": (MAINTENANT + timedelta(hours=5, minutes=30)).isoformat(),
        "MSG_EPOCH": (MAINTENANT + timedelta(minutes=30)).isoformat(),
        "INSERT_EPOCH": MAINTENANT.isoformat(),
        "WINDOW": 10, "LAT": -12.5, "LON": 45.25, "INCL": 51.64,
        "HIGH_INTEREST": "Y",
    }, maintenant=MAINTENANT + timedelta(minutes=30))
    assert actions == 1 and appels["send"] == 0
    assert "notification_en_attente" in etat["suivi"]["25544"]

    # Après la fenêtre d'une heure, la notification en attente part.
    actions, appels = _cycle(etat, {
        "NORAD_CAT_ID": "25544", "ID": "id-4",
        "DECAY_EPOCH": (MAINTENANT + timedelta(hours=5, minutes=30)).isoformat(),
        "MSG_EPOCH": (MAINTENANT + timedelta(minutes=30)).isoformat(),
        "INSERT_EPOCH": MAINTENANT.isoformat(),
        "WINDOW": 10, "LAT": -12.5, "LON": 45.25, "INCL": 51.64,
        "HIGH_INTEREST": "Y",
    }, maintenant=MAINTENANT + timedelta(hours=1, minutes=1))
    assert actions == 1 and appels["send"] == 1
    assert "notification_en_attente" not in etat["suivi"]["25544"]


def test_edition_reussie_ne_masque_pas_un_echec_de_notification():
    tip = _tip(heures=5.5167)
    snap = _snap(tip)
    fiche = {
        "message": {"message_id": "m1", "created_at": MAINTENANT.isoformat()},
        "revision": 1,
        "derniere_fiche": _snap(_tip(heures=5)),
        "derniere_notification": {**_snap(_tip(heures=5)), "at": (MAINTENANT - timedelta(hours=2)).isoformat()},
    }
    etat = _etat_vide()
    with (
        patch.object(svc.discord_sender, "edit_embed", return_value=True) as edit,
        patch.object(svc.discord_sender, "send_embed", return_value=None) as send,
        patch.object(svc, "_messages_apres", return_value=0),
    ):
        actions = svc._mettre_a_jour(
            tip, {"25544": {"nom": "ISS"}}, etat, fiche, _analyse(tip), snap,
            MAINTENANT, visibilite.Seuils(),
        )
    assert actions == 1
    edit.assert_called_once()
    send.assert_called_once()
    assert "notification_en_attente" in fiche
    assert fiche["derniere_fiche"]["decay_epoch"] == snap["decay_epoch"]


def test_redemarrage_entre_edition_et_notification_ne_reedite_pas():
    tip = _tip(heures=5)
    snap = _snap(tip, local=True)
    fiche = {
        "message": {"message_id": "m1", "created_at": MAINTENANT.isoformat()},
        "derniere_fiche": snap,
        "derniere_notification": {**snap, "at": (MAINTENANT - timedelta(hours=2)).isoformat()},
        "notification_en_attente": {
            "snapshot": snap,
            "diff": {"important": True, "critique": False, "raisons": ["Décalage +35 min"]},
            "depuis": (MAINTENANT - timedelta(minutes=5)).isoformat(),
        },
    }
    etat = _etat_vide()
    etat["tips"]["25544"] = tip
    etat["suivi"]["25544"] = fiche
    with patch.object(svc.discord_sender, "edit_embed") as edit, \
         patch.object(svc.discord_sender, "send_embed", return_value="n1") as send, \
         patch.object(svc, "_messages_apres", return_value=0):
        diff = lifecycle.comparer(fiche["derniere_notification"], snap, visibilite.Seuils())
        svc._mettre_a_jour(
            tip, {"25544": {"nom": "ISS"}}, etat, fiche,
            {"passages": [], "meilleur_passage": None, "gp_statut": "ok",
             "fenetre_source_min": 10, "fenetre_tronquee": False,
             "statut": "passage_non_visible", "qualification": "prevue",
             "qualification_txt": "Prévision TIP."},
            snap, MAINTENANT, visibilite.Seuils(),
        )
        edit.assert_not_called()
        send.assert_called_once()
        assert "notification_en_attente" not in fiche


def test_reponse_ambigue_ne_reposte_pas_au_cycle_suivant():
    tip = _tip(heures=5)
    etat = _etat_vide()
    etat["tips"]["25544"] = tip
    envois = []

    def _envoi(*args, **kwargs):
        envois.append(args)
        diagnostic = kwargs.get("diagnostic")
        if isinstance(diagnostic, dict):
            diagnostic["livraison"] = "incertaine"
        return None

    with (
        patch.object(svc, "_analyser_objet", return_value=_analyse(tip, motifs=["HIGH_INTEREST Space-Track"])),
        patch.object(svc, "_envoyer", side_effect=_envoi),
        patch.object(svc, "_assurer_event", return_value=42),
    ):
        svc._traiter_objet(tip, {}, etat, MAINTENANT, visibilite.Seuils(), False)
        for minutes in (10, 30):
            svc._traiter_objet(
                tip, {}, etat, MAINTENANT + timedelta(minutes=minutes),
                visibilite.Seuils(), False,
            )
    assert len(envois) == 1
    assert "publication_en_attente" in etat["suivi"]["25544"]


def test_republication_echouee_ne_marque_pas_l_ancienne_fiche():
    tip = _tip(heures=5)
    snap = _snap(tip)
    fiche = {
        "message": {"message_id": "ancienne", "created_at": (MAINTENANT - timedelta(hours=20)).isoformat()},
        "revision": 1, "derniere_fiche": snap,
        "derniere_notification": {**snap, "at": (MAINTENANT - timedelta(hours=2)).isoformat()},
    }
    with (
        patch.object(svc, "_envoyer", return_value=None),
        patch.object(svc.discord_sender, "edit_embed") as edit,
    ):
        actions = svc._republication(
            tip, {}, _etat_vide(), fiche, _analyse(tip, motifs=["HIGH_INTEREST Space-Track"]),
            snap, MAINTENANT, {"important": True, "critique": False, "raisons": ["test"]}, False,
        )
    assert actions == 0
    assert fiche["message"]["message_id"] == "ancienne"
    assert "republication_en_attente" in fiche
    edit.assert_not_called()


def test_republication_marque_l_ancienne_fiche():
    tip = _tip(heures=5)
    snap = _snap(tip, statut="visibilite_optique_potentielle", local=True, optique=True)
    fiche = {
        "event_id": 42,
        "message": {
            "message_id": "ancien",
            "created_at": (MAINTENANT - timedelta(hours=13)).isoformat(),
        },
        "derniere_fiche": _snap(_tip(heures=5)),
        "derniere_notification": {**_snap(_tip(heures=5)), "at": MAINTENANT.isoformat()},
    }
    etat = _etat_vide()
    etat["suivi"]["25544"] = fiche
    diff = {"important": True, "critique": True, "raisons": ["Passage local apparu"]}
    with patch.object(svc, "_envoyer", return_value="nouveau"), \
         patch.object(svc.discord_sender, "edit_embed", return_value=True) as edit:
        actions = svc._republication(
            tip, {"25544": {"nom": "ISS"}}, etat, fiche, {
                "passages": [], "meilleur_passage": None, "gp_statut": "ok",
                "fenetre_source_min": 10, "fenetre_tronquee": False,
                "statut": "visibilite_optique_potentielle",
                "qualification": "prevue", "qualification_txt": "Prévision TIP.",
            }, snap, MAINTENANT, diff, False,
        )
    assert actions == 1
    assert fiche["message"]["message_id"] == "nouveau"
    assert fiche["derniere_notification"]["passage_local"] is True
    edit.assert_called_once()


def test_republication_cloture_qualifiee_et_marque_l_event():
    tip = _tip(heures=-1)
    snap = _snap(tip, qualification="fenetre_depassee")
    fiche = {
        "event_id": 42,
        "message": {"message_id": "ancienne", "created_at": (MAINTENANT - timedelta(hours=20)).isoformat()},
        "derniere_fiche": snap,
        "derniere_notification": {**snap, "at": (MAINTENANT - timedelta(hours=2)).isoformat()},
    }
    analyse = _analyse(tip)
    analyse["qualification"] = "fenetre_depassee"
    analyse["qualification_txt"] = "Fenêtre dépassée, non confirmée."
    diff = {"important": True, "critique": False, "raisons": ["Fenêtre dépassée"]}
    with (
        patch.object(svc, "_envoyer", return_value="nouvelle"),
        patch.object(svc.db, "maj_event") as maj,
        patch.object(svc.discord_sender, "edit_embed", return_value=True),
    ):
        assert svc._republication(
            tip, {}, _etat_vide(), fiche, analyse, snap, MAINTENANT, diff, True,
        ) == 1
    assert fiche["cloture"]["qualification"] == "fenetre_depassee"
    assert maj.call_args.kwargs["statut"] == "passe"


def test_404_10008_10015_403_429_5xx_et_ambigu_sont_distingues():
    fiche = {}
    assert svc._classer_echec_edition(
        fiche, {"statut": 404, "code": 10008}, MAINTENANT, existe=False
    ) == "message_supprime"
    assert fiche["message"]["absent"] is True
    assert svc._classer_echec_edition({}, {"statut": 404, "code": 10015}, MAINTENANT) == "webhook_inconnu"
    assert svc._classer_echec_edition({}, {"statut": 403, "code": 50001}, MAINTENANT) == "permissions"
    assert svc._classer_echec_edition({}, {"statut": 429, "code": None}, MAINTENANT) == "limite_429"
    assert svc._classer_echec_edition({}, {"statut": 503, "code": None}, MAINTENANT) == "transitoire"
    assert svc._classer_echec_edition({}, {"statut": None, "code": None}, MAINTENANT) == "ambigue"


def test_un_404_du_webhook_actuel_ne_prouve_pas_la_disparition_du_message():
    """G02-B3 (rotation) : le 404 est ambigu, seule la présence tranche.

    Après remplacement d'un webhook, un message toujours en ligne répond
    `404/10008`. Le marquer absent déclenchait sa republication au prochain
    diff important : doublon. `existe=True` doit au contraire CONSERVER la
    fiche, sans republication ; `None` ne doit rien détruire non plus.
    """
    fiche = {"message": {"message_id": "42", "absent": False}}
    nature = svc._classer_echec_edition(
        fiche, {"statut": 404, "code": 10008}, MAINTENANT, existe=True
    )
    assert nature == "ancien_webhook"
    assert fiche["message"]["non_editable"] is True
    assert fiche["message"]["absent"] is False
    assert fiche["message_ancien_webhook_at"] == MAINTENANT.isoformat()

    indetermine = {"message": {"message_id": "43", "absent": False}}
    nature = svc._classer_echec_edition(
        indetermine, {"statut": 404, "code": 10008}, MAINTENANT, existe=None
    )
    assert nature == "verification_impossible"
    assert indetermine["message"]["absent"] is False
    assert indetermine["message"].get("non_editable") is None
    assert indetermine["verification_edition_at"] == MAINTENANT.isoformat()


def test_edit_embed_diagnostic_distingue_404_webhook_et_404_message(monkeypatch):
    from sentinelle.core import discord_sender as ds

    class _Reponse:
        status = 404

        async def text(self):
            return '{"code": 10015, "message": "Unknown Webhook"}'

        async def json(self):
            return {"code": 10015, "message": "Unknown Webhook"}

    class _Ctx:
        async def __aenter__(self):
            return _Reponse()

        async def __aexit__(self, *args):
            return False

    class _Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def patch(self, *args, **kwargs):
            return _Ctx()

    sender = ds.DiscordSender()
    monkeypatch.setattr(
        ds.config, "get_webhook",
        lambda categorie: "https://discord.com/api/webhooks/1/test",
    )
    diag = {}
    with patch.object(ds.aiohttp, "ClientSession", _Session):
        assert asyncio.run(sender.edit_embed(
            "geocroiseurs", "42", {"title": "x"}, diagnostic=diag,
        )) is False
    assert diag["statut"] == 404
    assert diag["code"] == 10015
    assert diag["livraison"] == "echouee"


def test_fiche_utilise_le_nom_de_l_objet_et_pas_le_norad():
    tip = _tip(heures=5)
    satcat = {"25544": {"nom": "ISS (ZARYA)", "type": "PAYLOAD"}}
    payload = lifecycle.payload_fiche(
        tip, svc._satcat_objet(satcat, tip), _analyse(tip), _snap(tip),
        maintenant=MAINTENANT, revision=1,
    )
    assert "ISS (ZARYA)" in payload["title"]
    assert "NORAD 25544" in payload["fields"][0]["value"]
    assert payload["title"].startswith("🛬")


def test_fiche_sans_bandeau_et_sans_doublon_du_nom():
    tip = _tip(heures=5)
    payload = lifecycle.payload_fiche(
        tip, {"nom": "ISS (ZARYA)", "type": "PAYLOAD"}, _analyse(tip),
        _snap(tip), maintenant=MAINTENANT, revision=1, motif="HIGH_INTEREST",
    )
    assert "SIGNAL DÉTECTÉ" not in payload["description"]
    assert "RENTRÉE ·" not in payload["description"]
    assert "━" not in payload["description"]
    assert payload["fields"][0]["value"] == "NORAD 25544"
    noms = [f["name"] for f in payload["fields"]]
    assert noms[:4] == ["Objet", "Horaire", "Qualification", "Intérêt local"]
    assert noms.index("Source") > noms.index("Motif de publication")
    source = payload["fields"][noms.index("Source")]["value"]
    assert "TIP publié le" in source


def test_historique_scientifique_durable_fusionne_sans_ecraser():
    tip = _tip(heures=5)
    snap = _snap(tip)
    analyse = _analyse(tip, motifs=["HIGH_INTEREST Space-Track"])
    fiche = {"event_id": 42, "revision": 2}
    donnees = {
        "historique_scientifique": [
            {"at": "2026-11-22T10:00:00+00:00", "qualification": "prevue"}
        ],
        "legacy": "à conserver",
        "analyse": {"passages": ["volumineux"]},
    }

    def _get_event(_event_id):
        return {"donnees_brutes": donnees}

    def _maj_event(_event_id, **kwargs):
        donnees.clear()
        donnees.update(kwargs["donnees_brutes"])

    with patch.object(svc.db, "get_event", side_effect=_get_event), \
         patch.object(svc.db, "maj_event", side_effect=_maj_event):
        svc._maj_suivi_event(fiche, tip, analyse, snap, ["HIGH_INTEREST"], MAINTENANT)
        svc._maj_suivi_event(fiche, tip, analyse, snap, ["HIGH_INTEREST"], MAINTENANT)

    assert donnees["legacy"] == "à conserver"
    assert donnees["analyse"]["passages"] == ["volumineux"]  # ancien intact
    hist = donnees["historique_scientifique"]
    assert hist[0]["at"] == "2026-11-22T10:00:00+00:00"
    assert len(hist) == 2  # une seule nouvelle entrée, pas de doublon
    assert hist[-1]["qualification"] == "prevue"
    assert "passages" not in donnees["analyse_resume"]


def test_historique_scientifique_survit_dans_un_vrai_event():
    """Sans migration : le JSON de l'événement porte l'historique compact."""
    tip = _tip(heures=5)
    snap = _snap(tip)
    analyse = _analyse(tip, motifs=["HIGH_INTEREST Space-Track"])
    event_id = svc.db.creer_event(
        categorie="geocroiseurs", titre="ISS",
        sous_categorie="rentree_atmospherique", description="test",
        date_evenement=tip["decay_epoch"].isoformat(), statut="a_venir",
        donnees_brutes={"norad": "25544", "historique_scientifique": [
            {"at": "2026-01-01", "qualification": "prevue"}
        ]},
        source="space-track-tip", external_id="tip|historique-test",
    )
    fiche = {"event_id": event_id, "revision": 1}
    svc._maj_suivi_event(fiche, tip, analyse, snap, ["HIGH_INTEREST"], MAINTENANT)
    event = svc.db.get_event(event_id)
    hist = event["donnees_brutes"]["historique_scientifique"]
    assert hist[0]["at"] == "2026-01-01"
    assert hist[-1]["qualification"] == "prevue"
    assert event["donnees_brutes"]["analyse_resume"]["statut"] == "passage_non_visible"


def test_fermeture_tip_ajoute_la_qualification_finale_a_lhistorique():
    tip = _tip(heures=-60)
    snap = _snap(tip)
    fiche = {"event_id": 42, "derniere_fiche": snap}
    etat = _etat_vide()
    etat["tips"]["25544"] = tip
    etat["suivi"]["25544"] = fiche
    etat["events"]["25544"] = 42
    existant = {"id": 42, "statut": "a_venir", "donnees_brutes": {}}
    with patch.object(svc.db, "get_event", return_value=existant), \
         patch.object(svc.db, "maj_event") as maj:
        svc._fermer_tips_passes(etat, MAINTENANT)
    hist = maj.call_args.kwargs["donnees_brutes"]["historique_scientifique"]
    assert hist[-1]["qualification"] == "fenetre_depassee"
    assert "25544" not in etat["tips"]


def test_publication_initiale_grave_letat_avant_retour():
    tip = _tip(heures=5)
    snap = _snap(tip)
    fiche = {}
    etat = _etat_vide()
    etat["suivi"]["25544"] = fiche
    with patch.object(svc, "_assurer_event", return_value=42), \
         patch.object(svc, "_envoyer", return_value="m1"), \
         patch.object(svc, "_graver_etat") as graver:
        assert svc._publier_initial(
            tip, {"25544": {"nom": "ISS"}}, etat, fiche, _analyse(tip), snap,
            MAINTENANT, ["HIGH_INTEREST"],
        ) == 1
    assert fiche["message"]["message_id"] == "m1"
    assert graver.call_count >= 2


def test_edition_reussie_est_gravee_immediatement():
    tip = _tip(heures=5)
    snap = _snap(tip)
    fiche = {
        "message": {"message_id": "m1", "created_at": MAINTENANT.isoformat()},
        "revision": 1, "derniere_fiche": snap,
    }
    etat = _etat_vide()
    with patch.object(svc.discord_sender, "edit_embed", return_value=True), \
         patch.object(svc, "_graver_etat") as graver:
        assert svc._editer_fiche(
            tip, {"25544": {"nom": "ISS"}}, fiche, _analyse(tip), snap,
            MAINTENANT, None, False, etat=etat,
        ) is True
    graver.assert_called_once_with(etat)


def test_republication_grave_le_nouveau_message_avant_lancienne_fiche():
    tip = _tip(heures=5)
    snap = _snap(tip, local=True)
    fiche = {
        "event_id": 42,
        "message": {"message_id": "ancien", "created_at": (MAINTENANT - timedelta(hours=13)).isoformat()},
        "revision": 1, "derniere_fiche": snap,
        "derniere_notification": {**snap, "at": MAINTENANT.isoformat()},
    }
    etat = _etat_vide()
    vus = []

    def _grave(_etat):
        vus.append(fiche.get("message", {}).get("message_id"))

    def _edit(*args, **kwargs):
        assert fiche["message"]["message_id"] == "nouveau"
        return True

    with patch.object(svc, "_envoyer", return_value="nouveau"), \
         patch.object(svc.discord_sender, "edit_embed", side_effect=_edit), \
         patch.object(svc, "_graver_etat", side_effect=_grave):
        assert svc._republication(
            tip, {"25544": {"nom": "ISS"}}, etat, fiche, _analyse(tip),
            snap, MAINTENANT, {"important": True, "critique": True,
                               "raisons": ["Passage local apparu"]}, False,
        ) == 1
    assert vus[-1] == "nouveau"


def test_notification_critique_dedupliquee_mais_confirmation_finale_passe():
    tip = _tip(heures=5)
    snap = _snap(tip, local=True)
    fiche = {
        "derniere_notification": {**snap, "at": (MAINTENANT - timedelta(hours=2)).isoformat()},
        "critiques_notifiees": {"passage_local": MAINTENANT.isoformat()},
    }
    diff = {"important": True, "critique": True, "raisons": ["Passage local apparu"]}
    etat = _etat_vide()
    with patch.object(svc.discord_sender, "send_embed") as send, \
         patch.object(svc, "_graver_etat"):
        assert svc._notifier(
            tip, {"25544": {"nom": "ISS"}}, fiche, snap, diff, MAINTENANT, etat,
        ) is True
        send.assert_not_called()

    confirmation = {
        "important": True, "critique": True,
        "raisons": ["Qualification prevue → confirmee"],
    }
    with patch.object(svc.discord_sender, "send_embed", return_value="n1") as send, \
         patch.object(svc, "_graver_etat"):
        assert svc._notifier(
            tip, {"25544": {"nom": "ISS"}}, fiche, snap, confirmation,
            MAINTENANT + timedelta(minutes=5), etat,
        ) is True
        send.assert_called_once()


def test_payload_compact_sans_barres_et_cloture_honnete():
    tip = _tip(heures=5)
    snap = _snap(tip, qualification="fenetre_depassee")
    payload = lifecycle.payload_fiche(
        tip, {"nom": "X" * 90}, {
            "passages": [], "meilleur_passage": None, "gp_statut": "absent",
            "fenetre_source_min": 10, "fenetre_tronquee": False,
            "statut": "geographie_seulement", "qualification": "fenetre_depassee",
            "qualification_txt": "Fenêtre dépassée.",
        }, snap, maintenant=MAINTENANT, closure=True,
    )
    assert "━" not in payload["description"]
    assert "@everyone" not in str(payload)
    assert "Fenêtre prévisionnelle dépassée" in payload["description"]
    assert payload["title"].startswith("🛬")
    assert len(payload["fields"][0]["value"]) < 300

    snap_confirmee = _snap(tip, qualification="confirmee")
    confirmee = lifecycle.payload_fiche(
        tip, {"nom": "X"}, {
            "passages": [], "meilleur_passage": None, "gp_statut": "absent",
            "fenetre_source_min": 10, "fenetre_tronquee": False,
            "statut": "geographie_seulement", "qualification": "confirmee",
            "qualification_txt": "SATCAT.",
        }, snap_confirmee, maintenant=MAINTENANT, closure=True,
    )
    assert "catalogue SATCAT" in confirmee["description"]


def test_message_trop_eloigne_par_age_ou_flux():
    message = {"created_at": (MAINTENANT - timedelta(hours=13)).isoformat()}
    assert lifecycle.message_trop_eloigne(message, 0, MAINTENANT) is True
    assert lifecycle.message_trop_eloigne(
        {"created_at": MAINTENANT.isoformat()}, 31, MAINTENANT
    ) is True
    assert lifecycle.message_trop_eloigne(
        {"created_at": MAINTENANT.isoformat()}, 0, MAINTENANT
    ) is False


def test_les_deux_seuils_deloignement_sont_alternatifs_et_non_cumulatifs():
    """12 h OU 30 messages suffisent : une fiche récente noyée est remplaçable."""
    recente = {"created_at": (MAINTENANT - timedelta(hours=11, minutes=59)).isoformat()}
    vieille = {"created_at": (MAINTENANT - timedelta(hours=12)).isoformat()}
    assert lifecycle.message_trop_eloigne(recente, 29, MAINTENANT) is False
    assert lifecycle.message_trop_eloigne(recente, 30, MAINTENANT) is True
    assert lifecycle.message_trop_eloigne(vieille, 0, MAINTENANT) is True


def test_assurer_event_ne_perd_pas_lhistorique_scientifique_existant():
    tip = _tip(heures=5)
    etat = _etat_vide()
    etat["events"]["25544"] = 42
    existant = {
        "id": 42,
        "statut": "a_venir",
        "donnees_brutes": {
            "historique_scientifique": [{"at": "2026-01-01", "qualification": "prevue"}],
            "legacy": "conservé",
        },
    }
    with patch.object(svc.db, "get_event", return_value=existant), \
         patch.object(svc.db, "maj_event") as maj, \
         patch.object(svc, "_graver_etat"):
        assert svc._assurer_event(tip, {"25544": {"nom": "ISS"}}, etat) == 42
    donnees = maj.call_args.kwargs["donnees_brutes"]
    assert donnees["legacy"] == "conservé"
    assert donnees["historique_scientifique"][0]["at"] == "2026-01-01"


def test_budget_gp_et_cache_declares():
    from sentinelle.core import budget_api

    budget = next(b for b in budget_api.BUDGETS if b.module == "rentrees")
    assert budget.req_par_cycle_max == 5
    cache = budget_api.CACHE_PAR_MODULE["rentrees"]
    assert cache.nature == "inter_cycle"
    assert budget_api.duree_cache_min(cache) >= 60
