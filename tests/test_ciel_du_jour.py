"""
Sentinelle Spatiale · Tests module CIEL DU JOUR (3.6)
Fenêtre Paris, lignes horodatées, anti-doublon par jour, cycle mocké.
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from sentinelle.modules.ciel_du_jour import recap_service as rs


# ── Fenêtre du jour ──────────────────────────────────────────────

def test_fenetre_du_jour_24h():
    debut, fin, libelle = rs.fenetre_du_jour(
        datetime(2026, 9, 30, 0, 5, tzinfo=timezone.utc)  # 02h05 Paris
    )
    # La journée du 29 (00h00 → minuit Paris)
    assert (fin - debut) == timedelta(hours=24)
    assert fin <= datetime(2026, 9, 30, 0, 5, tzinfo=timezone.utc)
    assert debut < fin


def test_fenetre_du_jour_libelle_francais():
    """Retour 30/09 : 'Journée du Tuesday' → libellé FR, sans locale OS."""
    _, _, libelle = rs.fenetre_du_jour(
        datetime(2026, 9, 30, 0, 5, tzinfo=timezone.utc)
    )
    assert libelle == "Mardi 29 septembre"
    assert "Tuesday" not in libelle and "September" not in libelle


def test_lignes_du_jour_horodatage_paris():
    """Un message posté à 21h02 UTC doit être libellé 23h02 (Paris, été)."""
    rows = [{
        "date_envoi": datetime(2026, 9, 29, 21, 2, tzinfo=timezone.utc).isoformat(),
        "categorie": "apod",
        "titre": "Image du jour (APOD)",
        "webhook_utilise": "apod",
    }]
    lignes = rs.lignes_du_jour(rows)
    assert lignes == ["23h02 — Image du jour (APOD)"]


def test_lignes_du_jour_date_naive_utc():
    """datetime('now') SQLite = UTC naïf → traité comme UTC."""
    rows = [{
        "date_envoi": "2026-09-29T21:02:00",
        "categorie": "lancements",
        "titre": "Lancement Crew-13",
        "webhook_utilise": "lancements",
    }]
    lignes = rs.lignes_du_jour(rows)
    assert lignes[0].startswith("23h02 — Lancement Crew-13")


def test_lignes_du_jour_tri_chronologique():
    base = datetime(2026, 9, 29, tzinfo=timezone.utc)
    rows = [
        {"date_envoi": (base + timedelta(hours=20)).isoformat(), "categorie": "aurores", "titre": "Aurores", "webhook_utilise": "aurores"},
        {"date_envoi": (base + timedelta(hours=6)).isoformat(), "categorie": "lancements", "titre": "Lancement", "webhook_utilise": "lancements"},
        {"date_envoi": (base + timedelta(hours=12)).isoformat(), "categorie": "apod", "titre": "APOD", "webhook_utilise": "apod"},
    ]
    lignes = rs.lignes_du_jour(rows)
    heures = [l.split(" — ")[0] for l in lignes]
    minutes = [int(h.split("h")[0]) * 60 + int(h.split("h")[1]) for h in heures]
    assert minutes == sorted(minutes)  # contrat : la fonction TRIE


# ── Anti-doublon (source_state) ──────────────────────────────────

def test_run_deja_envoye():
    debut = datetime(2026, 9, 29, 0, 0, tzinfo=timezone.utc)
    with (
        patch.object(rs, "fenetre_du_jour", return_value=(debut, debut + timedelta(days=1), "Mardi 29 septembre")),
        patch.object(rs.db, "charger_state", return_value={"donnees_etat": {"jour": "2026-09-29"}}),
        patch.object(rs.db, "get_messages_par_periode") as mock_msg,
    ):
        result = rs.run_ciel_du_jour(dry_run=False)
    assert result == 0
    mock_msg.assert_not_called()


# ── Cycle mocké ──────────────────────────────────────────────────

def _rows(n=2) -> list[dict]:
    base = datetime(2026, 9, 29, 10, 0, tzinfo=timezone.utc)
    return [
        {
            "date_envoi": (base + timedelta(hours=i)).isoformat(),
            "categorie": ["lancements", "apod", "aurores", "geocroiseurs"][i % 4],
            "titre": f"Événement {i}",
            "webhook_utilise": ["lancements", "apod", "aurores", "geocroiseurs"][i % 4],
        }
        for i in range(n)
    ]


def test_run_envoi_recap():
    with (
        patch.object(rs, "fenetre_du_jour", return_value=(
            datetime(2026, 9, 29, 0, 0, tzinfo=timezone.utc),
            datetime(2026, 9, 30, 0, 0, tzinfo=timezone.utc),
            "Mardi 29 septembre",
        )),
        patch.object(rs.db, "charger_state", return_value=None),
        patch.object(rs.db, "get_messages_par_periode", return_value=_rows(3)) as mock_msg,
        patch.object(rs.db, "sauvegarder_state") as mock_save,
        patch.object(rs.discord_sender, "send_embed", return_value="888") as mock_send,
    ):
        result = rs.run_ciel_du_jour(dry_run=False)
    assert result == 1
    mock_msg.assert_called_once()
    mock_send.assert_called_once()
    args = mock_send.call_args.args
    assert args[0] == "ciel_du_jour"
    payload = args[1]
    assert "3 ALERTE(S)" in payload["title"].upper()
    mock_save.assert_called_once()


def test_run_exclut_salon_logs():
    """Les messages techniques du salon logs ne polluent pas le récap public."""
    rows = _rows(1) + [{
        "date_envoi": datetime(2026, 9, 29, 15, 0, tzinfo=timezone.utc).isoformat(),
        "categorie": "logs",
        "titre": "Erreur rate limit",
        "webhook_utilise": "logs",
    }]
    with (
        patch.object(rs, "fenetre_du_jour", return_value=(
            datetime(2026, 9, 29, 0, 0, tzinfo=timezone.utc),
            datetime(2026, 9, 30, 0, 0, tzinfo=timezone.utc),
            "Mardi 29 septembre",
        )),
        patch.object(rs.db, "charger_state", return_value=None),
        patch.object(rs.db, "get_messages_par_periode", return_value=rows),
        patch.object(rs.db, "sauvegarder_state") as mock_save,
        patch.object(rs.discord_sender, "send_embed", return_value="889") as mock_send,
    ):
        result = rs.run_ciel_du_jour(dry_run=False)
    assert result == 1
    payload = mock_send.call_args.args[1]
    # Le récap ne contient PAS l'erreur technique
    assert "rate limit" not in payload["description"]
    assert "1 ALERTE(S)" in payload["title"].upper()


def test_run_exclut_messages_publics():
    """Retour 13/11 : le récap du 12/11 comptait 29 alertes alors que 8
    étaient les copies `public:*` du serveur communautaire (mêmes tirs,
    missions et exoplanètes). Le salon privé ne doit résumer que le privé.
    """
    rows = _rows(2) + [
        {
            "date_envoi": datetime(2026, 9, 29, 13, 0, tzinfo=timezone.utc).isoformat(),
            "categorie": "lancements",
            "titre": "Événement public lancement",
            "webhook_utilise": "public:lancements",
        },
        {
            "date_envoi": datetime(2026, 9, 29, 14, 0, tzinfo=timezone.utc).isoformat(),
            "categorie": "missions",
            "titre": "Événement public mission",
            "webhook_utilise": "public:missions",
        },
    ]
    with (
        patch.object(rs, "fenetre_du_jour", return_value=(
            datetime(2026, 9, 29, 0, 0, tzinfo=timezone.utc),
            datetime(2026, 9, 30, 0, 0, tzinfo=timezone.utc),
            "Mardi 29 septembre",
        )),
        patch.object(rs.db, "charger_state", return_value=None),
        patch.object(rs.db, "get_messages_par_periode", return_value=rows),
        patch.object(rs.db, "sauvegarder_state"),
        patch.object(rs.discord_sender, "send_embed", return_value="890") as mock_send,
    ):
        result = rs.run_ciel_du_jour(dry_run=False)
    assert result == 1
    payload = mock_send.call_args.args[1]
    assert "2 ALERTE(S)" in payload["title"].upper()
    assert "Événement 0" in payload["description"]
    assert "Événement 1" in payload["description"]
    assert "Événement public" not in payload["description"]


def test_run_journee_vide_nenvoie_rien():
    """Retour test 48 h (30/09) : pas de récap 'Aucune alerte' — le jour
    calme ne produit AUCUN message (et est marqué fait, sans retry)."""
    with (
        patch.object(rs, "fenetre_du_jour", return_value=(
            datetime(2026, 9, 29, 0, 0, tzinfo=timezone.utc),
            datetime(2026, 9, 30, 0, 0, tzinfo=timezone.utc),
            "Mardi 29 septembre",
        )),
        patch.object(rs.db, "charger_state", return_value=None),
        patch.object(rs.db, "get_messages_par_periode", return_value=[]),
        patch.object(rs.db, "sauvegarder_state") as mock_save,
        patch.object(rs.discord_sender, "send_embed") as mock_send,
    ):
        result = rs.run_ciel_du_jour(dry_run=False)
    assert result == 0
    mock_send.assert_not_called()          # aucun message vide
    mock_save.assert_called_once()         # jour marqué fait (pas de retry)


def test_run_dry_run_ne_marque_pas():
    with (
        patch.object(rs, "fenetre_du_jour", return_value=(
            datetime(2026, 9, 29, 0, 0, tzinfo=timezone.utc),
            datetime(2026, 9, 30, 0, 0, tzinfo=timezone.utc),
            "Mardi 29 septembre",
        )),
        patch.object(rs.db, "charger_state", return_value=None),
        patch.object(rs.db, "get_messages_par_periode", return_value=_rows(2)),
        patch.object(rs.db, "sauvegarder_state") as mock_save,
        patch.object(rs.discord_sender, "send_embed") as mock_send,
    ):
        result = rs.run_ciel_du_jour(dry_run=True)
    assert result == 1
    mock_send.assert_not_called()
    mock_save.assert_not_called()


def test_run_echec_envoi_pas_marque():
    with (
        patch.object(rs, "fenetre_du_jour", return_value=(
            datetime(2026, 9, 29, 0, 0, tzinfo=timezone.utc),
            datetime(2026, 9, 30, 0, 0, tzinfo=timezone.utc),
            "Mardi 29 septembre",
        )),
        patch.object(rs.db, "charger_state", return_value=None),
        patch.object(rs.db, "get_messages_par_periode", return_value=_rows(1)),
        patch.object(rs.db, "sauvegarder_state") as mock_save,
        patch.object(rs.discord_sender, "send_embed", return_value=None),
    ):
        result = rs.run_ciel_du_jour(dry_run=False)
    assert result == 0
    mock_save.assert_not_called()  # retry au prochain cycle
