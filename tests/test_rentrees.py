"""Tests Space-Track TIP (rentrées atmosphériques) — HTTP entièrement mocké."""

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from sentinelle.modules.rentrees import rentrees_service as svc


MAINTENANT = datetime(2026, 11, 22, 12, 0, tzinfo=timezone.utc)


def _brut(norad="25544", heures=20, **extra):
    donnees = {
        "NORAD_CAT_ID": norad,
        "OBJECT_NUMBER": f"TIP-{norad}",
        "ID": f"id-{norad}-{heures}",
        "DECAY_EPOCH": (MAINTENANT + timedelta(hours=heures)).strftime(
            "%Y-%m-%d %H:%M:%S"
        ),
        "MSG_EPOCH": MAINTENANT.strftime("%Y-%m-%d %H:%M:%S"),
        "INSERT_EPOCH": MAINTENANT.strftime("%Y-%m-%d %H:%M:%S"),
        "WINDOW": 10,
        "DIRECTION": "descending",
        "LAT": -12.5,
        "LON": 45.25,
        "INCL": 51.64,
        # P09-C2 : les tests historiques de dedup/cycle utilisent un objet
        # publiable (HIGH_INTEREST). Le filtrage des objets ordinaires est
        # couvert explicitement dans tests/test_p09c2_rentrees.py.
        "HIGH_INTEREST": "Y",
    }
    donnees.update(extra)
    return donnees


def _etat_vide():
    return {"tips": {}, "sent": {}, "satcat": {}, "events": {}}


def _session():
    return object()  # `deconnexion` est mockée dans les cycles


def test_normaliser_tip_et_rejeter_les_lignes_inutilisables():
    tip = svc.normaliser_tip(_brut(NEXT_REPORT=2))

    assert tip["norad"] == "25544"
    assert tip["tip_id"] == "id-25544-20"
    assert tip["lat"] == -12.5
    assert tip["lon"] == 45.25
    assert tip["decay_epoch"].tzinfo is timezone.utc
    assert tip["next_report_h"] == 2.0

    assert svc.normaliser_tip({"NORAD_CAT_ID": "1"}) is None
    assert svc.normaliser_tip({"DECAY_EPOCH": "2026-11-22 12:00:00"}) is None


def test_qualification_distingue_prevision_fenetre_et_confirmation():
    """WINDOW est une incertitude en minutes ; une date dépassée ne prouve rien."""
    prevue = svc.normaliser_tip(_brut(heures=5))
    en_cours = svc.normaliser_tip(_brut(heures=0.5, WINDOW=60))
    depassee = svc.normaliser_tip(_brut(heures=-1, WINDOW=10))
    confirmee = svc.normaliser_tip(_brut(heures=-1, WINDOW=10))
    sans_fenetre = svc.normaliser_tip(_brut(heures=5, WINDOW=None))

    assert svc.qualifier_rentree(prevue, {}, MAINTENANT)[0] == "prevue"
    assert svc.qualifier_rentree(en_cours, {}, MAINTENANT)[0] == "fenetre_en_cours"
    assert svc.qualifier_rentree(depassee, {}, MAINTENANT)[0] == "fenetre_depassee"
    assert svc.qualifier_rentree(sans_fenetre, {}, MAINTENANT)[0] == "donnees_insuffisantes"

    satcat = {
        "25544": {
            "decay_date": (MAINTENANT - timedelta(hours=1)).isoformat(),
        }
    }
    code, texte = svc.qualifier_rentree(confirmee, satcat, MAINTENANT)
    assert code == "confirmee"
    assert "SATCAT" in texte
    assert "renseignée dans le catalogue" in texte
    assert "sous réserve de rectification" in texte
    assert "observation physique indépendante" in texte


def test_une_rentree_a_plus_de_6h_n_envoie_rien():
    """20 h avant : silence. La carte unique part sous 6 h, jamais trois fois."""
    tip = svc.normaliser_tip(_brut(heures=20))
    a_envoyer, depasses = svc._paliers_a_envoyer(tip, {}, MAINTENANT)

    assert a_envoyer == []
    assert depasses == []


def test_decouverte_tardive_a_5h_recoit_sa_carte_unique():
    tip = svc.normaliser_tip(_brut(heures=5))
    a_envoyer, depasses = svc._paliers_a_envoyer(tip, {}, MAINTENANT)

    assert [p[0] for p in a_envoyer] == ["T-6h"]
    assert depasses == []


def test_decouverte_a_30_min_recoit_quand_meme_sa_carte():
    """Pas de silence pour un objet vu tard : une carte, avec le délai réel."""
    tip = svc.normaliser_tip(_brut(heures=0.5))
    a_envoyer, depasses = svc._paliers_a_envoyer(tip, {}, MAINTENANT)

    assert [p[0] for p in a_envoyer] == ["T-6h"]
    assert depasses == []


def test_objet_deja_alerte_ne_recoit_rien_de_plus():
    """Réduction du 24/11 : un objet = UNE carte, pas T-24 h + T-6 h + T-1 h."""
    tip = svc.normaliser_tip(_brut(heures=5))
    sent = {"T-6h": {"at": MAINTENANT.isoformat()}}

    a_envoyer, depasses = svc._paliers_a_envoyer(tip, sent, MAINTENANT)

    assert a_envoyer == []
    assert depasses == []


def test_ancien_palier_t_24h_trace_ne_bloque_pas_la_carte_unique():
    """L'état prod contient encore des T-24 h : l'objet doit recevoir sa carte."""
    tip = svc.normaliser_tip(_brut(heures=5))
    sent = {"T-24h": {"at": MAINTENANT.isoformat()}}

    a_envoyer, depasses = svc._paliers_a_envoyer(tip, sent, MAINTENANT)

    assert [p[0] for p in a_envoyer] == ["T-6h"]
    assert depasses == []


def test_payload_affiche_le_type_et_la_zone_10_km_sans_ellipse():
    tip = svc.normaliser_tip(_brut(heures=5, WINDOW=10, NEXT_REPORT=2))
    satcat = {"25544": {"nom": "STARLINK-1234", "type": "DEBRIS"}}

    payload = svc.construire_payload(tip, satcat, "T-6h", MAINTENANT)
    valeurs = {champ["name"]: champ["value"] for champ in payload["fields"]}

    assert payload["title"].endswith("T-6H")
    assert payload["author"]["name"] == "🛬 Rentrée atmosphérique"
    assert "SIGNAL DÉTECTÉ · RENTRÉE" in payload["description"]
    assert valeurs["🏷️ Type"] == "Débris spatial"
    assert "10 km" in valeurs["📍 Zone à 10 km"]
    assert "sans ellipse" in valeurs["📍 Zone à 10 km"]
    assert "pas le point d'impact" in payload["description"]
    assert valeurs["⏳ Incertitude temporelle"].startswith("± 10 min")
    assert valeurs["⏳ Incertitude temporelle"].endswith("WINDOW Space-Track) · trajectoire descendante")
    assert "prévision tip" in valeurs["📊 Qualification"].lower()
    assert "Rentrée non confirmée" in valeurs["📊 Qualification"]
    assert valeurs["📡 Prochain TIP"] == "dans 2 h (NEXT_REPORT Space-Track)"
    assert payload["fields"][-1]["name"] == "🕐 Horodatage"
    assert payload["footer"]["text"].startswith(
        "SENTINELLE SPATIALE · Space-Track TIP · Réf."
    )


def test_payload_depasse_ne_presente_pas_une_rentree_comme_certaine():
    tip = svc.normaliser_tip(_brut(heures=-1, WINDOW=10))
    payload = svc.construire_payload(tip, {}, "T-6h", MAINTENANT)
    valeurs = {champ["name"]: champ["value"] for champ in payload["fields"]}
    assert "dépassée" in payload["description"]
    assert "Aucune rentrée effective n'est confirmée" in payload["description"]
    assert "dépassée" in valeurs["📊 Qualification"]


def _cycle(etat, brut, maintenant=MAINTENANT, envoyer="msg-1"):
    """Exécute un cycle avec toutes les dépendances externes mockées."""
    async def _send(*args, **kwargs):
        return envoyer

    with patch.object(svc, "creer_session", return_value=_session()), \
         patch.object(svc, "deconnexion"), \
         patch.object(svc, "fetch_tips", return_value=[brut]), \
         patch.object(
             svc, "fetch_satcat",
             return_value={"25544": {"nom": "STARLINK-1234", "type": "DEBRIS"}},
         ), \
         patch.object(svc, "_charger_etat", return_value=etat), \
         patch.object(svc, "_graver_etat"), \
         patch.object(svc.discord_sender, "send_embed", side_effect=_send), \
         patch.object(svc, "planifier_prochain_passage", return_value=False), \
         patch.object(svc.db, "get_event_par_source", return_value=None), \
         patch.object(svc.db, "creer_event", return_value=42), \
         patch.object(svc.db, "enregistrer_message_discord") as trace:
        actions = svc.run_rentrees(maintenant=maintenant)
    return actions, trace


def test_visibilite_potentielle_combine_heure_soleil_et_corridor(monkeypatch):
    tip = svc.normaliser_tip(_brut(heures=5))
    satcat = {"25544": {"nom": "STARLINK-1234", "type": "DEBRIS"}}
    monkeypatch.setattr(svc, "_hauteur_soleil", lambda *args: -23.0)

    payload = svc.construire_payload(tip, satcat, "T-6h", MAINTENANT)
    valeurs = {champ["name"]: champ["value"] for champ in payload["fields"]}
    visibilite = valeurs["👁️ Visibilité potentielle"]

    assert "Heure locale (solaire) : **20h01**" in visibilite
    assert "Hauteur du Soleil : **-23°** (nuit noire)" in visibilite
    assert "~600 km de large" in visibilite
    assert "±300 km" in visibilite
    assert "orientée **SE**" in visibilite
    assert "non garantie" in visibilite


def test_heure_solaire_et_cap_de_la_trace():
    quand = MAINTENANT + timedelta(hours=5)
    tip = svc.normaliser_tip(_brut(heures=5))

    assert svc._heure_solaire_locale(45.25, quand) == "20h01"
    assert svc._heure_solaire_locale(-45.25, quand) == "13h59"
    assert round(svc._azimut_trace(tip), 1) == 140.5
    assert svc._cardinal(140.5) == "SE"


def test_visibilite_sans_coordonnees_reste_explicite():
    tip = svc.normaliser_tip(_brut(heures=5, LAT=None, LON=None, INCL=None))

    visibilite = svc._format_visibilite(tip)

    assert "Non estimée" in visibilite
    assert "non garantie" in visibilite


def test_cycle_envoie_une_fois_puis_dedoublonne_par_norad():
    etat = _etat_vide()

    actions, trace = _cycle(etat, _brut(heures=5))
    assert actions == 1
    assert etat["sent"]["25544"]["T-6h"]["message_id"] == "msg-1"
    trace.assert_called_once_with(42, "T-6h", "msg-1", "geocroiseurs")

    actions, trace = _cycle(etat, _brut(heures=5))
    assert actions == 0
    trace.assert_not_called()


def test_cycle_silencieux_a_plus_de_6h_puis_une_seule_carte():
    """Réduction du 24/11 : pas de T-24 h, pas de T-6 h + T-1 h, UNE carte."""
    etat = _etat_vide()

    actions, trace = _cycle(etat, _brut(heures=20))
    assert actions == 0
    assert etat["sent"]["25544"] == {}
    trace.assert_not_called()

    actions, _ = _cycle(
        etat, _brut(heures=20), maintenant=MAINTENANT + timedelta(hours=15)
    )
    assert actions == 1
    assert "T-6h" in etat["sent"]["25544"]

    actions, trace = _cycle(
        etat,
        _brut(heures=20),
        maintenant=MAINTENANT + timedelta(hours=15, minutes=10),
    )
    assert actions == 0
    trace.assert_not_called()


def test_fermeture_ne_degrade_pas_un_statut_terminal():
    """Cas historique 976 (STARLINK-5134) : `termine` reste `termine`."""
    etat = _etat_vide()
    etat["tips"]["25544"] = svc.normaliser_tip(_brut(heures=-50))
    etat["events"]["25544"] = 976

    with patch.object(svc.db, "get_event", return_value={
        "id": 976, "statut": "termine", "description": "Rentrée déjà close",
    }), patch.object(svc.db, "maj_event") as maj:
        svc._fermer_tips_passes(etat, MAINTENANT)

    maj.assert_not_called()
    assert "25544" not in etat["tips"]


def test_fermeture_d_une_prevision_depassee_reste_non_confirmee():
    etat = _etat_vide()
    etat["tips"]["25544"] = svc.normaliser_tip(_brut(heures=-50))
    etat["events"]["25544"] = 977

    with patch.object(svc.db, "get_event", return_value={
        "id": 977, "statut": "a_venir", "description": "Rentrée prévue",
    }), patch.object(svc.db, "maj_event") as maj:
        svc._fermer_tips_passes(etat, MAINTENANT)

    champs = maj.call_args.kwargs
    assert champs["statut"] == "passe"
    assert "non confirmée" in champs["description"]


def test_evenement_terminal_n_est_pas_rouvert_par_une_alerte_tardive():
    etat = _etat_vide()
    etat["events"]["25544"] = 976
    tip = svc.normaliser_tip(_brut(heures=5))

    with patch.object(svc.db, "get_event", return_value={
        "id": 976, "statut": "termine",
    }), patch.object(svc.db, "maj_event") as maj:
        resultat = svc._assurer_event(tip, {}, etat)

    assert resultat is None
    maj.assert_not_called()


def test_echec_discord_ne_marque_pas_le_palier():
    etat = _etat_vide()

    actions, trace = _cycle(etat, _brut(heures=5), envoyer=None)

    assert actions == 0
    assert "T-6h" not in etat["sent"]["25544"]
    trace.assert_not_called()


def test_etat_survit_a_un_aller_retour_json():
    """Les datetimes TIP doivent être gravés en ISO puis réhydratés."""
    etat = _etat_vide()
    tip = svc.normaliser_tip(_brut())
    etat["tips"]["25544"] = tip

    svc._graver_etat(etat)
    relu = svc._charger_etat()

    assert relu["tips"]["25544"]["decay_epoch"] == tip["decay_epoch"]
    assert relu["tips"]["25544"]["msg_epoch"] == tip["msg_epoch"]
    assert isinstance(relu["tips"]["25544"]["decay_epoch"], datetime)


def test_assurer_event_ecrit_un_json_sans_datetime():
    """Le vrai `db.creer_event` doit accepter les donnees_brutes du TIP."""
    etat = _etat_vide()
    tip = svc.normaliser_tip(_brut())
    satcat = {"25544": {"nom": "STARLINK-1234", "type": "DEBRIS"}}

    event_id = svc._assurer_event(tip, satcat, etat)
    event = svc.db.get_event(event_id)

    assert event["source"] == "space-track-tip"
    assert event["donnees_brutes"]["norad"] == "25544"
    assert isinstance(event["donnees_brutes"]["decay_epoch"], str)


def test_fusion_garde_le_tip_le_plus_recent_par_norad():
    etat = _etat_vide()
    ancien = _brut(heures=8, MSG_EPOCH="2026-11-22 16:25:00")
    recent = _brut(heures=5, MSG_EPOCH="2026-11-22 20:19:00")
    encore_plus_vieux = _brut(heures=12, MSG_EPOCH="2026-11-21 09:06:00")

    svc._fusionner_tips(etat, [ancien, recent, encore_plus_vieux], MAINTENANT)

    tip = etat["tips"]["25544"]
    assert tip["tip_id"] == "id-25544-5"
    assert tip["decay_epoch"] == MAINTENANT + timedelta(hours=5)


def test_satcat_est_mis_en_cache_et_reutilise():
    etat = _etat_vide()
    tip = svc.normaliser_tip(_brut())
    etat["tips"]["25544"] = tip

    with patch.object(
        svc, "fetch_satcat", return_value={"25544": {"nom": "ISS", "type": "PAYLOAD"}}
    ) as fetch:
        svc._completer_satcat(_session(), etat, etat["tips"], MAINTENANT)
        svc._completer_satcat(_session(), etat, etat["tips"], MAINTENANT)

    assert fetch.call_count == 1
    assert etat["satcat"]["25544"]["nom"] == "ISS"
    assert svc.type_objet(tip, etat["satcat"]) == "Charge utile (satellite)"


def test_client_login_tip_et_satcat(monkeypatch):
    """Vérifie les URLs et le cookie de session sans toucher Space-Track."""
    class _Reponse:
        status_code = 200
        text = "Login Success"

        def __init__(self, donnees=None):
            self._donnees = donnees or []

        def raise_for_status(self):
            return None

        def json(self):
            return self._donnees

    class _Session:
        def __init__(self):
            self.posts = []
            self.gets = []

        def post(self, url, data=None, timeout=None):
            self.posts.append((url, data))
            return _Reponse()

        def get(self, url, timeout=None):
            self.gets.append(url)
            if "/class/tip/" in url:
                return _Reponse([_brut()])
            return _Reponse([{
                "NORAD_CAT_ID": "25544",
                "OBJECT_NAME": "ISS",
                "OBJECT_TYPE": "PAYLOAD",
            }])

        def close(self):
            return None

    monkeypatch.setattr(svc.config, "SPACETRACK_IDENTITY", "identifiant-test")
    monkeypatch.setattr(svc.config, "SPACETRACK_PASSWORD", "mot-de-passe-test")
    monkeypatch.setattr(svc.requests, "Session", _Session)

    session = svc.creer_session()
    assert session.posts[0][0].endswith("/ajaxauth/login")
    assert session.posts[0][1] == {
        "identity": "identifiant-test",
        "password": "mot-de-passe-test",
    }

    tips = svc.fetch_tips(session)
    assert tips[0]["NORAD_CAT_ID"] == "25544"
    assert "/class/tip/INSERT_EPOCH/" in session.gets[0]

    satcat = svc.fetch_satcat(session, ["25544"])
    assert satcat["25544"]["nom"] == "ISS"
    assert "/class/satcat/NORAD_CAT_ID/25544/" in session.gets[-1]


def test_trouver_rentree_imminente_ignore_les_rentrees_passees_et_lointaines():
    proche = svc.normaliser_tip(_brut(norad="1", heures=5))
    loin = svc.normaliser_tip(_brut(norad="2", heures=20))
    passee = svc.normaliser_tip(_brut(norad="3", heures=-1))

    trouvee = svc.trouver_rentree_imminente(
        {"1": proche, "2": loin, "3": passee}, MAINTENANT
    )

    assert trouvee["norad"] == "1"
    assert svc.trouver_rentree_imminente({"2": loin}, MAINTENANT) is None
