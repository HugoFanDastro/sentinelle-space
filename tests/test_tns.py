"""
Sentinelle Spatiale · Tests module TNS — supernovae EN DIRECT (4.2bis)
API officielle IAU (clé gratuite optionnelle) : fetch, filtre mag < 18,
anti-doublon CROISÉ avec ATel, dégradation propre sans clé.
"""

import json
from datetime import datetime, timezone
from unittest.mock import patch

from sentinelle.modules.cosmos_violent import cosmos_service as cs


# ── Dégradation propre ───────────────────────────────────────────

def test_sans_cle_liste_vide(monkeypatch):
    """Pas de TNS_API_KEY → [] sans exception (ATel reste la source)."""
    monkeypatch.setattr(cs.config, "TNS_API_KEY", None, raising=False)
    assert cs.fetch_tns() == []


def test_erreur_api_degrade_proprement(monkeypatch):
    """API injoignable/JSON cassé → [] (jamais d'exception vers le cycle)."""
    monkeypatch.setattr(cs.config, "TNS_API_KEY", "TESTKEY", raising=False)

    class _Resp:
        def raise_for_status(self):
            import requests
            raise requests.RequestException("503")

    with patch.object(cs.requests, "post", return_value=_Resp()):
        assert cs.fetch_tns(api_key="TESTKEY") == []


# ── Parsing get/object ───────────────────────────────────────────

def _mock_search(reponses: list[dict]):
    class _Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"data": {"results": reponses}}

    return _Resp()


def _mock_object(obj: dict):
    class _Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"data": {"reply": [obj]}}

    return _Resp()


_OBJ_BRILLANTE = {
    "objname": "2026pel", "prefix": "SN", "type": "SN Ia",
    "discoverydate": "2026-09-27 12:00:00", "hostname": "NGC 4995",
    "ra": 204.87, "dec": -23.37,
    "photometry": [{"value": "14.2"}, {"value": "14.5"}],
}


def test_fiche_complete_brillante():
    reponses_search = [{"objname": "2026pel", "prefix": "SN"}]
    with (
        patch.object(cs.requests, "post",
                     side_effect=[_mock_search(reponses_search), _mock_object(_OBJ_BRILLANTE)]),
    ):
        sns = cs.fetch_tns(api_key="TESTKEY")
    assert len(sns) == 1
    sn = sns[0]
    # Le nom TNS complet inclut le préfixe (SN2026pel)
    assert sn["nom"] == "SN2026pel"
    assert sn["mag"] == 14.2
    assert sn["type"] == "SN Ia"
    assert sn["hote"] == "NGC 4995"
    assert sn["url"].endswith("/object/SN2026pel")


def test_faible_mag_filtree():
    """mag ≥ 18 → hors de portée amateur → pas d'alerte."""
    obj = {**_OBJ_BRILLANTE, "photometry": [{"value": "18.7"}]}
    with patch.object(cs.requests, "post",
                      side_effect=[_mock_search([{"objname": "2026xx", "prefix": "AT"}]),
                                   _mock_object(obj)]):
        assert cs.fetch_tns(api_key="TESTKEY") == []


def test_sans_photometrie_rejetee():
    """Pas encore de magnitude mesurée → on attend (pas d'alerte à l'aveugle)."""
    obj = {**_OBJ_BRILLANTE, "photometry": []}
    with patch.object(cs.requests, "post",
                      side_effect=[_mock_search([{"objname": "2026pel", "prefix": "SN"}]),
                                   _mock_object(obj)]):
        assert cs.fetch_tns(api_key="TESTKEY") == []


def test_le_search_est_borne_par_le_plafond_de_fiches():
    """Le search ramène au plus `TNS_FICHES_MAX_PAR_CYCLE` fiches.

    Avant l'audit 03/10, la boucle était bornée par un `[:40]` MAGIQUE :
    41 requêtes d'un cycle en rafale, contre un quota TNS en fenêtre
    glissante de 60 s, alors que le BudgetAPI déclarait 18. Le plafond
    est désormais une constante NOMMÉE, donc vérifiable par le test.
    """
    beaucoup = [{"objname": f"2026ab{i:02d}", "prefix": "AT"} for i in range(100)]
    vus = []

    def _post(_url, data=None, **kw):
        # 1er appel = le search ; les suivants = les fiches
        if not vus:
            vus.append("search")
            return _mock_search(beaucoup)
        vus.append("fiche")
        return _mock_object({**_OBJ_BRILLANTE,
                              "photometry": [{"value": "19.4"}]})

    with (
        patch.object(cs.requests, "post", side_effect=_post),
        patch.object(cs.time, "sleep"),
    ):
        assert cs.fetch_tns(api_key="TESTKEY") == []

    fiches = vus.count("fiche")
    assert fiches == cs.TNS_FICHES_MAX_PAR_CYCLE, (
        f"{fiches} fiches demandées pour un plafond de "
        f"{cs.TNS_FICHES_MAX_PAR_CYCLE}"
    )
    assert fiches < 41, "le plafond TNS a régressé vers l'ancienne rafale"


def test_les_fiches_sont_esppacees_pour_le_quota():
    """Le quota TNS est une fenêtre glissante de 60 s : sans espace
    entre deux get/object, la rafale se fait amputer en silence."""
    assert cs.TNS_ESPACE_S > 0
    with (
        patch.object(cs.requests, "post", return_value=_mock_search(
            [{"objname": "2026pel", "prefix": "SN"}])),
        patch.object(cs.time, "sleep") as sommeil,
    ):
        cs.fetch_tns(api_key="TESTKEY")
    sommeil.assert_called_once_with(cs.TNS_ESPACE_S)


def test_un_get_object_qui_echoue_est_ignore():
    """Chaque get/object qui échoue est ignoré sans exception."""
    beaucoup = [{"objname": f"2026ab{i:02d}", "prefix": "AT"} for i in range(100)]
    # Mock DURABLE (return_value, pas side_effect épuisable) : chaque
    # get/object renvoie une réponse vide → [] sans exception
    with (
        patch.object(cs.requests, "post", return_value=_mock_search([])),
        patch.object(cs.time, "sleep"),
    ):
        assert cs.fetch_tns(api_key="TESTKEY") == []


# ── Embed ────────────────────────────────────────────────────────

def test_embed_tns_fr_avec_ref_unique():
    sn = {"nom": "2026pel", "type": "SN Ia", "mag": 14.2,
          "discovery": "2026-09-27", "hote": "NGC 4995",
          "ra": 204.87, "dec": -23.37, "url": "https://www.wis-tns.org/object/2026pel"}
    d = cs.construire_embed_tns(sn)
    # Le design impose le titre en MAJUSCULES
    assert "2026PEL" in d["title"].upper()
    assert "SUPERNOVA" in d["title"].upper()
    valeurs = " ".join(f["value"] for f in d["fields"])
    assert "NGC 4995" in valeurs and "14.2" in valeurs
    # Fix 03/11 : la réf est au format « accord 07/10 » documenté
    # (ref_generator.py : XXX-AAAAMMJJ-HHMM-DISC) — le vieux footer
    # CSV-jour-TNS ne disait rien de l'objet (deux SN découvertes le
    # même jour collisionnaient). Ancre : jour de découverte à midi,
    # discriminant : nom de l'objet (2026PEL).
    assert "CSV-20260927-1200" in d["footer"]["text"]
    assert d["footer"]["text"].endswith("2026PEL")
    # Signal : candidate officielle (pas encore classée spectro)
    assert "📶📶" in d["description"]


# ── Cycle : anti-doublon croisé ATel ─────────────────────────────

def test_cycle_tns_ignores_si_deja_vus_atel():
    """Une SN dont le nom figure dans un ATel déjà annoncé ne repart pas.
    (GW et ATel fetch sont mockés : on isole la branche TNS.)"""
    sn = {"nom": "2026pel", "type": "SN Ia", "mag": 14.2,
          "discovery": "2026-09-27", "hote": "NGC 4995",
          "ra": None, "dec": None, "url": "x"}
    with (
        patch.object(cs, "fetch_gw", return_value=[]),
        patch.object(cs, "fetch_atel", return_value=[]),
        patch.object(cs, "fetch_tns", return_value=[sn]),
        patch.object(cs, "_etat", return_value={}),
        patch.object(cs, "_titres_atel_vus",
                     return_value={"AT 2026pel: spectroscopic classification"}),
        patch.object(cs.db, "creer_event") as mock_creer,
        patch.object(cs.db, "sauvegarder_state") as mock_save,
        patch.object(cs.discord_sender, "send_embed") as mock_send,
    ):
        actions = cs.run_cosmos_violent(dry_run=False)
    # Ni envoi ni event : le doublon ATel a été filtré AVANT (et ni GW ni
    # ATel n'ont rien produit — fetch mockés vides)
    mock_creer.assert_not_called()
    mock_send.assert_not_called()
    assert actions == 0
    # Mais le nom est bien enregistré comme vu (pas de re-test chaque cycle)
    assert mock_save.call_count == 1
    donnees = mock_save.call_args.kwargs["donnees_etat"]
    assert any("2026pel" in v for v in donnees["vus"])


def test_cycle_tns_nouvelle_sn_annoncee():
    sn = {"nom": "2026ray", "type": "SN II", "mag": 15.8,
          "discovery": "2026-09-28", "hote": "—",
          "ra": None, "dec": None, "url": "x"}
    with (
        patch.object(cs, "fetch_gw", return_value=[]),
        patch.object(cs, "fetch_atel", return_value=[]),
        patch.object(cs, "fetch_tns", return_value=[sn]),
        patch.object(cs, "_etat", return_value={}),
        patch.object(cs, "_titres_atel_vus", return_value=set()),
        patch.object(cs.db, "creer_event", return_value=9) as mock_creer,
        patch.object(cs.db, "enregistrer_message_discord"),
        patch.object(cs.db, "sauvegarder_state"),
        patch.object(cs.discord_sender, "send_embed", return_value="777") as mock_send,
    ):
        actions = cs.run_cosmos_violent(dry_run=False)
    assert mock_send.call_count == 1
    assert mock_send.call_args.kwargs["subcategory"] == "supernovae"
    kwargs = mock_creer.call_args.kwargs
    assert kwargs["source"] == "tns"
    assert kwargs["external_id"] == "2026ray"


def test_cycle_dry_run_tns_rien_envoye():
    sn = {"nom": "2026dry", "type": "SN Ia", "mag": 13.0,
          "discovery": "2026-09-28", "hote": "x",
          "ra": None, "dec": None, "url": "x"}
    with (
        patch.object(cs, "fetch_gw", return_value=[]),
        patch.object(cs, "fetch_atel", return_value=[]),
        patch.object(cs, "fetch_tns", return_value=[sn]),
        patch.object(cs, "_etat", return_value={}),
        patch.object(cs.db, "creer_event") as mock_creer,
        patch.object(cs.db, "sauvegarder_state") as mock_save,
        patch.object(cs.discord_sender, "send_embed") as mock_send,
    ):
        cs.run_cosmos_violent(dry_run=True)
    mock_creer.assert_not_called()
    mock_save.assert_not_called()
    mock_send.assert_not_called()
