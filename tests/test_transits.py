"""
Sentinelle Spatiale · Tests module TRANSITS (3.5)
Stations : détection mockée + logique paliers/recalcul/annulation ;
Mercure : détection réelle Skyfield (le transit du 13/11/2032 doit
être trouvé — c'est la validation contre les éphémérides NASA).
"""

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from sentinelle.modules.transits import transits_service as ts_svc
from sentinelle.modules.transits import mercure_service as mer_svc


# ── TLE ──────────────────────────────────────────────────────────

def test_epoch_tle_parsing():
    # Epoch 26271.46476993 = 2026, jour 271 de l'année (~28 sept) —
    # colonnes TLE standard (le padding de la ligne compte !)
    l1 = "1 25544U 98067A   26271.46476993  .00006013  00000+0  11848-3 0  9990"
    dt = ts_svc._epoch_tle(l1)
    assert dt.year == 2026
    assert dt.month == 9 and 26 <= dt.day <= 30


def test_fetch_tle_cache_et_structure():
    """Premier appel → réseau ; deuxième → cache (2 h)."""
    with patch.object(ts_svc.requests, "get") as mock_get:
        reponse = type("R", (), {"raise_for_status": lambda s: None,
                                 "text": "1 25544U x\n2 25544 y"})()
        mock_get.return_value = reponse
        tle1 = ts_svc.fetch_tle(99999)
        tle2 = ts_svc.fetch_tle(99999)
    assert tle1["l1"].startswith("1 25544")
    assert tle2 is tle1  # cache
    assert mock_get.call_count == 1


def test_tle_vieux_rejete():
    """TLE de plus de 14 jours → aucun transit prédit (fiction)."""
    vieux = "1 25544U 98067A   24001.00000000  .00000000  00000+0  00000-0 0  9990"
    with patch.object(ts_svc, "fetch_tle", return_value={"l1": vieux, "l2": "2 25544 y", "fetched": datetime.now(timezone.utc)}):
        assert ts_svc._charger_satellite(25544) is None


def test_rayon_apparent_reel_varie_avec_la_distance_heliocentrique():
    """F-15 : le demi-diamètre solaire réel n'est pas la constante 0,2665°."""
    from sentinelle.core.skyfield_engine import _get_ephemerides, _get_ts

    eph, ts = _get_ephemerides(), _get_ts()
    janvier = datetime(2027, 1, 3, tzinfo=timezone.utc)
    juillet = datetime(2027, 7, 4, tzinfo=timezone.utc)
    r_hiver = ts_svc._rayon_apparent_deg(
        eph, ts, eph["sun"], janvier, ts_svc.SOL_TAILLE, 43.7, 3.9
    )
    r_ete = ts_svc._rayon_apparent_deg(
        eph, ts, eph["sun"], juillet, ts_svc.SOL_TAILLE, 43.7, 3.9
    )
    assert 0.26 < r_ete < r_hiver < 0.275
    assert abs(r_hiver - ts_svc.SOL_TAILLE) > 0.001


def test_balayage_garde_une_marge_pour_les_transits_rasants():
    """Les rayons moyens ne doivent pas exclure un transit rasant avant
    la mesure au rayon réel (réserve P09-C/D)."""
    assert ts_svc.MARGE_RAYON_DEG >= 0.015
    assert ts_svc.MARGE_RAYON_DEG < ts_svc.ZONE_RAYON_KM / 100.0


# ── Fiche + embed ────────────────────────────────────────────────

def _fiche(palier=None) -> dict:
    pic = datetime(2026, 10, 15, 12, 30, tzinfo=timezone.utc)
    return {
        "station": "ISS", "code": "ISS", "sub": "iss", "cible": "soleil",
        "lieu": "site_alpha",
        "pic_utc": pic.isoformat(),
        "duree_s": 0.8, "sep_deg": 0.05, "altitude_deg": 34.0,
        "distance_km": 510.0, "bande_km": 3.6,
        "spot": {"lat": 43.4867, "lon": 4.0204},
        "distances_bande": {
            "site_alpha": {"km": 0.0, "direction": "sud"},
            "site_beta": {"km": 223.1, "direction": "sud"},
        },
        "ref_id": "TRA-20261015-ISS",
    }


def test_embed_transit_station():
    d = ts_svc.construire_embed(_fiche())
    assert "ISS" in d["title"]
    valeurs = " ".join(f["value"] for f in d["fields"])
    assert "0.8 s" in valeurs and "km" in valeurs
    assert "Réf. TRA-20261015-ISS" in d["footer"]["text"]
    # L'ancien champ séparé « Heure » a disparu : l'heure vit dans Date
    assert not any(f["name"] == "🕐 Heure" for f in d["fields"])


def test_embed_date_avec_secondes_et_bonne_fuseau():
    """Retours 30/09 : 12h15 UTC s'affichait '14h15' dans le titre et
    '12h15 (heure de Paris)' dans le champ Heure — désormais Date porte
    l'heure de Paris AVEC les secondes (un transit dure 0,5 à 3 s)."""
    pic = datetime(2026, 10, 3, 12, 15, 32, tzinfo=timezone.utc)  # = 14h15m32s Paris
    fiche = {**_fiche(), "pic_utc": pic.isoformat(), "cible": "lune"}
    d = ts_svc.construire_embed(fiche)
    champ_date = next(f for f in d["fields"] if f["name"] == "📅 Date")
    assert "14h15m32s (heure de Paris)" in champ_date["value"]
    # Le titre reste lisible (pas de secondes)
    assert "14H15" in d["title"].upper()
    assert "14h15m32s" not in d["title"]


def test_embed_zone_spot_optimal_et_distances_reelles():
    """Retours 30/09 (2e vague) : la bande passe RAREMENT sur nos points —
    l'embed donne le SPOT OPTIMAL (lat/lon) et UN SEUL lieu de rattachement
    (le plus proche, ≤ 50 km) ; durée/altitude restent dans leurs champs
    dédiés (retours 30/09 v3 : pas de redondance dans « Meilleure zone »)."""
    d = ts_svc.construire_embed(_fiche())
    champ = next(f for f in d["fields"] if "Meilleure zone" in f["name"])
    assert "Spot optimal : 43.4867° N, 4.0204° E" in champ["value"]
    assert "transit 0.8 s" not in champ["value"]          # redondance interdite
    assert "Soleil à" not in champ["value"]               # redondance interdite
    assert "Site Alpha : DANS la bande" in champ["value"]
    assert "Site Beta" not in champ["value"]           # > 50 km : masqué


def test_distance_et_direction_8_vents():
    """Direction en français, 8 vents, distance haversine."""
    # site_alpha (43.72, 3.93) → plein sud ≈ 27 km
    km, direction = ts_svc._distance_et_direction(43.72, 3.93, 43.45, 3.93)
    assert direction == "sud" and 25 < km < 32
    km, direction = ts_svc._distance_et_direction(43.72, 3.93, 43.72, 4.20)
    assert direction == "est"


def test_transit_hors_zone_50km_rejete():
    """Bande de centralité à plus de 50 km de nos deux points → PAS de
    fiche (règle specs : on n'annonce que ce qui est calculé pour nous)."""
    fiche = {**_fiche(), "distances_bande": {
        "site_alpha": {"km": 132.0, "direction": "nord"},
        "site_beta": {"km": 40.0, "direction": "sud"},
    }}
    # La fiche existe (40 km < 50) mais si les DEUX dépassaient → filtré
    fiche_hors = {**_fiche(), "distances_bande": {
        "site_alpha": {"km": 132.0, "direction": "nord"},
        "site_beta": {"km": 210.0, "direction": "sud"},
    }}
    assert ts_svc._zone_ok(fiche_hors) is False
    assert ts_svc._zone_ok(fiche) is True


def test_embed_lune_pct_et_narration():
    """Demande 30/09 : % de Lune au pic pour un transit lunaire ; pas de
    champ Lune pour un transit solaire ; narration adaptée (Lune ≠ étoile)."""
    fiche_lune = {**_fiche(), "cible": "lune"}
    with patch.object(ts_svc, "phase_lunaire", return_value={"illumination_pct": 89.4}):
        d = ts_svc.construire_embed(fiche_lune)
    champ = next(f for f in d["fields"] if f["name"] == "🌙 Lune au pic")
    assert champ["value"] == "89 %"
    assert "disque lunaire" in d["description"]

    d_sol = ts_svc.construire_embed({**_fiche(), "cible": "soleil"})
    assert not any(f["name"] == "🌙 Lune au pic" for f in d_sol["fields"])
    assert "notre étoile" in d_sol["description"]


def test_embed_palier_1j_libelle_horodatage():
    d = ts_svc.construire_embed(_fiche(), palier="1j")
    horodatage = next(f for f in d["fields"] if "Horodatage" in f["name"])
    assert "confirmation" in horodatage["value"]
    champ_zone = next(f for f in d["fields"] if "zone" in f["name"].lower())
    assert "DANS la bande" in champ_zone["value"]
    assert "Site Beta" not in champ_zone["value"]


def test_embed_annulation():
    d = ts_svc._embed_annulation(_fiche())
    assert any("ANNULÉ" in f["value"] for f in d["fields"] if f["name"] == "🕐 Horodatage")


# ── Revalidation (specs 4.8) ─────────────────────────────────────

def test_revalider_termine():
    pic = datetime.now(timezone.utc) - timedelta(hours=2)
    event = {"id": 1, "source": "celestrak", "statut": "a_venir",
             "donnees_brutes": json.dumps({**_fiche(), "pic_utc": pic.isoformat()})}
    verdict, _ = ts_svc._revalider_event(event)
    assert verdict == "termine"


def test_revalider_annule_si_bande_partie():
    """Aucun transit retrouvé dans la fenêtre → annulation."""
    pic = datetime.now(timezone.utc) + timedelta(days=3)
    event = {"id": 1, "source": "celestrak", "statut": "a_venir",
             "donnees_brutes": json.dumps({**_fiche(), "pic_utc": pic.isoformat()})}
    with (
        patch.object(ts_svc, "_charger_satellite", return_value="ok"),
        patch.object(ts_svc, "_transits_station", return_value=[]),
    ):
        verdict, fiche = ts_svc._revalider_event(event)
    assert verdict == "annule"


def test_revalider_deplace_si_ecart_10min():
    pic = datetime.now(timezone.utc) + timedelta(days=3)
    nouveau = pic + timedelta(minutes=20)  # > 10 min
    fiche_nouv = {**_fiche(), "pic_utc": nouveau.isoformat()}
    event = {"id": 1, "source": "celestrak", "statut": "a_venir",
             "donnees_brutes": json.dumps({**_fiche(), "pic_utc": pic.isoformat()})}
    with (
        patch.object(ts_svc, "_charger_satellite", return_value="ok"),
        patch.object(ts_svc, "_transits_station", return_value=[fiche_nouv]),
    ):
        verdict, fiche_maj = ts_svc._revalider_event(event)
    assert verdict == "deplace"
    assert fiche_maj["pic_utc"] == nouveau.isoformat()


def test_revalider_valide_recalcule_la_fiche():
    """Verdict 'valide' : la fiche RETOURNÉE est le recalcul fraîchement
    mesuré (spot, durée fine) — le cycle la resauvegarde."""
    pic = datetime.now(timezone.utc) + timedelta(days=3)
    quasi = {**_fiche(), "pic_utc": (pic + timedelta(minutes=2)).isoformat()}
    event = {"id": 1, "source": "celestrak", "statut": "a_venir",
             "donnees_brutes": json.dumps({**_fiche(), "pic_utc": pic.isoformat()})}
    with (
        patch.object(ts_svc, "_charger_satellite", return_value="ok"),
        patch.object(ts_svc, "_transits_station", return_value=[quasi]),
    ):
        verdict, fiche = ts_svc._revalider_event(event)
    assert verdict == "valide"
    assert fiche["pic_utc"] == quasi["pic_utc"]
    assert fiche["spot"]["lat"] == 43.4867


def test_panne_tle_ne_provoque_pas_dannulation():
    """Bug 30/09 : CelesTrak en erreur 500 → _charger_satellite None →
    l'ancien code annulait le transit (fausse annulation éditée sur
    Discord !). Maintenant : verdict 'indetermine', on retente au
    prochain cycle."""
    pic = datetime.now(timezone.utc) + timedelta(days=3)
    event = {"id": 1, "source": "celestrak", "statut": "a_venir",
             "donnees_brutes": json.dumps({**_fiche(), "pic_utc": pic.isoformat()})}
    with (
        patch.object(ts_svc, "_charger_satellite", return_value=None),
        patch.object(ts_svc, "_transits_station", return_value=[]) as mock_tr,
    ):
        verdict, fiche = ts_svc._revalider_event(event)
    assert verdict == "indetermine"
    mock_tr.assert_not_called()  # pas même tenté


def test_fausse_annulation_resurrectee():
    """Un transit marqué 'termine' pendant une panne TLE (dégât de
    l'ancien code) est réactivé quand la détection le retrouve ; le
    message 'ANNULÉ' n'est pas reparé mais l'annonce repartira."""
    pic = datetime.now(timezone.utc) + timedelta(days=3)
    fiche = {**_fiche(), "pic_utc": pic.isoformat()}
    existant = {"id": 33, "source": "celestrak", "statut": "termine",
                "titre": "t", "donnees_brutes": json.dumps(fiche)}
    with (
        patch.object(ts_svc, "_transits_station", return_value=[fiche]),
        patch.object(ts_svc.db, "get_events_par_categorie", return_value=[]),
        patch.object(ts_svc.db, "get_event_par_source", return_value=existant),
        patch.object(ts_svc.db, "maj_event") as mock_maj,
        patch.object(ts_svc.db, "supprimer_paliers_par_event"),
        patch.object(ts_svc.db, "creer_paliers_multiples"),
        patch.object(ts_svc.db, "get_paliers_a_envoyer", return_value=[]),
    ):
        actions = ts_svc.run_transits_stations(dry_run=False)
    assert actions >= 1
    kwargs = mock_maj.call_args.kwargs
    assert kwargs["statut"] == "a_venir"


def test_revalider_fiche_heritee_part_en_corrige():
    """Fiche héritée (durée aberrante type 340 s, pas de spot) → verdict
    'corrige' : BDD + PATCH des messages postés."""
    pic = datetime.now(timezone.utc) + timedelta(days=3)
    heritee = {**_fiche(), "pic_utc": pic.isoformat(), "duree_s": 340.0}
    del heritee["spot"]
    recalcule = {**_fiche(), "pic_utc": pic.isoformat()}
    event = {"id": 1, "source": "celestrak", "statut": "a_venir",
             "donnees_brutes": json.dumps(heritee)}
    with (
        patch.object(ts_svc, "_charger_satellite", return_value="ok"),
        patch.object(ts_svc, "_transits_station", return_value=[recalcule]),
    ):
        verdict, fiche = ts_svc._revalider_event(event)
    assert verdict == "corrige"
    assert "spot" in fiche


def test_fiche_heritee_montpellier_lue_comme_sjdc():
    """Les fiches héritées portent lieu='montpellier' : c'est le MÊME
    point (coordonnées remplacées) — le nom affiché devient site_alpha."""
    fiche = {**_fiche(), "lieu": "montpellier"}
    del fiche["spot"]
    d = ts_svc.construire_embed(fiche)
    champ = next(f for f in d["fields"] if "Meilleure zone" in f["name"])
    assert "Site Alpha — DANS la bande (0 km)" in champ["value"]


# ── Cycle mocké ──────────────────────────────────────────────────

def test_cycle_nouveau_transit_cree_paliers():
    """Un transit détecté → création + paliers futurs uniquement (pic à
    J-5 : les 7j sont passés → ANNONCE IMMÉDIATE au stade 3j)."""
    pic = datetime.now(timezone.utc) + timedelta(days=5)
    fiche = {**_fiche(), "pic_utc": pic.isoformat()}

    def _depuis_iss(station, cible, fenetre=None):
        return [fiche] if station["nom"] == "ISS" and cible == "soleil" else []

    with (
        patch.object(ts_svc, "_transits_station", side_effect=_depuis_iss),
        patch.object(ts_svc.db, "get_events_par_categorie", return_value=[]),
        patch.object(ts_svc.db, "get_event_par_source", return_value=None),
        patch.object(ts_svc.db, "creer_event", return_value=1) as mock_creer,
        patch.object(ts_svc.db, "creer_paliers_multiples") as mock_paliers,
        patch.object(ts_svc.db, "get_paliers_a_envoyer", return_value=[]),
        patch.object(ts_svc.db, "enregistrer_message_discord") as mock_msg,
        patch.object(ts_svc.discord_sender, "send_embed", return_value="555") as mock_send,
    ):
        actions = ts_svc.run_transits_stations(dry_run=False)
    assert actions >= 1
    kwargs = mock_creer.call_args.kwargs
    assert kwargs["source"] == "celestrak"
    noms = [p[0] for p in mock_paliers.call_args.args[1]]
    assert "7j" not in noms
    assert "1h" in noms and "3j" in noms  # pic à J-5 : 7j passé, le reste futur
    # Annonce immédiate (le 7j est déjà passé) : sinon jamais annoncé
    mock_send.assert_called_once()
    payload = mock_send.call_args.kwargs.get("payload") or mock_send.call_args.args[1]
    assert "Rappel 3j" in " ".join(f["value"] for f in payload["fields"])


def test_annonce_immediate_consomme_le_palier_correspondant():
    """Archive du 27/11 : les événements 304, 494 et 845 ont reçu deux fois
    le palier 3j — l'annonce immédiate puis le rappel programmé. L'annonce
    immédiate doit marquer ce palier pour qu'il ne reparte pas."""
    pic = datetime.now(timezone.utc) + timedelta(days=5)
    fiche = {**_fiche(), "pic_utc": pic.isoformat()}

    def _depuis_iss(station, cible, fenetre=None):
        return [fiche] if station["nom"] == "ISS" and cible == "soleil" else []

    with (
        patch.object(ts_svc, "_transits_station", side_effect=_depuis_iss),
        patch.object(ts_svc.db, "get_events_par_categorie", return_value=[]),
        patch.object(ts_svc.db, "get_event_par_source", return_value=None),
        patch.object(ts_svc.db, "creer_event", return_value=1),
        patch.object(ts_svc.db, "creer_paliers_multiples"),
        patch.object(
            ts_svc.db,
            "get_paliers_par_event",
            return_value=[
                {"id": 91, "palier": "3j", "envoye": 0},
                {"id": 92, "palier": "1j", "envoye": 0},
            ],
        ),
        patch.object(ts_svc.db, "marquer_palier_envoye") as mock_marquer,
        patch.object(ts_svc.db, "get_paliers_a_envoyer", return_value=[]),
        patch.object(ts_svc.db, "enregistrer_message_discord"),
        patch.object(ts_svc.discord_sender, "send_embed", return_value="555"),
    ):
        actions = ts_svc.run_transits_stations(dry_run=False)

    assert actions >= 1
    mock_marquer.assert_called_once_with(91)


def test_annonce_immediate_echouee_ne_consomme_pas_le_palier():
    """Si l'annonce immédiate échoue, aucun palier ne doit être marqué :
    le rappel programmé doit rester disponible pour la reprise."""
    pic = datetime.now(timezone.utc) + timedelta(days=5)
    fiche = {**_fiche(), "pic_utc": pic.isoformat()}

    def _depuis_iss(station, cible, fenetre=None):
        return [fiche] if station["nom"] == "ISS" and cible == "soleil" else []

    with (
        patch.object(ts_svc, "_transits_station", side_effect=_depuis_iss),
        patch.object(ts_svc.db, "get_events_par_categorie", return_value=[]),
        patch.object(ts_svc.db, "get_event_par_source", return_value=None),
        patch.object(ts_svc.db, "creer_event", return_value=1),
        patch.object(ts_svc.db, "creer_paliers_multiples"),
        patch.object(ts_svc.db, "get_paliers_par_event", return_value=[
            {"id": 91, "palier": "3j", "envoye": 0},
        ]),
        patch.object(ts_svc.db, "marquer_palier_envoye") as mock_marquer,
        patch.object(ts_svc.db, "get_paliers_a_envoyer", return_value=[]),
        patch.object(ts_svc.db, "enregistrer_message_discord"),
        patch.object(ts_svc, "_envoyer_avec_carte", return_value=None),
    ):
        actions = ts_svc.run_transits_stations(dry_run=False)

    assert actions >= 1
    mock_marquer.assert_not_called()


def test_cycle_transit_7j_pas_dannonce_immediate():
    """Transit détecté à J+8 du pic : le palier 7j est futur → création
    + paliers, PAS d'annonce immédiate (elle partira au palier)."""
    pic = datetime.now(timezone.utc) + timedelta(days=8)
    fiche = {**_fiche(), "pic_utc": pic.isoformat()}

    def _depuis_iss(station, cible, fenetre=None):
        return [fiche] if station["nom"] == "ISS" and cible == "soleil" else []

    with (
        patch.object(ts_svc, "_transits_station", side_effect=_depuis_iss),
        patch.object(ts_svc.db, "get_events_par_categorie", return_value=[]),
        patch.object(ts_svc.db, "get_event_par_source", return_value=None),
        patch.object(ts_svc.db, "creer_event", return_value=1),
        patch.object(ts_svc.db, "creer_paliers_multiples"),
        patch.object(ts_svc.db, "get_paliers_a_envoyer", return_value=[]),
        patch.object(ts_svc.discord_sender, "send_embed") as mock_send,
    ):
        actions = ts_svc.run_transits_stations(dry_run=False)
    assert actions >= 1
    mock_send.assert_not_called()


def test_cycle_annulation_patche_message():
    """Transit annulé au recalcul → PATCH du message déjà posté."""
    pic = datetime.now(timezone.utc) + timedelta(days=3)
    fiche = {**_fiche(), "pic_utc": pic.isoformat()}
    event = {"id": 9, "source": "celestrak", "statut": "a_venir", "titre": "t",
             "donnees_brutes": json.dumps(fiche)}
    with (
        patch.object(ts_svc.db, "get_events_par_categorie", return_value=[event]),
        patch.object(ts_svc.db, "get_event_par_source", return_value=None),
        patch.object(ts_svc.db, "maj_event") as mock_maj,
        patch.object(ts_svc.db, "supprimer_paliers_par_event") as mock_del,
        patch.object(ts_svc.db, "get_messages_par_event", return_value=[{"message_id_discord": "777"}]),
        patch.object(ts_svc, "_charger_satellite", return_value="ok"),
        patch.object(ts_svc, "_transits_station", return_value=[]),
        patch.object(ts_svc.db, "get_paliers_a_envoyer", return_value=[]),
        patch.object(ts_svc.discord_sender, "edit_embed", return_value=True) as mock_edit,
    ):
        actions = ts_svc.run_transits_stations(dry_run=False)
    assert actions == 1
    mock_maj.assert_called_once()
    assert mock_maj.call_args.kwargs["statut"] == "termine"
    mock_del.assert_called_once_with(9)
    mock_edit.assert_called_once()
    assert mock_edit.call_args.args[1] == "777"


# ── MERCURE : détection réelle (validation éphémérides) ─────────

def test_transit_mercure_2032_detecte():
    """Le prochain transit de Mercure (13 novembre 2032) doit être détecté."""
    transits = mer_svc.detecter_transits_mercure(nb_annees=7)
    dates = [t["pic_utc"][:10] for t in transits]
    assert "2032-11-13" in dates, f"transit 2032 manquant : {dates}"
    match = next(t for t in transits if t["pic_utc"].startswith("2032-11-13"))
    assert 2 < match["duree_h"] < 12  # durée réelle de l'ordre de 4-9 h


def test_fiche_mercure_structure():
    transits = mer_svc.detecter_transits_mercure(nb_annees=7)
    match = next(t for t in transits if t["pic_utc"].startswith("2032-11-13"))
    fiche = mer_svc.construire_fiche(match)
    assert set(fiche["hauteurs_soleil"]) == {"site_alpha", "site_beta"}
    assert fiche["visible_ici"] in (True, False)


def test_embed_mercure():
    transits = mer_svc.detecter_transits_mercure(nb_annees=7)
    match = next(t for t in transits if t["pic_utc"].startswith("2032-11-13"))
    fiche = mer_svc.construire_fiche(match)
    fiche["ref_id"] = "MER-20321113-MER"
    d = mer_svc.construire_embed(fiche)
    assert "MERCURE" in d["title"].upper()
    assert "Réf. MER-20321113-MER" in d["footer"]["text"]


def test_mercure_hors_visibilite_ignore():
    """Visible=False → pas d'event (specs 4.7 : pas de fausse alerte)."""
    transit = {"pic_utc": "2032-11-13T08:54:00+00:00",
               "debut_utc": "2032-11-13T08:40:00+00:00",
               "fin_utc": "2032-11-13T12:10:00+00:00",
               "duree_h": 3.5, "sep_min_deg": 0.15}
    fiche = mer_svc.construire_fiche(transit)
    fiche["visible_ici"] = False
    with (
        patch.object(mer_svc, "detecter_transits_mercure", return_value=[transit]),
        patch.object(mer_svc, "construire_fiche", return_value=fiche),
        patch.object(mer_svc.db, "creer_event") as mock_creer,
    ):
        mer_svc.run_transits_mercure(dry_run=False)
    mock_creer.assert_not_called()


# ── Réveils one-shot (fix 02/10) ──────────────────────────────────
# Le cron transits est HORAIRE ("0 * * * *") : sans réveil programmé, le
# palier « 1h » partait au premier tick plein APRÈS pic−1h, soit jusqu'à
# ~59 min de retard — et pour un pic à 14h00m30s, l'alerte H-1 arrivait
# APRÈS le transit. Constat du 02/10 sur les rappels « 1j » : Tiangong pic
# 9h04m38 annoncé à 10h00, ISS pic 14h15m06 annoncé à 15h00 (ticks horaires).


def _evenement_transit_avec_palier(palier="1h", dans_heures=6.0):
    from sentinelle.core import database as db

    pic = datetime.now(timezone.utc) + timedelta(hours=dans_heures)
    event_id = db.creer_event(
        categorie="transits",
        titre="TRANSIT ISS — test réveil",
        sous_categorie="iss",
        description="{}",
        date_evenement=pic.isoformat(),
        statut="a_venir",
        donnees_brutes={"station": "ISS", "sub": "iss"},
        source="test",
        external_id="test-reveil-transits-1h",
    )
    echeance = pic - timedelta(hours=1)
    db.creer_paliers_multiples(event_id, [(palier, echeance.isoformat())])
    return event_id, echeance


def test_stations_programme_reveil_1h_a_lecheance_exacte():
    """Le palier « 1h » part à l'échéance PILE (+ marge 8 s), pas au tick
    cron suivant : c'est ce one-shot qui rend l'alerte H-1 exploitable."""
    from tests.test_superviseur import _avec_scheduler_actif

    event_id, echeance = _evenement_transit_avec_palier()
    patcher, fake = _avec_scheduler_actif()
    with patcher, patch.object(ts_svc, "_transits_station", return_value=[]):
        ts_svc.run_transits_stations(dry_run=False)

    cible = f"reveil_transits_transits{event_id}_1h"
    planifie = [p for p in fake.planifies if p[1] == cible]
    assert planifie, f"aucun réveil planifié : {[p[1] for p in fake.planifies]}"
    module, job_id, run_at = planifie[0]
    assert module == "transits"
    assert 0 <= (run_at - echeance).total_seconds() <= 8.5


def test_mercure_programme_les_reveils_transits():
    """Mercure écrit ses events dans la MÊME catégorie « transits » : ses
    paliers partent donc eux aussi à l'échéance exacte."""
    from sentinelle.core import scheduler as scheduler_mod
    from tests.test_superviseur import _avec_scheduler_actif

    _evenement_transit_avec_palier(palier="30m", dans_heures=4.0)
    patcher, fake = _avec_scheduler_actif()
    with patcher, patch.object(
        mer_svc, "detecter_transits_mercure", return_value=[]
    ), patch.object(
        scheduler_mod, "programmer_reveils_categorie",
        wraps=scheduler_mod.programmer_reveils_categorie,
    ) as spy:
        mer_svc.run_transits_mercure(dry_run=False)

    spy.assert_called_with("transits", "transits")
    assert fake.planifies, "le service Mercure n'a planifié aucun réveil"
