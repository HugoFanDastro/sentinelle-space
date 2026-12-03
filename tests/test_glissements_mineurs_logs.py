"""
Sentinelle Spatiale · Trace anti-flood des micro-glissements LL2 (#logs)

Retour utilisateur 06/10 : « lors de ces actions silencieuses, je serai
notifié dans les logs ? » — un glissement ≤ 90 s ne produit NI fiche NI
message temps réel (voulu : LL2 réajuste `net` de quelques secondes en
continu), MAIS silencieux ≠ invisible : chaque glissement est compté en
base et le résumé part en UN SEUL message #logs par jour (jamais un
message par glissement), au premier cycle du lendemain.
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from sentinelle.core import database as db
from sentinelle.modules.lancements import launch_service as ls


def _hier_paris() -> str:
    return ls._jour_paris(datetime.now(timezone.utc) - timedelta(days=1))


def _etat_jour(jour: str, total: int, missions: dict) -> None:
    db.sauvegarder_state(
        ls.CLE_STATE_GLISS,
        donnees_etat={"jour": jour, "total": total, "missions": missions},
    )


# ── 1. Comptage silencieux (aucun envoi Discord) ─────────────────


def test_glissement_mineur_compte_sans_envoi():
    _etat_jour(ls._jour_paris(), 0, {})
    with patch.object(ls, "_poster_sur_logs") as mock_post:
        ls.noter_glissement_mineur("SDA Tranche 1", 44)

    etat = db.charger_state(ls.CLE_STATE_GLISS)["donnees_etat"]
    assert etat["total"] == 1
    assert etat["missions"]["SDA Tranche 1"] == [44]
    mock_post.assert_not_called(), (
        "le comptage ne doit JAMAIS poster : le résumé part au flush quotidien"
    )


def test_plusieurs_glissements_cumules_par_mission():
    _etat_jour(ls._jour_paris(), 0, {})
    ls.noter_glissement_mineur("SDA", 21)
    ls.noter_glissement_mineur("SDA", 44)
    ls.noter_glissement_mineur("USSF-75", 7)

    etat = db.charger_state(ls.CLE_STATE_GLISS)["donnees_etat"]
    assert etat["total"] == 3
    assert etat["missions"]["SDA"] == [21, 44]
    assert etat["missions"]["USSF-75"] == [7]


def test_comptage_survie_changement_de_jour_sans_flush():
    """Le lot du jour est réinitialisé quand le jour change : la trace de
    la veille a déjà été flushée au premier cycle du nouveau jour."""
    _etat_jour(_hier_paris(), 5, {"X": [1] * 5})
    # Le flush de la veille est passé (c'est LE cycle qui a vu le
    # changement de jour) → le compteur repart de zéro.
    ls.noter_glissement_mineur("SDA", 12)
    etat = db.charger_state(ls.CLE_STATE_GLISS)["donnees_etat"]
    assert etat == {"jour": ls._jour_paris(), "total": 1, "missions": {"SDA": [12]}}


def test_comptage_ne_jette_jamais_le_cycle():
    """Best-effort : une panne BDD ne doit pas casser le cycle lancements."""
    with patch.object(db, "charger_state", side_effect=RuntimeError("boom")):
        ls.noter_glissement_mineur("SDA", 44)  # ne lève pas


# ── 2. Anti-flood : UN résumé par jour ───────────────────────────


def test_resume_ne_part_pas_pendant_la_journee():
    """Un glissement compté AUJOURD'HUI ne posterait qu'un résumé
    partiel : le message part au premier cycle de demain."""
    ls.noter_glissement_mineur("SDA", 44)
    with patch.object(ls, "_poster_sur_logs") as mock_post:
        assert ls._flush_resume_glissements() is False
    mock_post.assert_not_called()


def test_resume_quotidien_part_le_lendemain_puis_raz():
    _etat_jour(_hier_paris(), 3, {"SDA": [21, 44], "USSF-75": [7]})
    with patch.object(ls, "_poster_sur_logs", return_value=True) as mock_post:
        assert ls._flush_resume_glissements() is True

    mock_post.assert_called_once()
    description = mock_post.call_args.args[0]["embeds"][0]["description"]
    assert "3 micro-glissements" in description
    assert "SDA" in description and "21 s, 44 s" in description
    assert "USSF-75" in description and "7 s" in description
    assert "≤ 90 s" in description
    titre = mock_post.call_args.args[0]["embeds"][0]["title"]
    assert "RÉSUMÉ" in titre
    assert mock_post.call_args.args[0]["username"] == "⚙️ Radar silencieux"

    # Compteur remis à zéro : pas de re-post le cycle suivant
    assert db.charger_state(ls.CLE_STATE_GLISS)["donnees_etat"] is None
    with patch.object(ls, "_poster_sur_logs") as mock_post2:
        assert ls._flush_resume_glissements() is False
    mock_post2.assert_not_called()


def test_anti_doublon_si_discord_ko():
    """Discord KO : le lot est purgé quand même — aucun re-post en boucle
    à chaque cycle (convention anti-doublon de l'actus, 05/10)."""
    _etat_jour(_hier_paris(), 1, {"SDA": [44]})
    with patch.object(ls, "_poster_sur_logs", return_value=False) as mock_post:
        assert ls._flush_resume_glissements() is False
        # Le cycle suivant ne retente PAS le même résumé
        assert ls._flush_resume_glissements() is False
    mock_post.assert_called_once()


def test_sans_lot_rien_ne_part():
    assert ls._flush_resume_glissements() is False


def test_lot_vide_total_zero_ne_part_pas():
    _etat_jour(_hier_paris(), 0, {})
    with patch.object(ls, "_poster_sur_logs") as mock_post:
        assert ls._flush_resume_glissements() is False
    mock_post.assert_not_called()


# ── 3. Format du message #logs ───────────────────────────────────


def test_poster_sur_logs_transmet_le_payload():
    payload = {"embeds": [{"title": "x"}], "username": "⚙️ Radar silencieux"}
    with (
        patch.object(ls.config, "get_webhook",
                     return_value="https://discord.com/api/webhooks/x"),
        patch.object(ls.requests, "post", return_value=type(
            "R", (), {"status_code": 204})()) as mock_post,
    ):
        assert ls._poster_sur_logs(payload) is True

    _, kwargs = mock_post.call_args
    assert kwargs["json"] == payload
    assert kwargs["json"]["username"] == "⚙️ Radar silencieux"


def test_poster_sur_logs_sans_webhook_est_silencieux():
    with patch.object(ls.config, "get_webhook", side_effect=RuntimeError("no")):
        assert ls._poster_sur_logs({}) is False


def test_jour_fr_depuis_iso():
    assert ls._jour_fr_depuis_iso("2026-10-05") == "5 octobre 2026"
    assert ls._jour_fr_depuis_iso("bogus") == "bogus"


# ── 4. Intégration : le cycle complet compte et flush ────────────


def test_cycle_lancements_compte_le_glissement_mineur():
    """Rejoue le glissement SDA de 21 s (nuit du 04 au 05/10) : aucune
    fiche Discord, MAIS le glissement est compté pour le résumé."""
    event_id = db.creer_event(
        categorie="lancements",
        titre="Falcon 9 Block 5 | SDA Tranche 1 Transport Layer A — glissement",
        sous_categorie="spacex",
        description=None,
        date_evenement="2026-10-05T08:17:00Z",
        statut="a_venir",
        donnees_brutes={
            "net_utc": "2026-10-05T08:17:00Z",
            "date_precise": True,
            "status": "TBC",
            "ref_id": "LNC-20261005-SPX",
            "mission_name": "SDA Tranche 1 Transport Layer A",
            "rocket": "Falcon 9 Block 5",
            "payload": "SDA Tranche 1",
            "launch_site": "SLC-4E",
            "orbit": "Polar",
            "operator": "SpaceX",
            "sous_categorie": "spacex",
            "external_id": "ll2-sda-t1a",
        },
        source="ll2",
        external_id="ll2-sda-t1a",
    )
    glisse = {
        "id": "ll2-sda-t1a",
        "name": "Falcon 9 | SDA Tranche 1 Transport Layer A",
        "net": "2026-10-05T08:17:21Z",
        "net_precision": {"abbrev": "SEC", "name": "Second"},
        "probability": None,
        "status": {"abbrev": "Go", "name": "Go for Launch"},
        "launch_service_provider": {"name": "SpaceX"},
        "rocket": {"configuration": {"full_name": "Falcon 9 Block 5"}},
        "mission": {"name": "SDA Tranche 1 Transport Layer A",
                    "type": "Government/Top Secret",
                    "orbit": {"name": "Polar Orbit"}},
        "pad": {"name": "SLC-4E", "location": {"name": "Vandenberg SFB, CA, USA"}},
    }

    with (
        patch.object(ls, "fetch_lancements", return_value=[glisse]),
        patch.object(ls, "fetch_inventaire", return_value=[]),
        patch.object(ls, "_ll2_autorise", return_value=True),
        patch.object(ls, "filtrer_lancements", side_effect=lambda x: x),
        patch.object(ls.discord_sender, "edit_embed"),
        patch.object(ls.discord_sender, "send_embed", return_value="999"),
        patch.object(ls, "_poster_sur_logs") as mock_post,
    ):
        ls.run_lancements(dry_run=False)

    mock_post.assert_not_called(), (
        "le résumé ne part PAS le jour même (anti-flood) même quand un "
        "glissement vient d'être compté"
    )
    etat = db.charger_state(ls.CLE_STATE_GLISS)["donnees_etat"]
    assert etat["total"] == 1
    assert etat["missions"]["Falcon 9 | SDA Tranche 1 Transport Layer A"] == [21]
    # silence ≠ oubli : la date de l'événement est bien à jour
    event = db.get_event(event_id)
    assert "08:17:21" in str(event["date_evenement"])
    assert "report" not in [
        m["palier"] for m in db.get_messages_par_event(event_id)
    ]


def test_cycle_sans_ll2_flush_quand_meme_le_resume():
    """Budget API épuisé / panne LL2 : le cycle « sans LL2 » doit quand
    même porter le résumé de la veille (sinon il n'aurait jamais lieu les
    jours de throttle)."""
    _etat_jour(_hier_paris(), 2, {"SDA": [21, 44]})
    with (
        patch.object(ls, "_ll2_autorise", return_value=False),
        patch.object(ls, "_envoyer_paliers_dus", return_value=0),
        patch("sentinelle.core.scheduler.programmer_reveils_categorie"),
        patch.object(ls, "_poster_sur_logs", return_value=True) as mock_post,
    ):
        ls.run_lancements(dry_run=False)

    mock_post.assert_called_once()
    assert db.charger_state(ls.CLE_STATE_GLISS)["donnees_etat"] is None


def test_dry_run_ne_compte_pas_ni_ne_flush():
    """`--once dry` : aucune trace comptée, aucun résumé consommé."""
    _etat_jour(_hier_paris(), 2, {"SDA": [21, 44]})
    event_id = db.creer_event(
        categorie="lancements",
        titre="Falcon 9 Block 5 | SDA dry-run",
        sous_categorie="spacex",
        description=None,
        date_evenement="2026-10-05T08:17:00Z",
        statut="a_venir",
        donnees_brutes={
            "net_utc": "2026-10-05T08:17:00Z",
            "date_precise": True,
            "status": "Go",
            "ref_id": "LNC-20261005-SPX",
            "mission_name": "SDA dry-run",
            "sous_categorie": "spacex",
            "external_id": "ll2-dry",
        },
        source="ll2",
        external_id="ll2-dry",
    )
    glisse = {
        "id": "ll2-dry",
        "name": "Falcon 9 | SDA dry-run",
        "net": "2026-10-05T08:17:30Z",
        "net_precision": {"abbrev": "SEC", "name": "Second"},
        "probability": None,
        "status": {"abbrev": "Go", "name": "Go for Launch"},
        "launch_service_provider": {"name": "SpaceX"},
        "rocket": {"configuration": {"full_name": "Falcon 9 Block 5"}},
        "mission": {"name": "SDA dry-run", "type": "Government/Top Secret",
                    "orbit": {"name": "Polar Orbit"}},
        "pad": {"name": "SLC-4E", "location": {"name": "Vandenberg SFB, CA, USA"}},
    }

    with (
        patch.object(ls, "fetch_lancements", return_value=[glisse]),
        patch.object(ls, "fetch_inventaire", return_value=[]),
        patch.object(ls, "_ll2_autorise", return_value=True),
        patch.object(ls, "filtrer_lancements", side_effect=lambda x: x),
        patch.object(ls.discord_sender, "edit_embed"),
        patch.object(ls.discord_sender, "send_embed", return_value="999"),
        patch.object(ls, "_poster_sur_logs") as mock_post,
    ):
        ls.run_lancements(dry_run=True)

    mock_post.assert_not_called()
    etat = db.charger_state(ls.CLE_STATE_GLISS)["donnees_etat"]
    assert etat["total"] == 2, (
        "un dry-run ne doit ni compter de glissement fantôme ni consommer le lot"
    )
    assert etat["missions"] == {"SDA": [21, 44]}
    assert event_id  # l'event existe (créé pour le test)
