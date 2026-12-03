"""
Sentinelle Spatiale · Tests module GÉOCROISEURS (2.3)
Réseau mocké : aucun test ne frappe CNEOS/SBDB/Discord.
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest

from sentinelle.modules.geocroiseurs.geo_service import (
    taille_depuis_h,
    _format_distance_au,
    _format_vitesse,
    _formater_periode,
    _parse_date_cad,
    _scenario_impact,
    normaliser,
    construire_embed,
    run_geocroiseurs,
    LD_IN_AU,
)


# ── Conversions / formats ────────────────────────────────────────

def test_taille_depuis_h():
    """H=28 ≈ 10-30 m ; H=24 ≈ 100-300 m (albédo 0.05-0.25)."""
    petit = taille_depuis_h(28.0)
    moyen = taille_depuis_h(24.3)
    assert "m" in petit and "km" not in petit
    assert "m" in moyen
    # H plus faible = objet plus gros
    assert taille_depuis_h(20.0) != taille_depuis_h(28.0)


def test_formats_distance_vitesse_periode():
    assert _format_distance_au(0.002569) == "1,00 LD"
    assert _format_distance_au(0.00128) == "0,50 LD"
    assert "23 4" in _format_vitesse(6.5) or "23 5" in _format_vitesse(6.5)
    assert _formater_periode(365) == "365 jours"
    assert "ans" in _formater_periode(1830)


def test_parse_date_cad():
    dt = _parse_date_cad("2026-Oct-31 02:35")
    assert dt.year == 2026 and dt.month == 10 and dt.day == 31
    assert dt.tzinfo is not None  # aware UTC


# ── Normalisation + embed ────────────────────────────────────────

def _approche(dist_au="0.0025", cd="2026-Oct-31 02:35", h="28.0", v_rel="7.83",
              des="2025 UK9", jd="2461344.607", t_sigma="01:00"):
    return {
        "des": des, "orbit_id": "1", "jd": jd, "cd": cd,
        "dist": dist_au, "dist_min": "0.0005", "dist_max": "0.0037",
        "v_rel": v_rel, "v_inf": "7.67", "t_sigma_f": t_sigma,
        "h": h, "fullname": f"       ({des})",
    }


def test_normaliser():
    sbdb = {"periode_jours": 365.0, "classe": "Apollo", "condition_code": "1"}
    n = normaliser(_approche(), sbdb)
    assert n["nom"] == "2025 UK9"
    assert n["distance_ld"] == "0,97 LD"  # < 1 LD → alerte
    assert n["distance_au"] == 0.0025  # distance brute pour le seuil public
    assert n["vitesse"].endswith("km/h")
    assert n["periode"] == "365 jours"
    assert n["classe"] == "Apollo"
    assert n["signal_level"] == "📶📶📶"  # condition_code ≤ 3


def test_signal_faible_si_orbite_incertaine():
    n = normaliser(_approche(), {"periode_jours": None, "classe": "Apollo", "condition_code": "7"})
    assert n["signal_level"] == "📶📶"


def test_embed_maquette_10():
    n = normaliser(_approche(), {"periode_jours": 400, "classe": "Apollo", "condition_code": "1"})
    payload = construire_embed(n)
    assert "🪨 2025 UK9 EFFLEURE LA TERRE" == payload["title"]
    assert "📡 SIGNAL DÉTECTÉ" in payload["description"]
    assert "GÉOCROISEUR" in payload["description"]
    noms = [f["name"] for f in payload["fields"]]
    assert "🌀 Période orbitale" in noms      # retour utilisateur
    assert "📏 Distance" in noms
    assert "📐 Taille estimée" in noms
    assert "⚡ Vitesse" in noms
    assert payload["fields"][-1]["name"] == "🕐 Horodatage"
    assert payload["footer"]["text"].startswith("SENTINELLE SPATIALE · Réf.")


def test_pha_et_moid_sont_affiches_sans_confondre_proximite_et_risque():
    n = normaliser(_approche(), {
        "periode_jours": 400, "classe": "Apollo", "condition_code": "1",
        "pha": True, "moid_au": 0.0005,
    })
    assert n["pha"] is True
    assert n["moid_ld"] is not None and n["moid_ld"] < 1
    payload = construire_embed(n)
    valeurs = " ".join(f["value"] for f in payload["fields"])
    assert "potentiellement dangereux" in valeurs
    assert "MOID" in " ".join(f["name"] for f in payload["fields"])
    assert "pas la distance de ce passage" in valeurs
    assert "plusieurs dizaines de mètres" not in payload["description"]


# ── Cycle complet (réseau mocké) ─────────────────────────────────

@pytest.fixture
def fake_db(monkeypatch, tmp_path):
    import sentinelle.core.database as database

    monkeypatch.setattr(database, "DB_PATH", tmp_path / "test_geo.db")
    database.appliquer_migrations()
    yield database


def test_cycle_anti_doublon_et_termine(fake_db, monkeypatch):
    from sentinelle.modules.geocroiseurs import geo_service as gs

    envois = []

    def _fake_envoyer(payload, event_id, palier="approche"):
        envois.append(payload)
        return True

    monkeypatch.setattr(gs, "_envoyer", _fake_envoyer)

    approche = _approche(
        cd=(datetime.now(timezone.utc) + timedelta(days=5)).strftime("%Y-%b-%d %H:%M")
    )
    cle_cycle_1 = f"2025 UK9|{(datetime.now(timezone.utc) + timedelta(days=5)).strftime('%Y-%m-%d')}"
    monkeypatch.setattr(
        gs, "fetch_approches", lambda dmin, dmax, timeout=30: [approche]
    )
    monkeypatch.setattr(
        gs, "fetch_sbdb",
        lambda des, timeout=30: {"periode_jours": 365.0, "classe": "Apollo", "condition_code": "1"},
    )

    # Cycle 1 : envoi + création
    actions = gs.run_geocroiseurs()
    assert actions == 1
    assert len(envois) == 1

    # Cycle 2 : anti-doublon par passage → rien
    assert gs.run_geocroiseurs() == 0
    assert len(envois) == 1

    # Après la date de passage → statut "termine"
    # (fix 15/10 : la clé est DES + JOUR de passage calculé, plus le jd)
    event = fake_db.get_event_par_source("cneos", cle_cycle_1)
    passe = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    fake_db.maj_event(event["id"], date_evenement=passe)
    gs.run_geocroiseurs()
    assert fake_db.get_event_par_source("cneos", cle_cycle_1)["statut"] == "termine"


def test_rappel_t15_planifie_et_envoye(fake_db, monkeypatch):
    """Retour utilisateur : ré-annoncer juste avant le passage.
    Création → palier T-15min planifié ; échéance atteinte → rappel envoyé."""
    from sentinelle.modules.geocroiseurs import geo_service as gs

    envois = []

    def _fake_envoyer(payload, event_id, palier="approche"):
        envois.append(payload)
        return True

    monkeypatch.setattr(gs, "_envoyer", _fake_envoyer)
    # Passage dans 5 jours → palier T-15min planifié dans le futur
    passage = datetime.now(timezone.utc) + timedelta(days=5)
    cle_passage = f"2025 UK9|{passage.strftime('%Y-%m-%d')}"
    monkeypatch.setattr(
        gs, "fetch_approches",
        lambda dmin, dmax, timeout=30: [_approche(cd=passage.strftime("%Y-%b-%d %H:%M"))],
    )
    monkeypatch.setattr(gs, "fetch_sbdb", lambda des, timeout=30: None)

    gs.run_geocroiseurs()
    event = fake_db.get_event_par_source("cneos", cle_passage)
    paliers = fake_db.get_paliers_par_event(event["id"])
    assert [p["palier"] for p in paliers] == ["T-15min"]
    assert envois and "EFFLEURE LA TERRE" in envois[0]["title"]  # alerte initiale

    # L'échéance du palier passe → le rappel part, avec l'horodatage palier
    passe = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    conn = fake_db.get_connection()
    conn.execute(
        "UPDATE alert_schedule SET date_prevue_envoi = ? WHERE event_id = ?",
        (passe, event["id"]),
    )
    conn.commit()
    conn.close()

    gs.run_geocroiseurs()
    assert len(envois) == 2
    horodatage = envois[-1]["fields"][-1]
    assert horodatage["name"] == "🕐 Horodatage"
    assert "Rappel T-15min" in horodatage["value"]
    # Palier marqué envoyé → pas de doublon
    assert gs.run_geocroiseurs() == 0


def test_rappel_t15_trace_posted_messages(fake_db, monkeypatch):
    """Fix 10/10 : la trace posted_messages du rappel doit porter le VRAI
    palier (T-15min), pas « approche » — sinon la veille (jointure
    alert_schedule↔posted_messages sur event_id+palier) remonte un faux
    « alerte envoyée sans trace Discord » (cas 2026 TL6 du 10/10)."""
    from sentinelle.modules.geocroiseurs import geo_service as gs

    ids_envoyes = []

    def _envoyer_poste(payload, event_id, palier="approche"):
        fake_db.enregistrer_message_discord(event_id, palier, "msg-000", "geocroiseurs")
        ids_envoyes.append(palier)
        return True

    monkeypatch.setattr(gs, "_envoyer", _envoyer_poste)

    passage = datetime.now(timezone.utc) + timedelta(days=5)
    cle_passage = f"2025 UK9|{passage.strftime('%Y-%m-%d')}"
    monkeypatch.setattr(
        gs, "fetch_approches",
        lambda dmin, dmax, timeout=30: [_approche(cd=passage.strftime("%Y-%b-%d %H:%M"))],
    )
    monkeypatch.setattr(gs, "fetch_sbdb", lambda des, timeout=30: None)

    gs.run_geocroiseurs()
    event = fake_db.get_event_par_source("cneos", cle_passage)
    # Cycle 1 : alerte « effleure » seule, trace « approche »
    traces = fake_db.get_messages_par_event(event["id"])
    assert traces[0]["palier"] == "approche"

    # Cycle 2 : échéance du palier atteinte → rappel T-15min
    passe = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    conn = fake_db.get_connection()
    conn.execute(
        "UPDATE alert_schedule SET date_prevue_envoi = ? WHERE event_id = ?",
        (passe, event["id"]),
    )
    conn.commit()
    conn.close()
    gs.run_geocroiseurs()
    # La trace du rappel porte le VRAI palier (fix) + 1 ligne par envoi
    assert ids_envoyes == ["approche", "T-15min"]
    traces = fake_db.get_messages_par_event(event["id"])
    assert [t["palier"] for t in traces] == ["approche", "T-15min"]
    # La veille ne doit plus remonter d'incohérence sur cet event
    from sentinelle.modules.veille import veille_service as vs
    sante = vs.collecter_etat_sante(now=datetime.now(timezone.utc))
    assert sante["incoherences"] == []


def test_pas_d_alerte_sur_passage_passe(fake_db, monkeypatch):
    """1.5.3 : le cas réel 2026 SA8 (passé à 8h45, détecté à 22h48) ne doit
    JAMAIS générer d'alerte."""
    from sentinelle.modules.geocroiseurs import geo_service as gs

    passe = datetime.now(timezone.utc) - timedelta(hours=14)
    monkeypatch.setattr(
        gs, "fetch_approches",
        lambda dmin, dmax, timeout=30: [_approche(cd=passe.strftime("%Y-%b-%d %H:%M"))],
    )
    monkeypatch.setattr(gs, "fetch_sbdb", lambda des, timeout=30: None)
    assert gs.run_geocroiseurs() == 0


def test_incertitude_affichee(fake_db):
    """L'incertitude JPL (±01:00) est affichée sur la date (transparence)."""
    n = normaliser(_approche(t_sigma="01:00"), None)
    payload = construire_embed(n)
    valeurs = [f["value"] for f in payload["fields"]]
    assert any("±01:00" in v for v in valeurs)


# ── Encadré « Si impact avec la Terre » (retour utilisateur 07/10) ──

FIELD_IMPACT = "💥 Si impact avec la Terre"


def _field_impact(payload: dict):
    return next((f for f in payload["fields"] if f["name"] == FIELD_IMPACT), None)


def test_embed_encadre_impact_petit_caillou():
    """H=28 → ~9 m max : bolide atmosphérique, sans dégâts attendus."""
    n = normaliser(_approche(h="28.0"), None)
    payload = construire_embed(n)
    field = _field_impact(payload)
    assert field is not None
    assert "atmosphère" in field["value"]
    assert field["inline"] is False  # pleine largeur (valeur longue)
    # Le field reste AVANT la barre de clôture et l'horodatage
    assert payload["fields"][-1]["name"] == "🕐 Horodatage"


def test_scenario_impact_paliers_taille():
    """4 scénarios d'après le diamètre MAX de la gamme (albédo 0,05-0,25)."""
    petit = _scenario_impact(28.0)   # ~9 m max → bolide
    moyen = _scenario_impact(24.3)   # ~83 m max → airburst (Tcheliabinsk/Tunguska)
    gros = _scenario_impact(20.0)    # ~600 m max → régional
    geant = _scenario_impact(15.0)   # ~6 km max → mondial
    assert "atmosphère" in petit
    assert "Tcheliabinsk" in moyen and "Tunguska" in moyen
    assert "régionale" in gros
    assert "mondial" in geant
    assert len({petit, moyen, gros, geant}) == 4


def test_scenario_impact_taille_inconnue_pas_d_encadre():
    """H absent ou sentinelle (≥ 90) : AUCUN field impact, pas de métaphore."""
    assert _scenario_impact(None) is None
    assert _scenario_impact(95.0) is None
    n = normaliser(_approche(h=""), None)
    assert n["taille"] == "Inconnue"
    assert n["h"] is None
    assert _field_impact(construire_embed(n)) is None


def test_encadre_impact_present_sur_rappel_t15(fake_db, monkeypatch):
    """Le rappel T-15min (reconstruit depuis donnees_brutes BDD) garde l'encadré."""
    from sentinelle.modules.geocroiseurs import geo_service as gs

    envois = []

    def _fake_envoyer(payload, event_id, palier="approche"):
        envois.append(payload)
        return True

    monkeypatch.setattr(gs, "_envoyer", _fake_envoyer)
    passage = datetime.now(timezone.utc) + timedelta(minutes=20)
    monkeypatch.setattr(
        gs, "fetch_approches",
        lambda dmin, dmax, timeout=30: [
            _approche(cd=passage.strftime("%Y-%b-%d %H:%M"), h="24.3")
        ],
    )
    monkeypatch.setattr(gs, "fetch_sbdb", lambda des, timeout=30: None)

    gs.run_geocroiseurs()
    passe = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    event = fake_db.get_event_par_source(
        "cneos", f"2025 UK9|{passage.strftime('%Y-%m-%d')}"
    )
    conn = fake_db.get_connection()
    conn.execute(
        "UPDATE alert_schedule SET date_prevue_envoi = ? WHERE event_id = ?",
        (passe, event["id"]),
    )
    conn.commit()
    conn.close()

    gs.run_geocroiseurs()
    assert len(envois) == 2
    assert _field_impact(envois[0]) is not None          # alerte détection
    field_rappel = _field_impact(envois[-1])             # rappel T-15min
    assert field_rappel is not None
    assert "Tcheliabinsk" in field_rappel["value"]


def test_cycle_filtre_1ld(fake_db, monkeypatch):
    """Une approche à 1.5 LD ne génère RIEN (critère specs 4.10)."""
    from sentinelle.modules.geocroiseurs import geo_service as gs

    monkeypatch.setattr(
        gs, "fetch_approches",
        lambda dmin, dmax, timeout=30: [_approche(dist_au=str(1.5 * LD_IN_AU))],
    )
    assert gs.run_geocroiseurs() == 0
