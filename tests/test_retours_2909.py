"""
Sentinelle Spatiale · Tests RETURN UTILISATEUR 29/09
Traduction FR ATel (cosmos violent), journal spatial (salon + gabarit),
blocs exoplanètes par planète vedette, sous-catégorie agence missions,
notifications silencieuses, mise à jour comètes.
"""

import json
from unittest.mock import MagicMock, patch

from sentinelle.modules.cosmos_violent import cosmos_service as cs
from sentinelle.modules.exoplanetes import exoplanetes_service as xs
from sentinelle.modules.missions import missions_service as ms
from sentinelle.modules.actus import actus_service as asv


# ── Cosmos violent : traduction FR des titres ATel ───────────────

def test_traduction_atel_reponse_json():
    items = [
        {"tel": 18064, "titre": "MACE detection of a strong VHE gamma-ray flare"},
        {"tel": 18027, "titre": "A bright nova candidate in M31"},
    ]
    reponse = json.dumps({
        "18064": "Détection MACE d'une forte éruption gamma TGE",
        "18027": "Une candidate nova brillante dans M31",
    })
    mock_service = MagicMock()
    mock_service.client.models.generate_content.return_value = MagicMock(text=reponse)
    mock_service.MODELS = ["gemini-3.8-flash"]
    with patch.object(cs.gemini_utils, "_gemini_service", return_value=mock_service):
        trad = cs._traduire_titres_atel(items)
    assert trad[18064].startswith("Détection MACE")
    assert "M31" in trad[18027]  # les désignations sont préservées


def test_traduction_atel_sans_gemini_titres_bruts():
    """Pas de clé / saturation → dict vide → titres anglais affichés."""
    with patch.object(cs.gemini_utils, "_gemini_service", return_value=None):
        assert cs._traduire_titres_atel([{"tel": 1, "titre": "x"}]) == {}


def test_embed_atel_utilise_titre_fr_et_garde_source_en():
    item = {"tel": 18064, "titre": "MACE detection of a strong VHE gamma-ray flare"}
    embed = cs.construire_embed_atel(
        item, "flare VHE", "📶📶",
        titre_fr="Détection MACE d'une forte éruption gamma depuis NGC 1275",
    )
    assert "DÉTECTION MACE" in embed["title"].upper()
    # Traçabilité : le titre original reste dans la Source
    src = next(f["value"] for f in embed["fields"] if "Source" in f["name"])
    assert "ATel #18064" in src and "MACE" in src


def test_embed_atel_nom_galaxie_pas_tronque():
    """Retour 02/10 (ATel #18060) : le titre s'affichait « radiogalaxie NGC … »
    (coupé PILE avant le nom de la galaxie par la limite de 110) et la
    Source coupait « NGC » en plein mot ([:80]). La provenance doit rester
    lisible : le titre FR comme la Source montrent « NGC 1275 » en entier."""
    item = {
        "tel": 18060,
        "titre": "Detection of an exceptionally bright VHE gamma-ray flare "
                 "from the radiogalaxy NGC 1275",
    }
    titre_fr = (
        "Détection d'une éruption gamma de très haute énergie "
        "exceptionnellement brillante de la radiogalaxie NGC 1275"
    )
    embed = cs.construire_embed_atel(item, "flare VHE", "📶📶", titre_fr=titre_fr)
    assert "NGC 1275" in embed["title"].upper()
    assert "NGC …" not in embed["title"]
    src = next(f["value"] for f in embed["fields"] if "Source" in f["name"])
    assert "NGC 1275" in src                      # plus de coupe en plein mot
    assert len(embed["title"]) <= 256             # contrat Discord (titre)


def test_embed_atel_tres_long_titre_tronque_au_mot_complet():
    """Titre FR dépassant le plafond (190) : tronqué au dernier mot COMPLET
    avec « … », jamais en plein mot, et le titre final reste sous la limite
    Discord de 256 (emoji + séparateur + libellé de type inclus)."""
    item = {"tel": 18099, "titre": "Long english title " * 20}
    titre_fr = "Détection d'une nova " + "exceptionnellement brillante " * 15
    embed = cs.construire_embed_atel(item, "nova", "📶📶", titre_fr=titre_fr)
    designation = next(
        f["value"] for f in embed["fields"] if "Désignation" in f["name"]
    )
    assert designation.endswith(" …")
    # le texte conservé est un préfixe du titre FR finissant sur un mot entier
    assert titre_fr.startswith(designation[:-2].rstrip())
    assert len(embed["title"]) <= 256


def test_fetch_atel_titres_longs_non_coupees():
    """La liste ATel doit restituer les titres longs EN ENTIER (l'ancien
    regex s'arrêtait à 160 caractères, coupant silencieusement le nom de
    l'objet — utilisé par la classification, la traduction et la Source)."""
    titre_long = "Detection of a very unusual transient event " * 5  # 225 car.
    faux_html = f'<a href="?read=18099">{titre_long}</a>'
    resp = MagicMock()
    resp.status_code = 200
    resp.text = faux_html
    resp.raise_for_status.return_value = None
    with patch.object(cs.requests, "get", return_value=resp):
        items = cs.fetch_atel()
    assert items[0]["tel"] == 18099
    assert items[0]["titre"] == titre_long.strip()


# ── Cosmos violent : MAJ d'une GW passée en "vérifié" ────────────

def test_cycle_gw_verification_declenche_maj():
    """GW annoncée candidate → re-vue avec un identifiant GW → PATCH + annonce."""
    from datetime import datetime, timedelta, timezone as tz
    se = {
        "id": "S260928a", "created": datetime.now(tz.utc).strftime("%Y-%m-%dT%H:%M:%S"),
        "created_iso": datetime.now(tz.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00"),
        "far": 1e-10, "advok": False, "confirme": True,
        "gw_confirme": True, "gw_id": "GW260928A", "retracte": False,
        "url": "x", "gcn": True,
    }
    # NB : _etat retourne DÉJÀ donnees_etat (pas le state complet)
    etat = {"vus": ["S260928a"], "annonces": {"S260928a": 0}}
    with (
        patch.object(cs, "fetch_gw", return_value=[se]),
        patch.object(cs, "fetch_atel", return_value=[]),
        patch.object(cs, "_etat", return_value=etat),
        patch.object(cs.db, "get_event_par_source", return_value={"id": 55}),
        patch.object(cs, "notifier_mise_a_jour") as mock_maj,
        patch.object(cs.db, "creer_event", return_value=55) as mock_creer,
        patch.object(cs.db, "enregistrer_message_discord"),
        patch.object(cs.db, "sauvegarder_state"),
        patch.object(cs.discord_sender, "send_embed", return_value="666") as mock_send,
    ):
        actions = cs.run_cosmos_violent(dry_run=False)
    assert actions == 1
    mock_maj.assert_called_once()
    kwargs = mock_maj.call_args.kwargs
    assert "identifiant GW" in kwargs["resume"]
    assert "S260928a" in kwargs["objet"]
    mock_creer.assert_not_called()  # pas de NOUVELLE annonce publique
    mock_send.assert_not_called()


def test_cycle_gw_deja_verifie_pas_de_maj():
    """Annoncée déjà confirmée GW (migration annonces=1) → aucune action."""
    se = {"id": "S260928a", "created": "2026-09-28T12:00:00", "far": 1e-10,
          "advok": False, "confirme": True, "gw_confirme": True,
          "gw_id": "GW260928A", "retracte": False, "url": "x", "gcn": True}
    etat = {"vus": ["S260928a"], "annonces": {"S260928a": 1}}
    with (
        patch.object(cs, "fetch_gw", return_value=[se]),
        patch.object(cs, "fetch_atel", return_value=[]),
        patch.object(cs, "_etat", return_value=etat),
        patch.object(cs, "notifier_mise_a_jour") as mock_maj,
        patch.object(cs.db, "sauvegarder_state"),
    ):
        assert cs.run_cosmos_violent(dry_run=False) == 0
    mock_maj.assert_not_called()


def test_cycle_gw_migration_anciens_events():
    """Vus AVANT la fonctionnalité (pas de clé 'annonces') → ils sont
    considérés comme déjà annoncés dans leur état → PAS de fausse MAJ."""
    se = {"id": "S230615z", "created": "2026-09-28T12:00:00", "far": 1e-10,
          "advok": False, "confirme": True, "gw_confirme": True,
          "gw_id": "GW230615A", "retracte": False, "url": "x", "gcn": True}
    etat = {"vus": ["S230615z"]}
    with (
        patch.object(cs, "fetch_gw", return_value=[se]),
        patch.object(cs, "fetch_atel", return_value=[]),
        patch.object(cs, "_etat", return_value=etat),
        patch.object(cs, "notifier_mise_a_jour") as mock_maj,
        patch.object(cs.db, "sauvegarder_state"),
    ):
        cs.run_cosmos_violent(dry_run=False)
    mock_maj.assert_not_called()


# ── Exoplanètes : blocs détaillés par planète vedette ────────────

def _p(**kw) -> dict:
    base = {
        "pl_name": "Test-1 b", "hostname": "Test-1", "disc_year": 2026,
        "discoverymethod": "Transit", "pl_rade": 1.2, "pl_bmasse": 1.5,
        "pl_orbper": 12.5, "pl_eqt": 288.0, "sy_dist": 40.0,
        "releasedate": "2026-09-28",
    }
    base.update(kw)
    return base


def test_embed_exo_bloc_par_planete_vedette():
    """Chaque planète en vedette a SON bloc de champs (⭐ nom → détails),
    et il n'y a plus de champs rayon/masse orphelins.

    Les stats restent compactes, mais la température est désormais
    présentée comme une température d'équilibre de corps noir, sans
    qualification d'habitabilité.
    """
    planets = [_p(pl_name=f"Exo-{i} b", hostname=f"Star-{i}") for i in range(8)]
    d = xs.construire_embed(planets)
    labels = [f["name"] for f in d["fields"]]
    nb_blocs = sum(1 for l in labels if l.startswith("⭐"))
    assert nb_blocs >= 2  # le top a plusieurs représentants
    # Les blocs détaillés portent les stats COMPACTES (rayon, période,
    # température) — les mots verbeux ne reviennent JAMAIS en champs globaux
    valeurs = " ".join(f["value"] for f in d["fields"] if f["name"].startswith("⭐"))
    assert "R⊕" in valeurs and "j" in valeurs and "T°" in valeurs
    assert "OUI" not in valeurs
    assert "zone habitable" not in valeurs.lower()
    assert "T° équilibre" in valeurs
    # Plus de champs orphelins "Rayon"/"Masse"/"Période orbitale" globaux
    assert "📏 Rayon" not in labels and "⚖️ Masse" not in labels
    assert "📅 Période orbitale" not in labels


def test_embed_exo_toutes_les_vedettes_presentes():
    """Fix 03/11 (test périmé) : le redesign 09/10 plafonne le narratif
    aux MAX 4 fiches ⭐ (« le message tient sur une page ») — on vérifie
    les 4 premières vedettes, la 5ᵉ reste dans la ligne « + N autres ».
    """
    planets = [_p(pl_name=f"Top-{i} b", hostname=f"S{i}") for i in range(8)]
    d = xs.construire_embed(planets)
    # Les vedettes sont dans les BLOCS ⭐ ET dans le narratif (top 4)
    blocs_narratif = d["description"]
    for i in range(min(4, len(planets))):
        assert f"Top-{i} b" in blocs_narratif


def test_embed_exo_temperature_equilibre_sans_conclusion():
    d = xs.construire_embed([_p(pl_eqt=288.0, pl_rade=1.0)])
    valeurs = " ".join(f["value"] for f in d["fields"] if f["name"].startswith("⭐"))
    assert "OUI" not in valeurs
    assert "zone habitable" not in valeurs.lower()
    assert "T° équilibre" in valeurs


# ── Actus : journal spatial → ciel-du-jour, gabarit dédié ────────

def _news(n=3) -> list[dict]:
    return [{"titre": f"News {i}", "guid": f"g{i}", "lien": "", "source": "NASA"}
            for i in range(n)]


def test_cycle_actus_envoie_sur_ciel_du_jour_avec_gabarit_journal():
    scores = {n["guid"]: {"score": 8.0, "resume": f"Résumé {n['titre']}"} for n in _news()}
    with (
        patch.object(asv, "fetch_actus", return_value=_news()),
        patch.object(asv.db, "charger_state", return_value=None),
        patch.object(asv, "scorer_actus", return_value=scores),
        patch.object(asv.db, "creer_event", return_value=1) as mock_creer,
        patch.object(asv.db, "enregistrer_message_discord") as mock_msg,
        patch.object(asv.discord_sender, "send_embed", return_value="888") as mock_send,
    ):
        assert asv.run_actus(dry_run=False) == 1
    assert mock_send.call_args.args[0] == "ciel_du_jour"       # le bon salon
    payload = mock_send.call_args.args[1]
    assert "JOURNAL SPATIAL" in payload["title"]               # le bon gabarit
    # Identité du salon ciel-du-jour (comme le récap 3.6), gabarit distinct
    assert "SIGNALS DU JOUR" not in payload["title"]
    assert mock_creer.call_args.kwargs["categorie"] == "ciel_du_jour"
    assert mock_msg.call_args.args[3] == "ciel_du_jour"


# ── Missions : identité par agence ────────────────────────────────

def test_sous_categorie_agence():
    assert ms._sous_categorie_agence("ESA") == "esa"
    assert ms._sous_categorie_agence("ESA/JAXA") == "esa"
    assert ms._sous_categorie_agence("NASA") == "nasa"
    assert ms._sous_categorie_agence("NASA/ESA") == "nasa"
    assert ms._sous_categorie_agence(None) == "autre"
    assert ms._sous_categorie_agence("JAXA") == "autre"


def test_embed_mission_juice_identite_esa():
    news = {"titre": "Juice flyby", "agence": "ESA", "guid": "g", "date": ""}
    mission = {"nom": "JUICE", "agence": "ESA", "alias": []}
    d = ms.construire_embed(news, mission, "Survol", None)
    assert d["author"]["name"].endswith("ESA")  # plus "Autre"


# ── Mises à jour comètes (magnitude affinée) ─────────────────────

def test_comete_magnitude_bougee_declenche_maj():
    from sentinelle.modules.cometes import cometes_service as cs_c

    fiche = {
        "nom": "C/2026 A1 (Testa)", "designation": "C/2026 A1",
        "magnitude": 11.2, "oeil_nu": False,
        "distance_terre_ua": 1.4, "distance_soleil_ua": 1.1,
        "hauteurs": {"site_alpha": 34.0, "site_beta": 37.0},
        "perihelie": "12/04/2026", "q_ua": 0.9, "periode": "6.5 ans",
        "excentricite": 0.7,
    }
    event = {"id": 12, "donnees_brutes": {"magnitude": 12.0}}
    with (
        patch.object(cs_c, "cometes_observables", return_value=[fiche]),
        patch.object(cs_c.db, "get_event_par_source", return_value=event),
        patch.object(cs_c.db, "maj_event") as mock_maj_event,
        patch.object(cs_c, "notifier_mise_a_jour") as mock_maj,
        patch.object(cs_c.db, "creer_event") as mock_creer,
        patch.object(cs_c.discord_sender, "send_embed") as mock_send,
    ):
        actions = cs_c.run_cometes(dry_run=False)
    assert actions == 1
    mock_maj.assert_called_once()
    kwargs = mock_maj.call_args.kwargs
    assert "11.2" in kwargs["resume"] and "12.0" in kwargs["resume"]
    assert kwargs["objet"] == "C/2026 A1"
    assert mock_creer.call_count == 0
    assert mock_send.call_count == 0  # pas de nouvelle annonce publique
    mock_maj_event.assert_called_once()  # la fiche BDD est actualisée


def test_comete_magnitude_stable_pas_de_maj():
    from sentinelle.modules.cometes import cometes_service as cs_c

    fiche = {
        "nom": "C/2026 A1 (Testa)", "designation": "C/2026 A1",
        "magnitude": 12.0, "oeil_nu": False,
        "distance_terre_ua": 1.4, "distance_soleil_ua": 1.1,
        "hauteurs": {"site_alpha": 34.0, "site_beta": 37.0},
        "perihelie": "12/04/2026", "q_ua": 0.9, "periode": "6.5 ans",
        "excentricite": 0.7,
    }
    event = {"id": 12, "donnees_brutes": {"magnitude": 12.0}}
    with (
        patch.object(cs_c, "cometes_observables", return_value=[fiche]),
        patch.object(cs_c.db, "get_event_par_source", return_value=event),
        patch.object(cs_c, "notifier_mise_a_jour") as mock_maj,
    ):
        assert cs_c.run_cometes(dry_run=False) == 0
    mock_maj.assert_not_called()
