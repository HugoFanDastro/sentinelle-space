"""
Sentinelle Spatiale · Tests module LANCEMENTS (2.2)
Tous les appels réseau sont mockés : aucun test ne frappe LL2 ni Discord.
"""

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest

from sentinelle.modules.lancements.launch_service import (
    filtrer_lancements,
    normaliser,
    construire_embed,
    construire_embed_resultat,
    _paliers_depuis,
    _formater_fenetre,
    _creneau_txt,
)


# ── Fixtures : entrées LL2 brutes ────────────────────────────────

def _ll2_launch(**overrides):
    base = {
        "id": "ll2-abc-123",
        "name": "Falcon 9 | DAVINCI",
        "net": "2026-10-05T14:32:00Z",
        # 02/10 : LL2 indique a quel point il connait le T-0. Un tir reel
        # avec sa fenetre = MIN (heure ferme) -> paliers. Les fixtures
        # "sans date" (net au 31/12, precision Y/M/Q4/H2) n'en ont pas.
        "net_precision": {"abbrev": "MIN", "name": "Minute"},
        "window_start": "2026-10-05T14:15:00Z",
        "window_end": "2026-10-05T15:30:00Z",
        "probability": 85,
        "status": {"abbrev": "Go", "name": "Go for Launch"},
        "launch_service_provider": {"name": "SpaceX"},
        "rocket": {"configuration": {"full_name": "Falcon 9 Block 5"}},
        "mission": {
            "name": "DAVINCI (sonde vénusienne)",
            "description": "Sonde atmosphérique vers Vénus.",
            "type": "Planetary Science",
            "orbit": {"name": "Heliocentric Orbit"},  # LL2 renvoie l'anglais
        },
        "pad": {
            "name": "LC-39A",
            "location": {"name": "Cape Canaveral, FL, USA"},
        },
        "image": "https://thespacedevs-prod.nyc3.digitaloceanspaces.com/media/images/falcon.jpg",
    }
    base.update(overrides)
    return base


# ────────────────────────────────────────────────────────────────
# 2.2.2 — Filtres RETIRÉS (retour utilisateur 02/10 : tous les tirs)
# ────────────────────────────────────────────────────────────────

def test_filtres_retires_tous_les_lancements_retenus():
    """Retour utilisateur 02/10 (cf. ufotinik.com, « je veux TOUS les
    voir ») : plus AUCUN filtre — Starlink, Starship, agences inconnues,
    tous les pas de tir : tout est suivi et annoncé."""
    starlink = _ll2_launch(
        id="x1",
        name="Falcon 9 | Starlink Group 12-3",
        mission={"name": "Starlink Group 12-3", "type": "Communications"},
    )
    starship = _ll2_launch(
        id="x2",
        name="Starship | Flight 15",
        mission={"name": "Starship Flight 15", "type": "Test Flight"},
    )
    kourou = _ll2_launch(
        id="x3",
        launch_service_provider={"name": "CNES / Autre"},
        pad={"name": "ELS", "location": {"name": "Guiana Space Centre, Kourou, French Guiana"}},
    )
    rocketlab = _ll2_launch(
        id="x4",
        launch_service_provider={"name": "Rocket Lab"},
        pad={"name": "LC-1A", "location": {"name": "Māhia Peninsula, New Zealand"}},
    )
    retenus = filtrer_lancements([starlink, starship, kourou, rocketlab])
    assert [r["id"] for r in retenus] == ["x1", "x2", "x3", "x4"]


def test_filtrer_lancements_liste():
    results = [
        _ll2_launch(),
        _ll2_launch(id="x2", name="Falcon 9 | Starlink Group 4-2",
                    mission={"name": "Starlink Group 4-2", "type": "Communications"}),
        _ll2_launch(id="x3", launch_service_provider={"name": "Firefly Aerospace"},
                    pad={"name": "LC-1B", "location": {"name": "Vandenberg, CA, USA"}}),
    ]
    retenus = filtrer_lancements(results)
    assert [r["id"] for r in retenus] == ["ll2-abc-123", "x2", "x3"]


# ────────────────────────────────────────────────────────────────
# Normalisation + embed
# ────────────────────────────────────────────────────────────────

def test_normaliser():
    l = normaliser(_ll2_launch())
    assert l["external_id"] == "ll2-abc-123"
    assert l["rocket"] == "Falcon 9 Block 5"
    assert l["operator"] == "SpaceX"
    assert l["sous_categorie"] == "spacex"
    assert l["weather_prob"] == "85 %"
    assert "LC-39A" in l["launch_site"]


def test_normaliser_retire_le_placeholder_tbd_de_ll2():
    """Capture 20/11 : LL2 renvoie « SatNet LEO Group TBD? » — le point
    d'interrogation est un placeholder de la source, pas une info. Il ne
    doit ni devenir le titre du message ni le nom de la charge utile."""
    l = normaliser(
        _ll2_launch(
            name="Long March 8A | SatNet LEO Group TBD?",
            mission={
                "name": "SatNet LEO Group TBD?",
                "description": "A batch of 9 satellites.",
                "type": "Communications",
                "orbit": {"name": "Low Earth Orbit"},
            },
        )
    )

    assert l["mission_name"] == "Long March 8A | SatNet LEO Group"
    assert l["payload"] == "SatNet LEO Group"


def test_embed_lancement_nettoie_un_titre_deja_stocke():
    """Les messages déjà en BDD portent encore « TBD? » : le rendu doit
    les nettoyer aussi, sans attendre une réécriture de l'événement."""
    l = normaliser(_ll2_launch())
    l["mission_name"] = "Long March 8A | SatNet LEO Group TBD?"
    l["payload"] = "SatNet LEO Group TBD?"

    payload = construire_embed(l)
    assert payload["title"] == "🚀 LONG MARCH 8A | SATNET LEO GROUP"
    charge = next(f for f in payload["fields"] if f["name"] == "🛰️ Charge utile")
    assert charge["value"] == "SatNet LEO Group"

    resultat = construire_embed_resultat(l, succes=True)
    assert resultat["title"] == (
        "✅ LANCEMENT RÉUSSI — LONG MARCH 8A | SATNET LEO GROUP"
    )


def test_embed_lancement_maquette():
    l = normaliser(_ll2_launch())
    payload = construire_embed(l)

    assert "🚀 DAVINCI" in payload["title"].upper() or "DAVINCI" in payload["title"]
    assert "📡 SIGNAL DÉTECTÉ" in payload["description"]
    assert "LANCEMENT" in payload["description"]
    noms = [f["name"] for f in payload["fields"]]
    assert "🚀 Fusée" in noms
    assert "🛰️ Charge utile" in noms
    assert "🎯 Probabilité de tir" in noms
    # rev.3 (retours 30/09) : le statut revient, fusionné avec la proba météo
    assert any("Statut du tir" in n for n in noms)
    assert payload["fields"][-1]["name"] == "🕐 Horodatage"
    assert payload["footer"]["text"].startswith("SENTINELLE SPATIALE · Réf.")
    assert "LNC-" in payload["footer"]["text"]


def test_embed_orbite_traduite_fr():
    """Retour 30/09 : l'orbite ne doit plus être en anglais."""
    l = normaliser(_ll2_launch())
    assert l["orbit"] == "Orbite héliocentrique"
    payload = construire_embed(l)
    champ = next(f for f in payload["fields"] if f["name"] == "🎯 Orbite visée")
    assert champ["value"] == "Orbite héliocentrique"


def test_embed_fenetre_heure_de_paris_avec_tir():
    """Le privé et le public affichent la même heure de Paris ; la fenêtre
    porte la mention explicite du fuseau."""
    l = normaliser(_ll2_launch())
    payload = construire_embed(l)
    champ = next(f for f in payload["fields"] if f["name"] == "🕐 Date de tir")
    # net 14:32Z ; fenêtre 14:15Z→15:30Z ; en octobre, Paris = UTC+2
    assert "16h32" in champ["value"]
    assert "Fenêtre de tir : 16h15 → 17h30 (heure de Paris)" in champ["value"]
    assert "(UTC)" not in champ["value"]


def test_formater_fenetre_convertit_les_offsets_en_heure_de_paris():
    """Hiver (+01:00) et été (+02:00) : l'affichage Paris reste juste."""
    ete = _formater_fenetre(
        "2026-07-01T12:00:00+02:00",
        "2026-07-01T11:45:00+02:00",
        "2026-07-01T13:00:00+02:00",
    )
    hiver = _formater_fenetre(
        "2026-01-15T12:00:00+01:00",
        "2026-01-15T11:45:00+01:00",
        "2026-01-15T13:00:00+01:00",
    )
    assert "12h00" in ete
    assert "Fenêtre de tir : 11h45 → 13h00 (heure de Paris)" in ete
    assert "12h00" in hiver
    assert "Fenêtre de tir : 11h45 → 13h00 (heure de Paris)" in hiver


def test_creneau_de_report_est_en_heure_de_paris():
    """Un report affiche l'ancien et le nouveau créneau en heure de Paris."""
    assert _creneau_txt("2026-07-01T12:00:00+02:00") == (
        "Mercredi 1 juillet 2026, 12h00 (heure de Paris)"
    )


def test_embed_infos_supplementaires():
    """Retour 30/09 : type de mission, description traduite, direct."""
    l = normaliser(_ll2_launch())
    l["webcast_live"] = True
    l["mission_description"] = "Atmospheric probe to Venus."
    payload = construire_embed(l)
    noms = [f["name"] for f in payload["fields"]]
    assert any("Type de mission" in n for n in noms)
    assert any("La mission" in n for n in noms)
    assert any("Direct" in n for n in noms)
    champ_type = next(f for f in payload["fields"] if "Type de mission" in f["name"])
    assert champ_type["value"] == "Science planétaire"  # Planetary Science → FR


def test_mission_longue_repartie_sans_perdre_la_fin(monkeypatch):
    """Retour 13/11 : la traduction du Starship Flight 15 faisait 1 361
    caractères et `[:1000]` coupait la fiche en plein milieu de « … en
    orbite terrestre basse stable et… ». Une description trop longue doit
    être répartie sur plusieurs champs, sans couper de mot ni perdre la fin.
    """
    from sentinelle.modules.lancements import launch_service as ls

    long_texte = (
        "15e vol d'essai du lanceur à deux étages Starship et 4e vol de "
        "Starship V3. Deuxième vol de Starship à déployer des satellites "
        "(un groupe de satellites Starlink connu sous le nom de Starlink "
        "Group 31-2) en orbite terrestre basse stable et tout premier à "
        "tenter de ramener le deuxième étage de Starship sur son site de "
        "lancement. "
    ) * 4 + "FIN-DE-LA-DESCRIPTION"
    assert len(long_texte) > 1000

    monkeypatch.setattr(ls, "translate_to_french", lambda _texte: long_texte)
    l = normaliser(_ll2_launch())
    l["mission_description"] = "Source anglaise complète."

    payload = construire_embed(l)
    champs = [f for f in payload["fields"] if "La mission" in f["name"]]

    assert [f["name"] for f in champs] == [
        "📝 La mission (1/2)",
        "📝 La mission (2/2)",
    ]
    assert all(len(f["value"]) <= 1024 for f in champs)
    assert "FIN-DE-LA-DESCRIPTION" in champs[-1]["value"]
    assert " ".join(f["value"] for f in champs).split() == long_texte.split()


def test_report_ne_repete_pas_la_description_de_mission():
    """Retour 13/11 : un report doit rester une fiche de changement
    d'horaire. La longue description de mission, déjà connue, ne doit pas
    être répétée ni relancée dans une traduction."""
    l = normaliser(_ll2_launch())
    l["mission_description"] = "Une très longue description de mission."

    payload = construire_embed(
        l, palier=None, report_de="2026-10-05T08:17:00Z"
    )
    noms = [f["name"] for f in payload["fields"]]

    assert any("ancien créneau" in nom for nom in noms)
    assert not any("La mission" in nom for nom in noms)


def test_message_de_report_precise_la_duree_du_decalage():
    """Demande 23/11 : le lecteur ne doit pas soustraire deux horodatages.

    Le report affiche la durée du décalage entre parenthèses, calculée sur
    les créneaux UTC (le fuseau ne change pas la durée).
    """
    l = normaliser(_ll2_launch())
    payload = construire_embed(
        l, palier=None, report_de="2026-10-04T14:32:00Z"
    )
    horodatage = next(
        f for f in payload["fields"] if f["name"] == "🕐 Horodatage"
    )
    assert "⏩ HORAIRE MODIFIÉ (+1j00h00min)" in horodatage["value"]


def test_decalage_long_affiche_les_jours():
    """Demande 24/11 : « +8j00h00min », jamais « +192h00min ».

    Le basculement se fait dès 24 h ; en dessous, le format
    heures/minutes reste inchangé.
    """
    from sentinelle.utils.time_utils import formater_ecart_horaire

    assert formater_ecart_horaire(
        "2026-09-27T14:32:00Z", "2026-10-05T14:32:00Z"
    ) == "+8j00h00min"
    assert formater_ecart_horaire(
        "2026-10-05T14:32:00Z", "2026-10-06T02:32:00Z"
    ) == "+12h00min"
    assert formater_ecart_horaire(
        "2026-10-05T14:32:00Z", "2026-10-05T15:20:00Z"
    ) == "+48min"
    assert formater_ecart_horaire(
        "2026-10-05T14:32:00Z", "2026-09-27T14:32:00Z"
    ) == "-8j00h00min"


def test_raison_report_traduite_et_corrigee(monkeypatch):
    """Retour 14/11 : une raison de report ne doit pas rester en anglais.
    La correction manuelle d'une cause réelle prime sur le commentaire LL2
    générique."""
    from sentinelle.modules.lancements import launch_service as ls

    monkeypatch.setattr(ls, "translate_to_french", lambda _texte: "Raison traduite.")
    assert ls._raison_report_fr("Technical issue.") == "Raison traduite."
    assert ls._raison_report_fr("Tweaked launch window.") == (
        "Fenêtre de lancement ajustée."
    )
    assert ls.RAISONS_REPORT_VERIFIEES["ef9850ad-1096-425b-9d27-f7bbd186e61a"] == (
        "Problème de communication entre le lanceur et les installations au sol."
    )


def test_embed_palier_horodatage():
    """Le rappel affiche le palier en cours + le prochain."""
    l = normaliser(_ll2_launch())
    payload = construire_embed(l, palier="7j")
    horodatage = payload["fields"][-1]["value"]
    assert "Rappel 7j" in horodatage
    assert "1j" in horodatage  # prochaine alerte


def test_embed_resultat_succes_et_echec():
    l = normaliser(_ll2_launch())
    succes = construire_embed_resultat(l, succes=True)
    echec = construire_embed_resultat(l, succes=False, details="Loss of vehicle")
    assert "✅ LANCEMENT RÉUSSI" in succes["title"]
    assert "❌ ÉCHEC DU LANCEMENT" in echec["title"]
    noms = [f["name"] for f in echec["fields"]]
    assert "📄 Détails" in noms
    assert "L'insertion sur l'orbite cible et la réussite de la mission" in succes["description"]
    assert "statut de la mission n'est pas qualifié" in echec["description"]


# ────────────────────────────────────────────────────────────────
# 2.2.4 — Paliers
# ────────────────────────────────────────────────────────────────

def test_paliers_futurs():
    """Tir dans 10 jours : les 3 paliers sont planifiés."""
    net = (datetime.now(timezone.utc) + timedelta(days=10)).isoformat()
    paliers = _paliers_depuis(net)
    noms = [p for p, _ in paliers]
    assert noms == ["7j", "1j", "T-15min"]


def test_paliers_passes_ignores():
    """1.5.3 : tir dans 12h → seul T-15min reste (7j et 1j sont passés)."""
    net = (datetime.now(timezone.utc) + timedelta(hours=12)).isoformat()
    noms = [p for p, _ in _paliers_depuis(net)]
    assert noms == ["T-15min"]


def test_paliers_tous_passes():
    net = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
    assert _paliers_depuis(net) == []


# ────────────────────────────────────────────────────────────────
# Cycle complet avec réseau mocké (création → alerte → report → résultat)
# ────────────────────────────────────────────────────────────────

@pytest.fixture
def fake_db(monkeypatch, tmp_path):
    import sentinelle.core.database as database

    monkeypatch.setattr(database, "DB_PATH", tmp_path / "test_lancements.db")
    database.appliquer_migrations()
    yield database


def _mock_ll2(resp_json):
    """Retourne un mock de requests.get pour fetch_lancements."""
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = resp_json
    mock_resp.raise_for_status.return_value = None
    return mock_resp


def test_cycle_annonce_puis_report(fake_db, monkeypatch):
    """Création SILENCIEUSE (specs 4.1), puis report → message de report
    + paliers recalculés. Le report poste car il faut prévenir ceux qui
    ont vu l'alerte J-7 (si le report a lieu avant J-7, aucun message :
    rien n'a encore été annoncé)."""
    from sentinelle.modules.lancements import launch_service as ls

    envois = []
    monkeypatch.setattr(
        ls, "_envoyer_embed",
        lambda cat, payload, event_id, palier: envois.append((palier, payload)) or True,
    )
    net_plus_10j = (
        (datetime.now(timezone.utc) + timedelta(days=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
    )
    monkeypatch.setattr(
        ls, "fetch_lancements",
        lambda limit=30, timeout=30: [_ll2_launch(net=net_plus_10j)],
    )
    monkeypatch.setattr(ls, "fetch_inventaire", lambda *a, **k: [])

    # Cycle 1 : création silencieuse (aucun envoi)
    assert ls.run_lancements() == 0
    event = fake_db.get_event_par_source("ll2", "ll2-abc-123")
    assert event is not None
    paliers = fake_db.get_paliers_par_event(event["id"])
    assert [p["palier"] for p in paliers] == ["7j", "1j", "T-15min"]

    # Cycle 2 : SANS changement → aucune nouvelle action
    assert ls.run_lancements() == 0

    # Cycle 3 : REPORT de 2 jours (10j → 12j, toujours après J-7)
    net_report = (
        (datetime.now(timezone.utc) + timedelta(days=12)).strftime("%Y-%m-%dT%H:%M:%SZ")
    )
    monkeypatch.setattr(
        ls, "fetch_lancements",
        lambda limit=30, timeout=30: [_ll2_launch(net=net_report)],
    )
    monkeypatch.setattr(ls, "fetch_inventaire", lambda *a, **k: [])
    actions = ls.run_lancements()
    assert actions == 0  # aucun message posté avant → report silencieux

    event = fake_db.get_event_par_source("ll2", "ll2-abc-123")
    assert event["date_evenement"] == net_report
    paliers = fake_db.get_paliers_par_event(event["id"])
    assert [p["palier"] for p in paliers] == ["7j", "1j", "T-15min"]  # recalculés


def test_le_titre_ll2_est_rafraichi_quand_il_change(fake_db, monkeypatch):
    """Retour 09/11 : l'événement 659 était resté sur « USSF-xxx ("R-5") »
    alors que LL2 donnait « USSF-627 » dans `mission_name`. Le titre gravé
    à la création doit suivre la source, sinon le public garde le placeholder.
    """
    from sentinelle.modules.lancements import launch_service as ls

    net = (datetime.now(timezone.utc) + timedelta(days=10)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    lancement = _ll2_launch(
        id="ll2-abc-123",
        name="Falcon 9 Block 5 | USSF-627",
        net=net,
    )
    donnees = normaliser(lancement)
    ancien_titre = 'Falcon 9 Block 5 | USSF-xxx ("R-5")'
    donnees["mission_name"] = ancien_titre

    fake_db.creer_event(
        categorie="lancements",
        titre=ancien_titre,
        sous_categorie=donnees["sous_categorie"],
        description=donnees.get("mission_description"),
        date_evenement=donnees["net_utc"],
        statut="a_venir",
        donnees_brutes=donnees,
        source="ll2",
        external_id=donnees["external_id"],
    )
    monkeypatch.setattr(
        ls, "fetch_lancements", lambda limit=30, timeout=30: [lancement]
    )
    monkeypatch.setattr(ls, "fetch_inventaire", lambda *a, **k: [])

    ls.run_lancements()

    event = fake_db.get_event_par_source("ll2", "ll2-abc-123")
    assert event["titre"] == "Falcon 9 Block 5 | USSF-627"
    assert event["donnees_brutes"]["mission_name"] == "Falcon 9 Block 5 | USSF-627"


def test_report_avec_message_poste(fake_db, monkeypatch):
    """Si des messages existent déjà (alerte J-7 partie), le report PATCH
    les messages ET poste un message de report."""
    from sentinelle.modules.lancements import launch_service as ls

    envois = []
    monkeypatch.setattr(
        ls, "_envoyer_embed",
        lambda cat, payload, event_id, palier: envois.append((palier, payload)) or True,
    )
    # Tir dans 6 jours → l'alerte J-7 est DÉJÀ passée (ignorée à la création,
    # 1.5.3), mais on simule qu'un message d'alerte a été posté hier.
    net = (datetime.now(timezone.utc) + timedelta(days=6)).strftime("%Y-%m-%dT%H:%M:%SZ")
    monkeypatch.setattr(
        ls, "fetch_lancements", lambda limit=30, timeout=30: [_ll2_launch(net=net)]
    )
    monkeypatch.setattr(ls, "fetch_inventaire", lambda *a, **k: [])
    ls.run_lancements()
    event = fake_db.get_event_par_source("ll2", "ll2-abc-123")

    # Un message d'alerte J-7 avait été envoyé avant le report
    fake_db.enregistrer_message_discord(event["id"], "7j", "msg-123", "lancements")

    # PATCH réussi (mock du sender)
    async def _fake_edit(cat, msg_id, payload):
        return True

    monkeypatch.setattr(ls.discord_sender, "edit_embed", _fake_edit)

    net_report = (datetime.now(timezone.utc) + timedelta(days=9)).strftime("%Y-%m-%dT%H:%M:%SZ")
    monkeypatch.setattr(
        ls, "fetch_lancements", lambda limit=30, timeout=30: [_ll2_launch(net=net_report)]
    )
    actions = ls.run_lancements()
    assert actions == 1
    assert envois[-1][0] == "report"


def test_cycle_alerte_puis_resultat(fake_db, monkeypatch):
    """Palier atteint → alerte envoyée ; tir passé → résultat + statut terminé."""
    from sentinelle.modules.lancements import launch_service as ls

    envois = []
    monkeypatch.setattr(
        ls, "_envoyer_embed",
        lambda cat, payload, event_id, palier: envois.append((palier, payload)) or True,
    )

    # Tir prévu dans 10 jours ; on crée l'événement puis on déplace les
    # échéances de palier dans le passé pour tester le déclenchement.
    net = (datetime.now(timezone.utc) + timedelta(days=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
    monkeypatch.setattr(
        ls, "fetch_lancements", lambda limit=30, timeout=30: [_ll2_launch(net=net)]
    )
    monkeypatch.setattr(ls, "fetch_inventaire", lambda *a, **k: [])
    ls.run_lancements()

    event = fake_db.get_event_par_source("ll2", "ll2-abc-123")
    passe = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    for palier in fake_db.get_paliers_par_event(event["id"]):
        fake_db.maj_event(event["id"])  # no-op, garde l'API lisible
        break
    conn = fake_db.get_connection()
    conn.execute(
        "UPDATE alert_schedule SET date_prevue_envoi = ? WHERE event_id = ?",
        (passe, event["id"]),
    )
    conn.commit()
    conn.close()

    # Cycle 2 : l'alerte (T-15min etc.) part
    ls.run_lancements()
    assert any(p in ("7j", "1j", "T-15min") for p, _ in envois)
    # Les paliers sont marqués envoyés
    restants = [
        p for p in fake_db.get_paliers_par_event(event["id"]) if not p["envoye"]
    ]
    assert restants == []

    # Le tir est passé (date modifiée en BDD) et LL2 répond "Success"
    fake_db.maj_event(event["id"], date_evenement=passe)
    donnees = event["donnees_brutes"]
    donnees["net"] = passe
    fake_db.maj_event(event["id"], donnees_brutes=donnees)

    ll2_detail = _ll2_launch(
        net=passe,
        status={"abbrev": "Success", "name": "Launch Successful"},
    )
    monkeypatch.setattr(ls.requests, "get", lambda *a, **k: _mock_ll2(ll2_detail))
    monkeypatch.setattr(ls, "fetch_lancements", lambda limit=30, timeout=30: [])
    monkeypatch.setattr(ls, "fetch_inventaire", lambda *a, **k: [])

    actions = ls.run_lancements()
    assert actions == 1
    assert envois[-1][0] == "resultat"
    assert "✅ LANCEMENT RÉUSSI" in envois[-1][1]["title"]

    event = fake_db.get_event_par_source("ll2", "ll2-abc-123")
    assert event["statut"] == "termine"


# ────────────────────────────────────────────────────────────────
# Résilience : panne LL2 ≠ alertes perdues (fix 01/10 — panne réelle
# LL2 de 15h10 à 15h26 UTC, mondiale, voir #logs SUPERVISION)
# ────────────────────────────────────────────────────────────────

def _event_avec_palier_du(fake_db) -> int:
    """Event lancement à venir + T-15min DÉJÀ DÛ (échéance dépassée)."""
    net = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    event_id = fake_db.creer_event(
        categorie="lancements",
        titre="Falcon 9 Block 5 | Transporter 18",
        sous_categorie="spacex",
        description="{}",
        date_evenement=net,
        statut="a_venir",
        donnees_brutes={
            "external_id": "ll2-panne-test",
            "mission_name": "Transporter 18",
            "net_utc": net,
            "window_start": net,
            "window_end": net,
            "rocket": "Falcon 9 Block 5",
            "payload": "Rideshare SSO",
            "launch_site": "SLC-40 — Cape Canaveral, FL, USA",
            "orbit": "Orbite héliosynchrone (SSO)",
            "operator": "SpaceX",
            "sous_categorie": "spacex",
        },
        source="ll2",
        external_id="ll2-panne-test",
    )
    echeance = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    fake_db.creer_paliers_multiples(event_id, [("T-15min", echeance)])
    return event_id


def test_palier_du_part_meme_si_ll2_injoignable(fake_db, monkeypatch):
    """L'ancien `return 0` immédiat sur LL2 KO retardait le T-15min de
    Transporter-18 pendant TOUTE la panne — alors que le palier vit en
    BDD et ne dépend PAS de l'API. Désormais : échec noté (superviseur)
    ET palier dû envoyé quand même."""
    import requests as rq

    from sentinelle.core import superviseur as sup
    from sentinelle.modules.lancements import launch_service as ls

    event_id = _event_avec_palier_du(fake_db)
    envois = []
    monkeypatch.setattr(
        ls, "_envoyer_embed",
        lambda cat, payload, eid, palier: envois.append(palier) or True,
    )

    def _panne(*a, **k):
        raise rq.RequestException("LL2 down")

    monkeypatch.setattr(ls, "fetch_lancements", _panne)
    monkeypatch.setattr(ls, "fetch_inventaire", lambda *a, **k: [])
    notes = []
    monkeypatch.setattr(sup, "noter_execution",
                        lambda m, i="ok", **k: notes.append((m, i)))

    assert ls.run_lancements() == 1
    assert envois == ["T-15min"]
    assert ("lancements", "echec") in notes          # visible #logs + retry
    palier = fake_db.get_paliers_par_event(event_id)[0]
    assert palier["envoye"]                          # pas de double au cron suivant


def test_palier_du_dry_run_ne_marque_pas(fake_db, monkeypatch):
    """Mode test : le palier dû est COMPÉTÉ (visibilité) mais PAS marqué
    envoyé — le vrai envoi reste possible au prochain cycle réel."""
    import requests as rq

    from sentinelle.core import superviseur as sup
    from sentinelle.modules.lancements import launch_service as ls

    event_id = _event_avec_palier_du(fake_db)

    def _panne(*a, **k):
        raise rq.RequestException("LL2 down")

    monkeypatch.setattr(ls, "fetch_lancements", _panne)
    monkeypatch.setattr(ls, "fetch_inventaire", lambda *a, **k: [])
    monkeypatch.setattr(sup, "noter_execution", lambda *a, **k: None)

    assert ls.run_lancements(dry_run=True) == 1
    assert not fake_db.get_paliers_par_event(event_id)[0]["envoye"]


def test_panne_ll2_rearme_les_reveils(fake_db, monkeypatch):
    """Le chemin de panne ré-arme aussi les réveils one-shot (auto-
    réparation après redémarrage pendant une panne), comme le chemin
    normal — sinon un T-15min restait sans réveil jusqu'à la fin de la
    panne et partait au poll cron, en retard."""
    import requests as rq

    import sentinelle.core.scheduler as sched_mod
    from sentinelle.core import superviseur as sup
    from sentinelle.modules.lancements import launch_service as ls

    _event_avec_palier_du(fake_db)

    def _panne(*a, **k):
        raise rq.RequestException("LL2 down")

    monkeypatch.setattr(ls, "fetch_lancements", _panne)
    monkeypatch.setattr(ls, "fetch_inventaire", lambda *a, **k: [])
    monkeypatch.setattr(sup, "noter_execution", lambda *a, **k: None)
    monkeypatch.setattr(ls, "_envoyer_embed", lambda *a, **k: True)
    appels = []
    monkeypatch.setattr(
        sched_mod, "programmer_reveils_categorie",
        lambda module, categorie: appels.append((module, categorie)),
    )

    ls.run_lancements()
    assert ("lancements", "lancements") in appels
