"""Tests du module ATMOSPHÈRE (Scout + Fireball) — zéro réseau.

Fixture HTTP mockée : les payloads sont calqués sur des VRAIES réponses
API relevées le 08/10 (Scout modes S/O, Fireball 90 j / live 48 h).
"""

import json
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
import requests
from unittest.mock import patch

from sentinelle.core import commandes as cmd
from sentinelle.core import journal_cycle
from sentinelle.core.libelles_evenements import titre_evenement_lisible
from sentinelle.modules import diffusion_publique as dp
from sentinelle.modules import diffusion_temps_reel as dtr
from sentinelle.modules.atmosphere import atmosphere_service as svc
from sentinelle.modules.atmosphere import main as atmos_main
from sentinelle.modules.ciel_du_jour import recap_service

# ── Payloads réalistes ────────────────────────────────────────────

SCOUT_S_VIDE = {"signature": {"version": "1.3", "source": "NASA/JPL Scout API"}, "count": 0, "data": []}

SCOUT_S_CANDIDAT = {
    "signature": {"version": "1.3", "source": "NASA/JPL Scout API"},
    "count": 1,
    "data": [{
        "objectName": "TST1XPL", "nObs": 4, "arc": 0.77, "rmsN": 0.46,
        "H": "23.8", "rating": 5, "moid": "0.008", "caDist": "0.0165",
        "vInf": "16.6", "phaScore": 0, "neoScore": 100,
        "geocentricScore": 0, "ieoScore": 0, "tisserandScore": 46,
        "lastRun": "2026-10-08 14:12", "ra": "03:14", "dec": "-21",
        "elong": "136", "rate": "7.0", "Vmag": "19.5", "unc": "1.1",
        "uncP1": "31",
    }],
}

# 1000 orbites dont 300 impactrices (fraction 30 %) — tca dans ~1 j
def _orbites_scout(nb_impacteurs: int = 300, total: int = 1000, tca_jd_delta: float = 0.5):
    import time as _t
    now_jd = 2440587.5 + (_t.time() / 86400.0)  # JD Réel (epoch Unix 1970)
    tca = now_jd + tca_jd_delta
    orbs = []
    for i in range(total):
        imp = 1 if i < nb_impacteurs else 0
        orbs.append([
            i, "2461322.020518722", "5.3E-01", "7.2E-01",
            "2461375.939789339", "18.9", "78.9", "24.7", "23.8",
            "1.011", f"{tca:.9f}", "1.9E-03", "16.6", "1.0E+99", imp,
        ])
    return orbs


class _Resp:
    def __init__(self, payload):
        self._p = payload
        self.status_code = 200
    def raise_for_status(self):
        return None
    def json(self):
        return self._p


FIREBALL_REPONSE = {
    "signature": {"version": "1.2", "source": "NASA/JPL Fireball Data API"},
    "count": 2,
    "fields": ["date", "energy", "impact-e", "lat", "lat-dir", "lon", "lon-dir", "alt", "vel"],
    "data": [
        ["2026-10-08 10:00:00", "5.4", "0.18", "41.8", "S", "173.1", "W", "26.9", "13.8"],
        ["2026-10-08 09:00:00", "0.3", "0.01", "10.0", "N", "20.0", "E", "30.0", None],
    ],
}


def _fireball_brut(date: str, impact_e: str = "0.2", energy: str = "5.4") -> dict:
    return {
        "date": date, "energy": energy, "impact-e": impact_e,
        "lat": "41.8", "lat-dir": "S", "lon": "173.1", "lon-dir": "W",
        "alt": "26.9", "vel": "13.8",
    }


# ════════════════════════════════════════════════════════════════
# 1. normalisation
# ════════════════════════════════════════════════════════════════

def test_normaliser_scout_rejette_ca_dist_hors_seuil():
    obj = dict(SCOUT_S_CANDIDAT["data"][0])
    obj["caDist"] = "9.8"
    assert svc.normaliser_scout(obj, _orbites_scout()) is None


def test_normaliser_scout_rejette_fraction_nulle():
    # 0 impacteur / 1000 → pas d'alarme même avec caDist sous le seuil
    obj = dict(SCOUT_S_CANDIDAT["data"][0])
    assert svc.normaliser_scout(obj, _orbites_scout(nb_impacteurs=0)) is None


def test_normaliser_scout_accepte_un_impacteur_potentiel():
    obj = dict(SCOUT_S_CANDIDAT["data"][0])
    fiche = svc.normaliser_scout(obj, _orbites_scout(nb_impacteurs=300))
    assert fiche is not None
    assert fiche["tdes"] == "TST1XPL"
    assert abs(fiche["fraction_solutions"] - 0.30) < 1e-6
    assert "proba" not in fiche
    assert fiche["nb_impacteurs"] == 300
    assert 0 <= fiche["eta_h"] <= 96
    assert fiche["fenetre_debut"] <= fiche["fenetre_fin"]  # == si les tcas partagent l'instant (fixture uniforme)
    assert "m" in fiche["taille"] or "km" in fiche["taille"]


def test_normaliser_scout_rejete_fenetre_trop_lointaine():
    obj = dict(SCOUT_S_CANDIDAT["data"][0])
    assert svc.normaliser_scout(obj, _orbites_scout(tca_jd_delta=30)) is None


def test_normaliser_fireball_rejette_impact_e_faible_meme_si_energy_eleve():
    """Retour 22/11 : `energy` (10¹⁰ J) n'est PAS des kilotonnes.

    Un enregistrement à `energy=42.1` peut n'avoir qu'une énergie
    d'impact de 0,05 kt : il doit être rejeté par le seuil de 0,1 kt.
    """
    assert svc.normaliser_fireball({
        "date": "2026-10-08 10:00:00", "energy": "42.1",
        "impact-e": "0.05", "lat": "10", "lat-dir": "N",
        "lon": "20", "lon-dir": "E",
    }) is None


def test_normaliser_fireball_utilise_impact_e_pour_l_energie():
    f = svc.normaliser_fireball({
        "date": "2026-05-30 18:06:23", "energy": "42.1", "impact-e": "1.1",
        "lat": "42.0", "lat-dir": "N", "lon": "70.5", "lon-dir": "W",
        "alt": "32.0", "vel": None,
    })
    assert f["energie_kt"] == 1.1
    assert f["hiroshimas"] == pytest.approx(1.1 / 15)


def test_normaliser_fireball_complete():
    f = svc.normaliser_fireball({
        "date": "2026-10-08 10:00:00", "energy": "5.4", "impact-e": "0.18",
        "lat": "41.8", "lat-dir": "S", "lon": "173.1", "lon-dir": "W",
        "alt": "26.9", "vel": "13.8",
    })
    assert f["energie_kt"] == 0.18
    assert f["hiroshimas"] == pytest.approx(0.18 / 15)
    assert f["lat"] < 0 and f["lon"] < 0  # Sud/Ouest signés
    assert f["altitude_km"] == 26.9 and f["vitesse_kms"] == 13.8


# ════════════════════════════════════════════════════════════════
# 2. cycles avec mocks ( Adresse honnêteté : signature + cache CACompanions )
# ════════════════════════════════════════════════════════════════

def test_cycle_scout_ne_fait_rien_sans_candidat():
    with patch.object(svc.requests, "get", return_value=_Resp(SCOUT_S_VIDE)):
        actions = []
        etat = {}
        atmos_main._cycle_scout(dry_run=True, actions=actions, etat=etat)
    assert actions == []
    assert etat.get("scout_vus") in (None, {})


def test_ligne_routine_vide_est_debug_pas_info(caplog):
    """28/10 (retour utilisateur : journal VM spammé) : les lignes de
    routine « Scout : N objet(s) suivi(s) » et « Fireball : N bolide(s) »
    partaient en INFO à CHAQUE tick */5 — environ 700 lignes/jour dont
    100 % « rien à signaler ». Elles doivent rester DEBUG : la vie
    ordinaire du module ne pollue plus le journal, la note du cycle
    (ok/échec) reste au superviseur et les DÉTECTIONS RÉELLES restent
    en INFO."""
    import logging

    with caplog.at_level(logging.INFO, logger="sentinelle.modules.atmosphere.main"):
        with patch.object(svc.requests, "get", return_value=_Resp(SCOUT_S_VIDE)):
            atmos_main._cycle_scout(dry_run=True, actions=[], etat={})
        assert not [r for r in caplog.records if "Scout :" in r.message]
        with patch.object(
            svc, "fetch_fireballs", return_value=[]
        ):
            atmos_main._cycle_fireball(dry_run=True, actions=[], etat={})
        assert not [r for r in caplog.records if "Fireball :" in r.message]


def test_cycle_scout_alerte_et_grave_etat():
    """Candidat (caDist sous seuil) + 300/1000 impacteurs → 1 alerte,
    état gravé, republication silencieuse ensuite."""
    with patch.object(svc, "fetch_scout", return_value=SCOUT_S_CANDIDAT["data"]), \
         patch.object(svc, "fetch_orbits", return_value=_orbites_scout(nb_impacteurs=300)):
        actions = []
        etat = {}
        atmos_main._cycle_scout(dry_run=True, actions=actions, etat=etat)
    assert actions == [1]
    assert etat["scout_vus"]["TST1XPL"] == pytest.approx(0.30)


def test_cycle_scout_republie_seulement_si_fraction_double():
    etat = {"scout_vus": {"TST1XPL": 0.30}}
    with patch.object(svc, "fetch_scout", return_value=SCOUT_S_CANDIDAT["data"]), \
         patch.object(svc, "fetch_orbits", return_value=_orbites_scout(nb_impacteurs=320)):
        actions = []
        atmos_main._cycle_scout(dry_run=True, actions=actions, etat=etat)
    assert actions == []  # 0.32 < 0.6 : silent

    # ×10 : republication
    with patch.object(svc, "fetch_scout", return_value=SCOUT_S_CANDIDAT["data"]), \
         patch.object(svc, "fetch_orbits", return_value=_orbites_scout(nb_impacteurs=990)):
        actions = []
        atmos_main._cycle_scout(dry_run=True, actions=actions, etat=etat)
    assert actions == [1]


def test_cycle_fireball_une_seule_fois_par_bolide():
    """BDD jetable autouse (conftest) : le 2e cycle voit l'état gravé."""
    with patch.object(svc, "fetch_fireballs", return_value=[
        {"date": "2026-10-08 10:00:00", "energy": "5.4", "impact-e": "0.18",
         "lat": "41.8", "lat-dir": "S", "lon": "173.1", "lon-dir": "W", "alt": "26.9", "vel": "13.8"},
    ]):
        actions = []
        etat = {}
        atmos_main._cycle_fireball(dry_run=True, actions=actions, etat=etat)
        assert actions == [1]

        # 2e cycle : déjà signalé → silence
        actions2 = []
        atmos_main._cycle_fireball(dry_run=True, actions=actions2, etat=etat)
        assert actions2 == []


def test_fireball_scrute_90_jours_et_seuil_0_1():
    """CNEOS publie en retard : 48 h ne suffisent pas (retour 22/11)."""
    assert svc.FENETRE_FIREBALL_H == 90 * 24
    assert svc.FIREBALL_ENERGY_MIN_KT == 0.1

    with patch.object(svc, "fetch_fireballs", return_value=[]) as fetch:
        atmos_main._cycle_fireball(dry_run=True, actions=[], etat={})

    fetch.assert_called_once_with(hours=90 * 24)


def test_fireball_recent_part_individuellement():
    """Un bolide de moins de 48 h garde son annonce dédiée."""
    date = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime(
        "%Y-%m-%d %H:%M:%S"
    )
    with patch.object(svc, "fetch_fireballs", return_value=[_fireball_brut(date)]), \
         patch.object(atmos_main, "_envoyer", return_value="msg") as envoyer, \
         patch.object(atmos_main.db, "creer_event", return_value=1):
        actions = []
        etat = {}
        atmos_main._cycle_fireball(dry_run=False, actions=actions, etat=etat)

    assert actions == [1]
    envoyer.assert_called_once()
    assert "BOLIDE" in envoyer.call_args.args[0]["title"]
    assert "ATMOSPHÉRIQUE" in envoyer.call_args.args[0]["title"]
    assert len(etat["fireball_vus"]) == 1


def test_fireball_anciens_partent_en_un_seul_digest():
    """Trois bolides anciens = UN message, pas trois annonces."""
    maintenant = datetime.now(timezone.utc)
    dates = [
        (maintenant - timedelta(days=jours)).strftime("%Y-%m-%d %H:%M:%S")
        for jours in (10, 20, 30)
    ]
    with patch.object(
        svc, "fetch_fireballs", return_value=[_fireball_brut(d) for d in dates]
    ), \
         patch.object(atmos_main, "_envoyer", return_value="msg") as envoyer, \
         patch.object(atmos_main.db, "creer_event", return_value=1):
        actions = []
        etat = {}
        atmos_main._cycle_fireball(dry_run=False, actions=actions, etat=etat)

    assert actions == [1]
    envoyer.assert_called_once()
    payload = envoyer.call_args.args[0]
    assert "3 bolide(s)" in payload["title"]
    assert len(payload["fields"]) == 3
    assert len(etat["fireball_vus"]) == 3


def test_fireball_digest_plafonne_les_lignes_mais_marque_tout():
    """Le digest détaille 8 lignes maximum mais n'oublie aucun vu."""
    maintenant = datetime.now(timezone.utc)
    dates = [
        (maintenant - timedelta(days=jours)).strftime("%Y-%m-%d %H:%M:%S")
        for jours in range(5, 5 + atmos_main.MAX_FIREBALLS_DIGEST + 2)
    ]
    with patch.object(
        svc, "fetch_fireballs", return_value=[_fireball_brut(d) for d in dates]
    ), \
         patch.object(atmos_main, "_envoyer", return_value="msg") as envoyer, \
         patch.object(atmos_main.db, "creer_event", return_value=1):
        actions = []
        etat = {}
        atmos_main._cycle_fireball(dry_run=False, actions=actions, etat=etat)

    payload = envoyer.call_args.args[0]
    assert len(payload["fields"]) == atmos_main.MAX_FIREBALLS_DIGEST
    assert len(etat["fireball_vus"]) == len(dates)
    assert "et **2**" in payload["description"]


def test_fireball_rattrapage_non_marque_si_envoi_echoue():
    """Un digest refusé doit être rejoué au cycle suivant."""
    date = (datetime.now(timezone.utc) - timedelta(days=10)).strftime(
        "%Y-%m-%d %H:%M:%S"
    )
    with patch.object(svc, "fetch_fireballs", return_value=[_fireball_brut(date)]), \
         patch.object(atmos_main, "_envoyer", return_value=None), \
         patch.object(atmos_main.db, "creer_event", return_value=1):
        actions = []
        etat = {}
        atmos_main._cycle_fireball(dry_run=False, actions=actions, etat=etat)

    assert actions == []
    assert etat.get("fireball_vus", []) == []


def test_envoyer_trace_le_message_apres_succes():
    """`posted_messages` doit distinguer une alerte publiée d'un discret."""
    async def _send(*args, **kwargs):
        return "msg123"

    with patch.object(atmos_main.discord_sender, "send_embed", side_effect=_send), \
         patch.object(atmos_main.db, "enregistrer_message_discord") as enregistrer:
        message_id = atmos_main._envoyer({"title": "Bolide"}, 42, "bolide")

    assert message_id == "msg123"
    enregistrer.assert_called_once_with(42, "bolide", "msg123", "geocroiseurs")


def test_envoyer_ne_trace_rien_si_discord_refuse():
    async def _send(*args, **kwargs):
        return None

    with patch.object(atmos_main.discord_sender, "send_embed", side_effect=_send), \
         patch.object(atmos_main.db, "enregistrer_message_discord") as enregistrer:
        assert atmos_main._envoyer({"title": "Bolide"}, 42, "bolide") is None

    enregistrer.assert_not_called()


def test_run_atmosphere_survit_aux_pannes_reseau():
    """Zéro réseau = module noté échec MAIS aucune exception (wrapper)."""
    def _raise(*a, **k):
        raise requests.ConnectionError("pas de réseau")
    with patch.object(svc.requests, "get", side_effect=_raise):
        nb = atmos_main.run_atmosphere(dry_run=True)
    assert nb == 0  # pas d'action, pas de plantage


def test_502_scout_non_bloquant_sans_traceback(caplog):
    """Une panne JPL 502 sur Scout ne doit pas produire de traceback.

    Constat VM du 18/11 06:05 : un ReadTimeout JPL remplissait le journal
    d'une stack de 40 lignes alors que le cycle suivant reprenait seul.
    Le superviseur doit recevoir la signature `Scout HTTP 502`, sans
    exception remontée.
    """
    erreur = requests.HTTPError(
        "502 Server Error",
        response=SimpleNamespace(status_code=502),
    )
    with patch.object(svc, "fetch_scout", side_effect=erreur), \
         patch.object(svc, "fetch_fireballs", return_value=[]), \
         patch("sentinelle.core.superviseur.noter_execution") as noter:
        with caplog.at_level(
            logging.WARNING, logger="sentinelle.modules.atmosphere.main"
        ):
            nb = atmos_main.run_atmosphere()

    assert nb == 0
    noter.assert_called_once_with(
        "atmosphere", "echec", signature="Scout HTTP 502"
    )
    assert "Scout HTTP 502" in caplog.text
    assert "Traceback" not in caplog.text


def test_timeout_fireball_non_bloquant_sans_traceback(caplog):
    """Un timeout de Fireball est une panne externe, pas un crash Python."""
    with patch.object(svc, "fetch_scout", return_value=[]), \
         patch.object(
             svc, "fetch_fireballs", side_effect=requests.Timeout("read timeout")
         ), \
         patch("sentinelle.core.superviseur.noter_execution") as noter:
        with caplog.at_level(
            logging.WARNING, logger="sentinelle.modules.atmosphere.main"
        ):
            nb = atmos_main.run_atmosphere()

    assert nb == 0
    noter.assert_called_once_with(
        "atmosphere", "echec", signature="Fireball timeout"
    )
    assert "Fireball timeout" in caplog.text
    assert "Traceback" not in caplog.text


def test_cycle_partiel_scout_ko_fireball_ok_continue():
    """Scout KO ne doit pas empêcher Fireball de tourner."""
    erreur = requests.HTTPError(
        "502 Server Error", response=SimpleNamespace(status_code=502)
    )
    bolide = {
        "date": "2026-10-08 10:00:00", "energy": "5.4", "impact-e": "0.18",
        "lat": "41.8", "lat-dir": "S", "lon": "173.1", "lon-dir": "W",
        "alt": "26.9", "vel": "13.8",
    }
    with patch.object(svc, "fetch_scout", side_effect=erreur), \
         patch.object(svc, "fetch_fireballs", return_value=[bolide]), \
         patch("sentinelle.core.superviseur.noter_execution") as noter:
        nb = atmos_main.run_atmosphere(dry_run=True)

    assert nb == 1  # Fireball a bien produit son action malgré Scout KO
    noter.assert_called_once_with(
        "atmosphere", "echec", signature="Scout HTTP 502"
    )


def test_cycle_partiel_scout_ok_fireball_timeout_continue():
    """Fireball KO ne doit pas annuler le cycle Scout réussi."""
    with patch.object(svc, "fetch_scout", return_value=[]), \
         patch.object(
             svc, "fetch_fireballs", side_effect=requests.Timeout("read timeout")
         ), \
         patch("sentinelle.core.superviseur.noter_execution") as noter:
        nb = atmos_main.run_atmosphere(dry_run=True)

    assert nb == 0
    noter.assert_called_once_with(
        "atmosphere", "echec", signature="Fireball timeout"
    )


def test_cycle_deux_pollers_ko_une_seule_note_et_alerte():
    """Deux pannes dans le même cycle : une note, une alerte #logs."""
    from sentinelle.core import superviseur as sup

    erreur = requests.HTTPError(
        "502 Server Error", response=SimpleNamespace(status_code=502)
    )
    with patch.object(svc, "fetch_scout", side_effect=erreur), \
         patch.object(
             svc, "fetch_fireballs", side_effect=requests.Timeout("read timeout")
         ), \
         patch.object(sup, "_envoyer_log") as envoyer:
        sup.debut_cycle_module("atmosphere")
        try:
            nb = atmos_main.run_atmosphere(dry_run=True)
        finally:
            sup.fin_cycle_module("atmosphere")

    assert nb == 0
    # Le premier échec alerte ; le second est ignoré par la déduplication
    # PAR CYCLE, avant même l'anti-spam par signature.
    assert envoyer.call_count == 1
    assert "Scout HTTP 502" in envoyer.call_args.args[1]


# ════════════════════════════════════════════════════════════════
# 3. gabarits
# ════════════════════════════════════════════════════════════════

def test_gabarit_candidat_scout_orange_et_complet():
    from sentinelle.core.embed_templates import candidat_scout_embed

    d = candidat_scout_embed(
        tdes="TST1XPL", fraction_pct="30,0 %", nb_impacteurs=300,
        total_orbites=1000, fenetre="A → B (heure de Paris)",
        taille="4-11 m", v_inf="16,6 km/s", rating="Élevée",
        derniere_actualisation="2026-10-08 14:12", observations="4 observation(s)",
        lien="https://cneos.jpl.nasa.gov/scout/",
    ).to_dict()
    assert d["color"] == 0xF39C12
    assert "TST1XPL" in d["title"]
    assert "CANDIDAT SOUS SURVEILLANCE" in d["title"]
    labels = [f["name"] for f in d["fields"]]
    assert any("Fraction" in l for l in labels)
    assert any("Dernière actualisation" in l for l in labels)
    assert not any("Probabilité" in l for l in labels)
    assert not any("Compte à rebours" in l for l in labels)
    texte = json.dumps(d, ensure_ascii=False).lower()
    for interdit in (
        "planète touchée", "impact imminent",
        "entre dans l'atmosphère terrestre", "le sol sera frappé",
    ):
        assert interdit not in texte


def test_gabarit_candidat_scout_cent_pour_cent_reste_un_candidat():
    from sentinelle.core.embed_templates import candidat_scout_embed

    d = candidat_scout_embed(
        tdes="TST1XPL", fraction_pct="100,0 %", nb_impacteurs=1000,
        total_orbites=1000, fenetre=None, taille="Inconnue", v_inf=None,
        rating=None, derniere_actualisation=None, observations=None,
        lien="https://cneos.jpl.nasa.gov/scout/",
    ).to_dict()
    assert "1000/1000" in json.dumps(d, ensure_ascii=False)
    assert "Toutes les solutions" in d["description"]
    assert "ne confirme pas" in d["description"]
    assert "PLANÈTE TOUCHÉE" not in json.dumps(d, ensure_ascii=False)


# ════════════════════════════════════════════════════════════════
# 4. P09-A — robustesse, historique et consommateurs
# ════════════════════════════════════════════════════════════════


def test_p09a_un_impacteur_sur_mille_est_une_fraction_pas_une_probabilite():
    obj = dict(SCOUT_S_CANDIDAT["data"][0])
    fiche = svc.normaliser_scout(obj, _orbites_scout(nb_impacteurs=1))
    assert fiche is not None
    assert fiche["fraction_solutions"] == pytest.approx(0.001)
    assert fiche["nb_impacteurs"] == 1
    assert fiche["total_orbites"] == 1000
    payload = atmos_main._payload_scout(fiche, "REF-P09A")
    texte = json.dumps(payload, ensure_ascii=False)
    assert "0,1 %" in texte
    assert "1/1000" in texte
    assert "Probabilité d'impact" not in texte


def test_p09a_aucun_impacteur_est_rejete():
    obj = dict(SCOUT_S_CANDIDAT["data"][0])
    assert svc.normaliser_scout(obj, _orbites_scout(nb_impacteurs=0)) is None


def test_p09a_tous_impacteurs_ne_donnent_pas_une_certitude():
    obj = dict(SCOUT_S_CANDIDAT["data"][0])
    fiche = svc.normaliser_scout(obj, _orbites_scout(nb_impacteurs=1000))
    assert fiche is not None
    assert fiche["fraction_solutions"] == 1.0
    payload = atmos_main._payload_scout(fiche, "REF-P09A")
    texte = json.dumps(payload, ensure_ascii=False).lower()
    assert "candidat" in texte
    assert "ne confirme pas un impact réel" in texte
    assert "le sol sera frappé" not in texte


def test_p09a_ca_dist_est_en_distances_lunaires_et_seuil_inchange():
    obj = dict(SCOUT_S_CANDIDAT["data"][0])
    fiche = svc.normaliser_scout(obj, _orbites_scout(nb_impacteurs=1))
    assert fiche["ca_dist_ld"] == pytest.approx(0.0165)

    obj["caDist"] = "0.0170"
    assert svc.normaliser_scout(obj, _orbites_scout(nb_impacteurs=1)) is not None
    obj["caDist"] = "0.0171"
    assert svc.normaliser_scout(obj, _orbites_scout(nb_impacteurs=1)) is None
    obj["caDist"] = "-0.001"
    assert svc.normaliser_scout(obj, _orbites_scout(nb_impacteurs=1)) is None


def test_p09a_valeurs_invalides_ne_sont_pas_inventees():
    obj = dict(SCOUT_S_CANDIDAT["data"][0])
    obj["caDist"] = "nan"
    assert svc.normaliser_scout(obj, _orbites_scout(nb_impacteurs=1)) is None

    obj = dict(SCOUT_S_CANDIDAT["data"][0])
    obj["H"] = "nan"
    obj["vInf"] = "inf"
    obj["rating"] = 99
    obj["nObs"] = "4.5"
    obj["moid"] = "-2"
    fiche = svc.normaliser_scout(obj, _orbites_scout(nb_impacteurs=1))
    assert fiche is not None
    assert fiche["H"] is None and fiche["taille"] == "Inconnue"
    assert fiche["v_inf"] is None
    assert fiche["rating"] is None
    assert fiche["n_obs"] is None
    assert fiche["moid_au"] is None
    payload = atmos_main._payload_scout(fiche, "REF-P09A")
    assert "Non déterminée" in json.dumps(payload, ensure_ascii=False)


def test_p09a_orbites_invalides_ou_denominateur_nul_rejettent_le_candidat():
    """Un dénominateur ambigu ne doit jamais devenir une fraction publiée."""
    obj = dict(SCOUT_S_CANDIDAT["data"][0])
    assert svc.normaliser_scout(obj, []) is None

    orbites = _orbites_scout(nb_impacteurs=1, total=2)
    orbites.append(orbites[0][:14] + ["invalide"])
    assert svc.normaliser_scout(obj, orbites) is None

    tca_invalide = _orbites_scout(nb_impacteurs=1, total=1)
    tca_invalide[0][10] = "nan"
    assert svc.normaliser_scout(obj, tca_invalide) is None


def test_p09a_ancien_titre_est_reaffiche_en_candidat():
    ancien = "Impact imminent — TST1XPL"
    assert "Impact imminent" not in titre_evenement_lisible(ancien)
    assert "Candidat sous surveillance" in titre_evenement_lisible(ancien)
    assert titre_evenement_lisible("Impact imminent") == (
        "Candidat sous surveillance — données orbitales préliminaires"
    )

    ligne = dp._ligne_essentielle({
        "date_envoi": datetime.now(timezone.utc).isoformat(),
        "titre": ancien,
        "categorie": "geocroiseurs",
        "palier": "public:detection",
        "donnees_brutes": {},
    })
    assert "Impact imminent" not in ligne
    assert "Candidat sous surveillance" in ligne

    recap = recap_service.lignes_du_jour([{
        "date_envoi": datetime.now(timezone.utc).isoformat(),
        "titre": ancien,
        "categorie": "geocroiseurs",
    }])
    assert recap and "Impact imminent" not in recap[0]
    assert "Candidat sous surveillance" in recap[0]

    journal = journal_cycle.decrire({
        "titre": ancien,
        "date_evenement": datetime.now(timezone.utc).isoformat(),
    }, 0)
    assert "Impact imminent" not in journal
    assert "Candidat sous surveillance" in journal

    assert "Impact imminent" not in cmd._titre({"titre": ancien})
    assert "Candidat sous surveillance" in cmd._titre({"titre": ancien})
    assert "Impact imminent" not in dtr._titre_public(ancien)


def test_p09a_ancienne_fiche_scout_reste_lisible_sans_probabilite():
    ancienne = {
        "tdes": "TST1XPL", "proba": 0.001, "nb_impacteurs": 1,
        "total_orbites": 1000, "rating": None, "last_run": "2026-10-08 14:12",
        "n_obs": 4,
    }
    champs = dtr._champs_publics("geocroiseurs", ancienne)
    texte = json.dumps(champs, ensure_ascii=False)
    assert "0,1 %" in texte
    assert "1/1000" in texte
    assert "Probabilité" not in texte
    assert "Candidat non confirmé" in texte

    incoherente = dict(ancienne)
    incoherente["nb_impacteurs"] = 2
    incoherente["total_orbites"] = 1
    champs = dtr._champs_publics("geocroiseurs", incoherente)
    texte = json.dumps(champs, ensure_ascii=False)
    assert "Non déterminée" in texte
    assert "2/1" not in texte


def test_p09a_embed_public_scout_est_sans_formulation_categorique():
    ancienne = {
        "tdes": "TST1XPL", "proba": 0.001, "nb_impacteurs": 1,
        "total_orbites": 1000, "rating": "Élevée",
        "last_run": "2026-10-08 14:12", "n_obs": 4,
    }
    payload = dtr._embed_public({
        "categorie": "geocroiseurs",
        "sous_categorie": "impact_imminent",
        "palier": "detection",
        "titre": "Impact imminent — TST1XPL",
        "description": "desc",
        "date_evenement": datetime.now(timezone.utc).isoformat(),
        "donnees_brutes": ancienne,
    })
    texte = json.dumps(payload, ensure_ascii=False).lower()
    assert "impact imminent" not in texte
    assert "planète touchée" not in texte
    assert "le sol sera frappé" not in texte
    assert "entre dans l'atmosphère terrestre" not in texte
    assert "fraction de solutions impactrices" in texte


def test_p09a_cycle_scout_reel_100_pour_cent_reste_prudent():
    obj = dict(SCOUT_S_CANDIDAT["data"][0])
    with patch.object(svc, "fetch_scout", return_value=[obj]), \
         patch.object(svc, "fetch_orbits", return_value=_orbites_scout(nb_impacteurs=1000)), \
         patch.object(atmos_main, "_envoyer", return_value="msg") as envoyer, \
         patch.object(atmos_main.db, "creer_event", return_value=1) as creer:
        actions = []
        atmos_main._cycle_scout(dry_run=False, actions=actions, etat={})

    assert actions == [1]
    assert creer.call_args.kwargs["titre"] == "Candidat sous surveillance — TST1XPL"
    assert "aucune confirmation" in creer.call_args.kwargs["description"]
    payload = envoyer.call_args.args[0]
    texte = json.dumps(payload, ensure_ascii=False).lower()
    assert "candidat" in texte
    assert "le sol sera frappé" not in texte
    assert "impact imminent" not in texte


def test_p09a_pas_de_rejeu_ni_de_doublon_si_fraction_stable():
    obj = dict(SCOUT_S_CANDIDAT["data"][0])
    with patch.object(svc, "fetch_scout", return_value=[obj]), \
         patch.object(svc, "fetch_orbits", return_value=_orbites_scout(nb_impacteurs=1000)), \
         patch.object(atmos_main, "_envoyer", return_value="msg") as envoyer, \
         patch.object(atmos_main.db, "creer_event", return_value=1) as creer:
        etat = {}
        atmos_main._cycle_scout(dry_run=False, actions=[], etat=etat)
        atmos_main._cycle_scout(dry_run=False, actions=[], etat=etat)

    assert envoyer.call_count == 1
    assert creer.call_count == 1
    assert etat["scout_vus"]["TST1XPL"] == pytest.approx(1.0)


def test_p09a_revision_a_la_baisse_ne_republie_pas():
    etat = {"scout_vus": {"TST1XPL": 0.99}}
    with patch.object(svc, "fetch_scout", return_value=SCOUT_S_CANDIDAT["data"]), \
         patch.object(svc, "fetch_orbits", return_value=_orbites_scout(nb_impacteurs=300)):
        actions = []
        atmos_main._cycle_scout(dry_run=True, actions=actions, etat=etat)
    assert actions == []


def test_p09a_disparition_du_candidat_ne_republie_pas():
    etat = {"scout_vus": {"TST1XPL": 0.30}}
    with patch.object(svc, "fetch_scout", return_value=[]):
        actions = []
        atmos_main._cycle_scout(dry_run=True, actions=actions, etat=etat)
    assert actions == []
    assert etat["scout_vus"]["TST1XPL"] == pytest.approx(0.30)


def test_p09a_fetch_orbits_indexe_par_fields_et_refuse_le_schema():
    payload = {
        "orbits": {
            "fields": ["idx", "impFlag", "tca", "dca"],
            "data": [[0, 1, "2461322.5", "1.01"], [1, 0, "2461322.5", "1.2"]],
        }
    }
    with patch.object(svc.requests, "get", return_value=_Resp(payload)):
        lignes = svc.fetch_orbits("TST1XPL")
    assert lignes[0]["impFlag"] == 1
    assert lignes[1]["impFlag"] == 0

    for champs in (
        ["idx", "tca", "dca"],
        ["idx", "impFlag", "impFlag", "tca", "dca"],
    ):
        payload = {"orbits": {"fields": champs, "data": [[0, 1, "1", "1"]]}}
        with patch.object(svc.requests, "get", return_value=_Resp(payload)):
            assert svc.fetch_orbits("TST1XPL") == []

    payload = {
        "orbits": {
            "fields": ["idx", "impFlag", "tca", "dca"],
            "data": [[0, 1, "2461322.5"]],
        }
    }
    with patch.object(svc.requests, "get", return_value=_Resp(payload)):
        assert svc.fetch_orbits("TST1XPL") == []


def test_p09a_normaliser_scout_accepte_les_orbites_dict_de_production():
    champs = [
        "idx", "epoch", "ec", "qr", "tp", "om", "w", "inc", "H",
        "dca", "tca", "moid", "vinf", "geoEcc", "impFlag",
    ]
    orbites = [dict(zip(champs, ligne)) for ligne in _orbites_scout(nb_impacteurs=1)]
    fiche = svc.normaliser_scout(
        dict(SCOUT_S_CANDIDAT["data"][0]), orbites
    )
    assert fiche is not None
    assert fiche["nb_impacteurs"] == 1
    assert fiche["total_orbites"] == 1000
    assert fiche["fraction_solutions"] == pytest.approx(0.001)
    assert fiche["fraction_solutions"] == pytest.approx(
        fiche["nb_impacteurs"] / fiche["total_orbites"]
    )

    incomplet = dict(orbites[0])
    incomplet.pop("dca")
    assert svc.normaliser_scout(
        dict(SCOUT_S_CANDIDAT["data"][0]), [incomplet]
    ) is None


def test_p09a_scout_borne_les_appels_orbites_a_trois_candidats():
    objets = [
        dict(SCOUT_S_CANDIDAT["data"][0], objectName=f"TST{i}")
        for i in range(5)
    ]
    with patch.object(svc, "fetch_scout", return_value=objets), \
         patch.object(
             svc, "fetch_orbits",
             return_value=_orbites_scout(nb_impacteurs=0),
         ) as fetch_orbits:
        actions = []
        atmos_main._cycle_scout(dry_run=True, actions=actions, etat={})

    assert actions == []
    assert fetch_orbits.call_count == 3


def test_p09a_cap_zero_neutralise_scout_et_preserve_fireball(monkeypatch):
    monkeypatch.setattr(atmos_main, "MAX_SCOUT_PAR_CYCLE", 0)
    date = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime(
        "%Y-%m-%d %H:%M:%S"
    )
    with patch.object(svc, "fetch_scout") as fetch_scout, \
         patch.object(svc, "fetch_orbits") as fetch_orbits, \
         patch.object(svc, "fetch_fireballs", return_value=[_fireball_brut(date)]), \
         patch.object(atmos_main, "_envoyer", return_value="msg") as envoyer, \
         patch.object(atmos_main.db, "creer_event", return_value=1):
        nb = atmos_main.run_atmosphere(dry_run=False)

    assert nb == 1
    fetch_scout.assert_not_called()
    fetch_orbits.assert_not_called()
    assert envoyer.call_count == 1
    assert "BOLIDE" in envoyer.call_args.args[0]["title"]


def test_p09a_champs_publics_refusent_une_fraction_incoherente():
    fiche = {
        "tdes": "TST1XPL", "proba": 0.5, "nb_impacteurs": 1,
        "total_orbites": 1000,
    }
    champs = dtr._champs_publics("geocroiseurs", fiche)
    texte = json.dumps(champs, ensure_ascii=False)
    assert "Non déterminée" in texte
    assert "50,0 %" not in texte


def test_gabarit_bolide_avec_hiroshima():
    from sentinelle.core.embed_templates import bolide_detecte_embed
    d = bolide_detecte_embed(
        date_fr="jeudi 08 octobre 2026, 12h00", energie="5,4 kilotonnes de TNT",
        hiroshimas="0,4 × Hiroshima (≈ 15 kt)", lieu="41,8° S, 173,1° W",
        altitude="26,9 km", vitesse="13,8 km/s", comparaison="petit bolide",
    ).to_dict()
    assert d["title"].startswith("💥")
    assert any("Équivalent" in f["name"] for f in d["fields"])
