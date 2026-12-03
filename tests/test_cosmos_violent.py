"""
Sentinelle Spatiale · Tests module COSMOS VIOLENT (4.2)
GraceDB (Production/injections/fenêtre, ADVOK non confirmation, GW,
FAR, rétractations), ATel (classification par mots-clés sur des titres
RÉELS), anti-doublon, cycles mockés.
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

from sentinelle.modules.cosmos_violent import cosmos_service as cs


# ── GraceDB ──────────────────────────────────────────────────────

def _se(
    id="S230615z", cat="Production", labels=None, age_h=24, far=1e-10,
    advok=False, gw_id=None, retracte=False, p_astro=None,
    group="CBC", pipeline="gstlal", search="AllSky", significant=None,
    classification=None, properties=None,
):
    created = (datetime.now(timezone.utc) - timedelta(hours=age_h)).strftime(
        "%Y-%m-%dT%H:%M:%S+00:00"
    )
    labels = set(labels or [])
    if advok:
        labels.add("ADVOK")
    preferred = {
        "group": group, "pipeline": pipeline, "search": search,
        "labels": sorted(labels),
    }
    if p_astro is not None:
        preferred["p_astro"] = p_astro
    if significant is not None:
        preferred["significant"] = significant
    if classification is not None:
        preferred["classification"] = classification
    if properties is not None:
        preferred["properties"] = properties
    return {
        "id": id, "created": created, "created_iso": created, "t_0": created,
        "far": far, "category": cat,
        "advok": advok or "ADVOK" in labels,
        "confirme": bool(gw_id), "gw_confirme": bool(gw_id), "gw_id": gw_id,
        "retracte": retracte,
        "voevents_verifies": True,
        "voevents_types": ["RE"] if retracte else ["PR"],
        "group": group, "pipeline": pipeline, "search": search,
        "p_astro": p_astro, "preferred_event_data": preferred,
        "classification": classification, "properties": properties,
        "significant": significant,
        "url": f"https://x/{id}", "gcn": True,
    }


def test_gw_mdc_rejete():
    """Les Mock Data Challenge (tests) ne doivent JAMAIS alerter."""
    from sentinelle.modules.cosmos_violent.cosmos_service import GW_CATEGORIES
    assert "MDC" not in GW_CATEGORIES
    assert "Production" in GW_CATEGORIES


def test_gw_est_alerter_fenetre():
    recent = _se(age_h=12)
    vieux = _se(id="S20200101a", age_h=24 * 10)
    assert cs._gw_est_alerter(recent, set())
    assert not cs._gw_est_alerter(vieux, set())
    # Déjà vu → non
    assert not cs._gw_est_alerter(recent, {recent["id"]})


def test_embed_gw_advok_n_est_pas_une_confirmation():
    d_advok = cs.construire_embed_gw(_se(advok=True))
    texte = d_advok["description"] + str(d_advok["fields"])
    assert "suivi EM approuvé" in texte
    assert "pas une confirmation" in texte
    assert "vérifié" not in texte.lower()


def test_embed_gw_gw_id_est_confirmation_gracedb_pas_publication():
    d = cs.construire_embed_gw(_se(gw_id="GW260928A"))
    texte = d["description"] + str(d["fields"])
    assert "confirmé GW par GraceDB" in texte
    assert "résultat scientifique publié" in texte
    assert "pas une découverte" not in texte.lower()


def test_embed_gw_far_lisible_et_unite():
    d = cs.construire_embed_gw(_se(far=1e-11))
    noms = [f["name"] for f in d["fields"]]
    valeurs = str(d["fields"])
    assert any("Taux de fausses alarmes" in nom for nom in noms)
    assert "Hz" in valeurs
    assert "CBC / gstlal / AllSky" in valeurs
    assert "ans" in valeurs
    assert "probabilité" not in valeurs.lower()


def test_date_gps_grace_t0_est_convertie_sans_dependance():
    assert cs._date_gw(0).strftime("%Y-%m-%d") == "1980-01-06"
    assert cs._date_gw(1422912348.438965).strftime("%Y-%m-%d") == "2025-02-06"


def test_date_gps_pres_de_minuit_utc_et_conversion_paris():
    """Une conversion GPS naïve se trompe de 18 s et peut changer le jour.

    1419724813 correspond à 2024-12-31 23:59:55 UTC (GPS = TAI − 19 s,
    TAI − UTC = 37 s fin 2024). L'addition naïve « époque + secondes »
    donnerait 2025-01-01 00:00:13 UTC, donc le mauvais jour.
    """
    date = cs._date_gw(1419724813.0)
    assert date is not None
    assert date.strftime("%Y-%m-%d %H:%M:%S") == "2024-12-31 23:59:55"
    from zoneinfo import ZoneInfo
    paris = date.astimezone(ZoneInfo("Europe/Paris"))
    assert paris.strftime("%Y-%m-%d %H:%M:%S") == "2025-01-01 00:59:55"


def test_far_zero_absent_negatif_non_fini_ne_divise_jamais():
    assert "non fourni" in cs._far_texte(None)
    assert "non valide" in cs._far_texte("ko")
    assert "non valide" in cs._far_texte(-1e-9)
    assert "non valide" in cs._far_texte(float("inf"))
    assert "non valide" in cs._far_texte(float("nan"))
    zero = cs._far_texte(0.0)
    assert "0 Hz" in zero and "certitude" in zero


def test_far_limite_superieure_est_qualifiee_comme_telle():
    texte = cs._far_texte(1.2e-9, True)
    assert texte.startswith("≤ ")
    assert "limite supérieure" in texte
    assert "mesure exacte" in texte


def test_classification_probabiliste_originale_et_dominante_non_certaine():
    d = cs.construire_embed_gw(_se(p_astro={"BBH": 0.72, "Terrestrial": 0.28}))
    texte = str(d["fields"])
    assert "BBH 72 %" in texte and "Terrestrial 28 %" in texte
    assert "plus probable : BBH" in texte
    assert "pas une nature confirmée" in texte
    assert "fusion certaine" not in texte.lower()


def test_classification_absente_ou_incomplete_n_invente_rien():
    d = cs.construire_embed_gw(_se(p_astro={"BNS": 0.4}))
    assert "BNS 40 %" in str(d["fields"])
    d_abs = cs.construire_embed_gw(_se(labels={"PASTRO_READY"}))
    assert "non exposées" in str(d_abs["fields"])
    assert "BBH" not in str(d_abs["fields"])


def test_p_astro_scalaire_est_global_et_pas_une_classification():
    d = cs.construire_embed_gw(_se(p_astro=0.91))
    texte = str(d["fields"])
    assert "p_astro = 91.0 %" in texte
    assert "probabilité astrophysique globale" in texte
    assert "catégorie la plus probable" not in texte
    assert "non exposée" in texte


def test_classification_utilise_le_contrat_et_p_astro_reste_separe():
    d = cs.construire_embed_gw(_se(
        p_astro=0.91,
        classification={"BBH": 0.72, "Terrestrial": 0.28},
    ))
    texte = str(d["fields"])
    assert "BBH 72 %" in texte and "Terrestrial 28 %" in texte
    assert "somme ≈ 1" in texte
    assert "p_astro = 91.0 %" in texte


def test_classification_partielle_non_normalisee_et_invalides_ignorees():
    d = cs.construire_embed_gw(_se(classification={
        "BNS": 0.4, "BBH": None, "NSBH": 1.4, "Terrestrial": True,
    }))
    texte = str(d["fields"])
    assert "BNS 40 %" in texte
    assert "somme 0.400" in texte
    assert "aucune renormalisation" in texte
    assert "3 valeur(s) invalide(s)" in texte


def test_proprietes_probabilistes_conditionnelles_affichees():
    d = cs.construire_embed_gw(_se(properties={
        "HasNS": 0.95, "HasRemnant": 0.91, "HasSSH": float("nan"),
    }))
    texte = str(d["fields"])
    assert "Propriétés conditionnelles" in texte
    assert "HasNS 95 %" in texte
    assert "1 valeur(s) invalide(s)" in texte


def test_distance_absente_et_localisation_probabiliste():
    d = cs.construire_embed_gw(_se())
    noms = [f["name"] for f in d["fields"]]
    assert not any("Distance" in nom for nom in noms)
    localisation = next(f["value"] for f in d["fields"] if "Localisation" in f["name"])
    assert "HEALPix" in localisation and "aucune coordonnée ponctuelle" in localisation


def test_embed_gw_retracte_ne_plus_actif():
    d = cs.construire_embed_gw(_se(retracte=True))
    texte = d["description"] + str(d["fields"])
    assert "RÉTRACTÉ" in texte
    assert "ne doit plus être présenté comme un candidat actif" in texte


def test_gw_est_alerter_refuse_retracte():
    assert not cs._gw_est_alerter(_se(retracte=True), set())
    assert not cs._gw_est_alerter(_se(), {_se()["id"]})


def test_fetch_gw_filtre_injections_et_lit_retractation():
    """Production seulement, labels INJ/HWINJ et pipeline d'injection exclus."""
    created = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    commun = {"created": created, "t_0": created, "far": 1e-9, "labels": []}
    superevents = [
        {"superevent_id": "S260928a", "category": "Production", **commun},
        {"superevent_id": "TS260928a", "category": "Test", **commun},
        {"superevent_id": "MS260928a", "category": "MDC", **commun},
        {"superevent_id": "S260928b", "category": "Production",
         **commun, "labels": ["INJ"]},
        {"superevent_id": "S260928c", "category": "Production",
         **commun, "labels": ["HWINJ_1"]},
    ]
    liste = MagicMock()
    liste.raise_for_status.return_value = None
    liste.json.return_value = {"superevents": superevents}
    voe = MagicMock()
    voe.raise_for_status.return_value = None
    voe.json.return_value = {"voevents": [{"voevent_type": "RE"}]}
    with patch.object(cs.requests, "get", side_effect=[liste, voe]) as mock_get:
        resultat = cs.fetch_gw(etat={})
    # Le filtre doit être SERVEUR : sinon les MDC remplissent la page.
    assert mock_get.call_args_list[0].kwargs["params"]["query"] == (
        "category: Production"
    )
    assert [se["id"] for se in resultat] == ["S260928a"]
    assert resultat[0]["retracte"] is True
    assert resultat[0]["gw_confirme"] is False


def test_voevents_rotation_priorise_nouveaux_puis_plus_anciens_controles():
    resultats = [
        {
            "id": f"S260928{i}", "recent": True,
            "created": f"2026-09-28T00:0{i}:00+00:00",
        }
        for i in range(10)
    ]
    vus = {f"S260928{i}" for i in range(8)}
    controles = {
        f"S260928{i}": f"2026-11-29T0{i}:00:00+00:00" for i in range(8)
    }

    selection = cs._voevents_a_controler(resultats, vus, controles)

    assert selection == {"S2609288", "S2609289", *{f"S260928{i}" for i in range(6)}}
    assert len(selection) == cs.GW_VOEVENTS_MAX_PAR_CYCLE


def test_voevents_rotation_garde_un_nouveau_candidat_prioritaire():
    resultats = [
        {"id": f"S260928{i}", "recent": True, "created": f"2026-09-28T00:0{i}:00+00:00"}
        for i in range(9)
    ]
    vus = {f"S260928{i}" for i in range(8)}
    controles = {f"S260928{i}": "2026-11-20T00:00:00+00:00" for i in range(8)}

    selection = cs._voevents_a_controler(resultats, vus, controles)

    assert "S2609288" in selection
    assert len(selection) == 8


def test_cycle_retractation_une_seule_fois_et_jamais_candidat():
    se = _se(id="S260928a", retracte=True)
    etat = {"vus": ["S260928a"], "annonces": {"S260928a": 0}}
    with (
        patch.object(cs, "fetch_gw", return_value=[se]),
        patch.object(cs, "fetch_atel", return_value=[]),
        patch.object(cs, "_etat", return_value=etat),
        patch.object(cs.db, "get_event_par_source", return_value={"id": 55}),
        patch.object(cs, "notifier_mise_a_jour") as mock_maj,
        patch.object(cs.db, "creer_event") as mock_creer,
        patch.object(cs.discord_sender, "send_embed") as mock_send,
        patch.object(cs, "_sauver_etat") as mock_save,
    ):
        actions = cs.run_cosmos_violent(dry_run=False)
    assert actions == 1
    assert "RÉTRACTÉ" in mock_maj.call_args.kwargs["resume"]
    mock_creer.assert_not_called()
    mock_send.assert_not_called()
    donnees = next(
        appel.args[1] for appel in mock_save.call_args_list
        if "retractes" in appel.args[1]
    )
    assert "S260928a" in donnees["retractes"]
    assert "S260928a" in donnees["retractations_annoncees"]

    etat_apres = {
        "vus": ["S260928a"],
        "annonces": {"S260928a": 0},
        "retractes": ["S260928a"],
        "retractations_annoncees": ["S260928a"],
    }
    with (
        patch.object(cs, "fetch_gw", return_value=[se]),
        patch.object(cs, "fetch_atel", return_value=[]),
        patch.object(cs, "_etat", return_value=etat_apres),
        patch.object(cs.db, "get_event_par_source", return_value={"id": 55}),
        patch.object(cs, "notifier_mise_a_jour") as mock_maj,
        patch.object(cs.db, "creer_event") as mock_creer,
        patch.object(cs.discord_sender, "send_embed") as mock_send,
    ):
        assert cs.run_cosmos_violent(dry_run=False) == 0
    mock_maj.assert_not_called()
    mock_creer.assert_not_called()
    mock_send.assert_not_called()


def test_echec_rectification_retractation_est_repris_au_cycle_suivant():
    se = _se(id="S260928a", retracte=True)
    etat_avant = {
        "vus": ["S260928a"], "annonces": {"S260928a": 0},
        "retractes": [], "retractations_annoncees": [],
    }
    with (
        patch.object(cs, "fetch_gw", return_value=[se]),
        patch.object(cs, "fetch_atel", return_value=[]),
        patch.object(cs, "_etat", return_value=etat_avant),
        patch.object(cs.db, "get_event_par_source", return_value={"id": 55}),
        patch.object(cs, "notifier_mise_a_jour", return_value=False) as mock_maj,
        patch.object(cs, "_sauver_etat") as mock_save,
    ):
        assert cs.run_cosmos_violent(dry_run=False) == 0
    assert mock_maj.called
    donnees = next(
        appel.args[1] for appel in mock_save.call_args_list
        if "retractes" in appel.args[1]
    )
    assert "S260928a" in donnees["retractes"]
    assert "S260928a" not in donnees["retractations_annoncees"]

    etat_apres = {
        "vus": ["S260928a"], "annonces": {"S260928a": 0},
        "retractes": ["S260928a"], "retractations_annoncees": [],
    }
    with (
        patch.object(cs, "fetch_gw", return_value=[se]),
        patch.object(cs, "fetch_atel", return_value=[]),
        patch.object(cs, "_etat", return_value=etat_apres),
        patch.object(cs.db, "get_event_par_source", return_value={"id": 55}),
        patch.object(cs, "notifier_mise_a_jour", return_value=True) as mock_maj,
        patch.object(cs, "_sauver_etat") as mock_save,
    ):
        assert cs.run_cosmos_violent(dry_run=False) == 1
    assert mock_maj.called
    donnees = next(
        appel.args[1] for appel in mock_save.call_args_list
        if "retractes" in appel.args[1]
    )
    assert "S260928a" in donnees["retractations_annoncees"]


def test_retractes_et_annonces_ne_sont_pas_tronques_a_200():
    """Une rétractation ancienne ne doit jamais être oubliée ni réannoncée."""
    se = _se(id="S260999a", retracte=True)
    anciens = [f"S25{i:05d}" for i in range(250)]
    etat = {
        "vus": ["S260999a"], "annonces": {"S260999a": 0},
        "retractes": anciens,
        "retractations_annoncees": anciens,
    }
    with (
        patch.object(cs, "fetch_gw", return_value=[se]),
        patch.object(cs, "fetch_atel", return_value=[]),
        patch.object(cs, "_etat", return_value=etat),
        patch.object(cs.db, "get_event_par_source", return_value={"id": 55}),
        patch.object(cs, "notifier_mise_a_jour", return_value=True),
        patch.object(cs, "_sauver_etat") as mock_save,
    ):
        cs.run_cosmos_violent(dry_run=False)
    donnees = next(
        appel.args[1] for appel in mock_save.call_args_list
        if "retractes" in appel.args[1]
    )
    assert "S260999a" in donnees["retractes"]
    assert len(donnees["retractes"]) == 251
    assert len(donnees["retractations_annoncees"]) == 251


def test_ancienne_notice_apres_retractation_ne_rediffuse_pas():
    """Un payload plus ancien (retracte=False) ne doit pas ressusciter le
    candidat : l'état `retractes` fait foi."""
    se = _se(id="S260928a", retracte=False)
    etat = {
        "vus": ["S260928a"], "annonces": {"S260928a": 0},
        "retractes": ["S260928a"],
        "retractations_annoncees": ["S260928a"],
    }
    with (
        patch.object(cs, "fetch_gw", return_value=[se]),
        patch.object(cs, "fetch_atel", return_value=[]),
        patch.object(cs, "_etat", return_value=etat),
        patch.object(cs, "notifier_mise_a_jour") as mock_maj,
        patch.object(cs.db, "creer_event") as mock_creer,
        patch.object(cs.discord_sender, "send_embed") as mock_send,
        patch.object(cs, "_sauver_etat"),
    ):
        assert cs.run_cosmos_violent(dry_run=False) == 0
    mock_maj.assert_not_called()
    mock_creer.assert_not_called()
    mock_send.assert_not_called()


def test_disparition_de_liste_n_est_pas_une_retractation():
    with (
        patch.object(cs, "fetch_gw", return_value=[]),
        patch.object(cs, "fetch_atel", return_value=[]),
        patch.object(cs, "_etat", return_value={
            "vus": ["S260928a"], "annonces": {"S260928a": 0},
        }),
        patch.object(cs, "notifier_mise_a_jour") as mock_maj,
        patch.object(cs, "_sauver_etat") as mock_save,
    ):
        assert cs.run_cosmos_violent(dry_run=False) == 0
    mock_maj.assert_not_called()
    # L'état peut être réécrit, mais AUCUNE rétractation n'est inventée.
    assert any(
        "retractes" in appel.args[1] and appel.args[1]["retractes"] == []
        for appel in mock_save.call_args_list
    )


def test_advok_seul_sur_event_deja_vu_ne_declenche_pas_de_maj():
    se = _se(id="S260928a", advok=True)
    with (
        patch.object(cs, "fetch_gw", return_value=[se]),
        patch.object(cs, "fetch_atel", return_value=[]),
        patch.object(cs, "_etat", return_value={
            "vus": ["S260928a"], "annonces": {"S260928a": 0},
        }),
        patch.object(cs, "notifier_mise_a_jour") as mock_maj,
        patch.object(cs, "_sauver_etat"),
        patch.object(cs.discord_sender, "send_embed") as mock_send,
    ):
        assert cs.run_cosmos_violent(dry_run=False) == 0
    mock_maj.assert_not_called()
    mock_send.assert_not_called()


def test_gw_id_sur_event_deja_vu_declenche_une_maj_qualifiee():
    se = _se(id="S260928a", gw_id="GW260928A")
    with (
        patch.object(cs, "fetch_gw", return_value=[se]),
        patch.object(cs, "fetch_atel", return_value=[]),
        patch.object(cs, "_etat", return_value={
            "vus": ["S260928a"], "annonces": {"S260928a": 0},
        }),
        patch.object(cs.db, "get_event_par_source", return_value={"id": 55}),
        patch.object(cs, "notifier_mise_a_jour") as mock_maj,
        patch.object(cs.db, "creer_event") as mock_creer,
        patch.object(cs, "_sauver_etat"),
    ):
        assert cs.run_cosmos_violent(dry_run=False) == 1
    assert "identifiant GW" in mock_maj.call_args.kwargs["resume"]
    mock_creer.assert_not_called()


# ── ATel : classification sur titres RÉELS (observés aujourd'hui) ─

def test_classer_titres_reels():
    cas = [
        ("AT 2026aabo (ZTF26abramlb, ATLAS26kqn): a bright nova candidate in M31", "nova"),
        ("MACE detection of a strong VHE gamma-ray flare from NGC 1275", "flare VHE"),
        ("Spectroscopic Classification of Supernova 2026pel", "supernova"),
        ("OAUNI photometry of SN 2026pel", "supernova"),
        ("Detection of a gamma-ray burst GRB 260928A by Swift", "sursaut gamma"),
    ]
    for titre, attendu in cas:
        classe = cs.classer_atel(titre)
        assert classe is not None, f"raté : {titre}"
        assert classe[0] == attendu, f"{titre} → {classe[0]} != {attendu}"


def test_classer_ignore_le_bruit():
    for titre in (
        "NGC 1275: Upper limits from a neutrino search with IceCube",
        "The Narrow-line Seyfert 1 galaxy Mkn 335 in its brighest X-ray state",
        "Detection of high activity from repeating FRB 20121102A at L-band",
    ):
        assert cs.classer_atel(titre) is None, f"faux positif : {titre}"


def test_embed_atel():
    item = {"tel": 17415, "titre": "AT 2026aabo: a bright nova candidate in M31"}
    embed = cs.construire_embed_atel(item, "nova", "📶📶")  # embed SEUL (contrat)
    assert "ATel #17415" in str(embed.get("fields", ""))
    assert "nova candidate" in embed["title"].lower()


# ── Cycles mockés ────────────────────────────────────────────────

def test_cycle_gw_alerte_et_memoire():
    se = _se(id="S260928a", labels={"ADVOK"})
    with (
        patch.object(cs, "fetch_gw", return_value=[se]),
        patch.object(cs, "fetch_atel", return_value=[]),
        patch.object(cs, "_etat", return_value={}),
        patch.object(cs.db, "creer_event", return_value=1) as mock_creer,
        patch.object(cs.db, "enregistrer_message_discord"),
        patch.object(cs, "_sauver_etat") as mock_save,
        patch.object(cs.discord_sender, "send_embed", return_value="666") as mock_send,
    ):
        actions = cs.run_cosmos_violent(dry_run=False)
    assert actions == 1
    mock_send.assert_called_once()
    kwargs = mock_creer.call_args.kwargs
    assert kwargs["source"] == "gracedb"
    assert kwargs["external_id"] == "S260928a"
    # Mémoire remplie
    donnees = mock_save.call_args.args[1]
    assert "S260928a" in donnees["vus"]


def test_cycle_gw_doublon():
    se = _se(id="S260928a")
    with (
        patch.object(cs, "fetch_gw", return_value=[se]),
        patch.object(cs, "fetch_atel", return_value=[]),
        patch.object(cs, "_etat", return_value={"vus": ["S260928a"]}),
        patch.object(cs.db, "creer_event") as mock_creer,
        patch.object(cs.discord_sender, "send_embed") as mock_send,
    ):
        actions = cs.run_cosmos_violent(dry_run=False)
    assert actions == 0
    mock_creer.assert_not_called()
    mock_send.assert_not_called()


def test_cycle_atel_nova_reelle():
    item = {"tel": 17415, "titre": "AT 2026aabo (ZTF26abramlb): a bright nova candidate in M31"}
    with (
        patch.object(cs, "fetch_gw", return_value=[]),
        patch.object(cs, "fetch_atel", return_value=[item]),
        patch.object(cs, "_etat", return_value={}),
        patch.object(cs.db, "creer_event", return_value=2) as mock_creer,
        patch.object(cs.db, "enregistrer_message_discord"),
        patch.object(cs, "_sauver_etat") as mock_save,
        patch.object(cs.discord_sender, "send_embed", return_value="667") as mock_send,
    ):
        actions = cs.run_cosmos_violent(dry_run=False)
    assert actions == 1
    kwargs = mock_creer.call_args.kwargs
    assert kwargs["source"] == "atel"
    assert kwargs["external_id"] == "17415"
    donnees = mock_save.call_args.args[1]
    assert 17415 in donnees["vus"]


def test_cycle_atel_garde_le_titre_complet_en_bdd():
    """Retour 09/11 (ATel #18146) : le titre BDD coupé à 80 caractères
    laissait le public sur « SN … », sans le nom 2026sqf."""
    titre_fr = (
        "Détection par XMM-Newton d'une émission de rayons X durs "
        "provenant de la SN 2026sqf de type Ia-CSM proche"
    )
    item = {
        "tel": 18146,
        "titre": (
            "XMM-Newton detection of hard X-ray emission from the nearby "
            "Type Ia-CSM SN 2026sqf"
        ),
    }
    with (
        patch.object(cs, "fetch_gw", return_value=[]),
        patch.object(cs, "fetch_atel", return_value=[item]),
        patch.object(cs, "_etat", return_value={}),
        patch.object(cs, "_traduire_titres_atel", return_value={18146: titre_fr}),
        patch.object(cs, "fetch_atel_body", return_value=""),
        patch.object(cs, "fetch_tns", return_value=[]),
        patch.object(cs.db, "creer_event", return_value=2) as mock_creer,
        patch.object(cs.db, "enregistrer_message_discord"),
        patch.object(cs, "_sauver_etat"),
        patch.object(cs.discord_sender, "send_embed", return_value="667"),
    ):
        actions = cs.run_cosmos_violent(dry_run=False)

    assert actions == 1
    assert mock_creer.call_args.kwargs["titre"] == titre_fr
    assert "SN 2026sqf" in mock_creer.call_args.kwargs["titre"]


def test_cycle_dry_run_rien_envoye():
    se = _se(id="S260928a")
    item = {"tel": 17416, "titre": "Spectroscopic Classification of Supernova 2026xyz"}
    with (
        patch.object(cs, "fetch_gw", return_value=[se]),
        patch.object(cs, "fetch_atel", return_value=[item]),
        patch.object(cs, "_etat", return_value={}),
        patch.object(cs.db, "creer_event") as mock_creer,
        patch.object(cs, "_sauver_etat") as mock_save,
        patch.object(cs.discord_sender, "send_embed") as mock_send,
    ):
        actions = cs.run_cosmos_violent(dry_run=True)
    assert actions == 2  # GW + supernova
    mock_creer.assert_not_called()
    mock_save.assert_not_called()
    mock_send.assert_not_called()


def test_tronquer_coupe_au_mot():
    """Retour récap 00h00 : « ...de très haute énergie pr » coupé en plein
    mot. Contrat : coupe au dernier mot complet + « … »."""
    from sentinelle.modules.cosmos_violent.cosmos_service import tronquer

    long = "Détection par MACE d'une forte éruption de rayons gamma de très haute énergie protonique observée au Tibet"
    r = tronquer(long, 80)
    assert r.endswith(" …")  # espace + suspension : coupe au mot complet
    assert len(r) <= 80
    assert r.startswith("Détection")
    assert tronquer("Court titre", 80) == "Court titre"
    assert tronquer("", 80) == ""
    assert tronquer(None, 80) == ""


def test_titre_event_limite_propre():
    """Le titre stocké en BDD (repris au récap) ne coupe plus en plein mot."""
    from sentinelle.modules.cosmos_violent.cosmos_service import (
        ATEL_TITRE_MAX,
        tronquer,
    )

    long = (
        "Détection par XMM-Newton d'une émission de rayons X durs "
        "provenant de la SN 2026sqf de type Ia-CSM proche"
    )
    titre = tronquer(f"{long} {long}", ATEL_TITRE_MAX)
    assert len(titre) <= ATEL_TITRE_MAX
    assert titre.endswith(" …")


def test_gw_api_injoignable_degrade_proprement():
    """GraceDB tombe → ATel continue (isolation des sources)."""
    import requests as rq

    with (
        patch.object(cs, "fetch_gw", side_effect=rq.RequestException("timeout")),
        patch.object(cs, "fetch_atel", return_value=[]),
        patch.object(cs, "_etat", return_value={}),
    ):
        actions = cs.run_cosmos_violent(dry_run=False)
    assert actions == 0  # pas de crash, ATel vide → 0


# ── Galaxie hôte (retour 12/11, ATel #18151) ────────────────────

def test_extraire_galaxie_hote_du_corps_atel():
    """ATel #18151 : « discovered by ATLAS in NGC 1433 » est dans le
    corps, pas dans le titre ; #18148 la porte dans son titre."""
    corps = (
        "<p>We report a radio observation ... of the nearby Type Ia "
        "SN 2026ahvu (z=0.003589; ~9 Mpc), discovered by ATLAS "
        "in NGC 1433 on MJD = 61346.18 (2026-11-02.18).</p>"
    )
    assert cs._extraire_galaxie_hote(corps) == "NGC 1433"
    assert cs._extraire_galaxie_hote("", "X-ray ... in NGC 1433") == "NGC 1433"
    assert cs._extraire_galaxie_hote("host galaxy M31") == "M31"
    assert cs._extraire_galaxie_hote("aucune galaxie ici") is None


def test_embed_atel_affiche_la_galaxie_hote():
    item = {"tel": 18151, "titre": "Radio non-detection of nearby Type Ia SN 2026ahvu"}
    embed = cs.construire_embed_atel(
        item, "supernova", "📶📶📶", galaxie_hote="NGC 1433"
    )
    champs = {f["name"]: f["value"] for f in embed["fields"]}
    assert champs["🌌 Galaxie hôte"] == "NGC 1433"


def test_cycle_atel_stocke_la_galaxie_hote():
    """La carte publique relit donnees_brutes : la galaxie hôte doit y
    être stockée, pas seulement affichée sur le message privé."""
    item = {"tel": 18151, "titre": "Radio non-detection of nearby Type Ia SN 2026ahvu"}
    corps = (
        "<p>... discovered by ATLAS in NGC 1433 on MJD = 61346.18 "
        "(2026-11-02.18).</p>"
    )
    with (
        patch.object(cs, "fetch_gw", return_value=[]),
        patch.object(cs, "fetch_atel", return_value=[item]),
        patch.object(cs, "fetch_tns", return_value=[]),
        patch.object(cs, "fetch_atel_body", return_value=corps),
        patch.object(cs, "_traduire_titres_atel", return_value={}),
        patch.object(cs, "_etat", return_value={}),
        patch.object(cs.db, "creer_event", return_value=3) as mock_creer,
        patch.object(cs.db, "enregistrer_message_discord"),
        patch.object(cs, "_sauver_etat"),
        patch.object(cs.discord_sender, "send_embed", return_value="668"),
    ):
        actions = cs.run_cosmos_violent(dry_run=False)

    assert actions == 1
    donnees = mock_creer.call_args.kwargs["donnees_brutes"]
    assert donnees["galaxie_hote"] == "NGC 1433"
