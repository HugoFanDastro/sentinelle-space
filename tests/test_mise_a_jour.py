"""
Sentinelle Spatiale · Tests mécanique MISE À JOUR (retour 29/09)
PATCH du message original via posted_messages + petite annonce de
rectification, anti-spam (interval 30 min, max 3 annonces).
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from sentinelle.core import database as db
from sentinelle.core import mise_a_jour as maj


@pytest.fixture
def fake_db(monkeypatch, tmp_path):
    import sentinelle.core.database as database

    monkeypatch.setattr(database, "DB_PATH", tmp_path / "test_maj.db")
    database.appliquer_migrations()
    yield database


def _event_avec_message(db_module, palier="detection"):
    """Un event + un message original enregistré (cas nominal)."""
    event_id = db_module.creer_event(
        categorie="cometes", titre="Comète test",
        source="sbdb", external_id="X/2026 T1 (Testa)-OBS",
    )
    db_module.enregistrer_message_discord(event_id, palier, "111222333", "cometes")
    return event_id


def test_patch_et_annonce_envoyes(fake_db):
    """Cas nominal : PATCH du message original + annonce, l'annonce est
    enregistrée avec palier='maj' (compteur anti-spam)."""
    event_id = _event_avec_message(db)

    with (
        patch.object(maj.discord_sender, "edit_embed", return_value=True) as mock_edit,
        patch.object(maj.discord_sender, "send_embed", return_value="444555666") as mock_send,
    ):
        ok = maj.notifier_mise_a_jour(
            event_id=event_id,
            resume="La magnitude a changé.",
            categorie="cometes",
            nouvel_embed={"title": "NOUVEAU"},
            details="Magnitude : 12.0 → 11.2",
        )

    assert ok is True
    # PATCH : le message ORIGINAL (111222333), pas l'annonce
    mock_edit.assert_called_once()
    assert mock_edit.call_args.args[1] == "111222333"
    assert mock_edit.call_args.args[2] == {"title": "NOUVEAU"}
    # Annonce envoyée et enregistrée
    mock_send.assert_called_once()
    messages = db.get_messages_par_event(event_id)
    assert any(m["palier"] == "maj" and m["message_id_discord"] == "444555666"
               for m in messages)


def test_annonce_embed_structure(fake_db):
    """L'annonce est explicite : QUEL objet, QUELLE référence rectifiée,
    QUOI a changé (retour utilisateur 29/09)."""
    embed = maj._embed_annonce(
        objet="C/2026 A1", categorie="cometes", sous_categorie=None,
        resume="La magnitude a changé.", details="Magnitude : 12 → 11",
        ref_id="COM-20260929-C/2026A1",
    )
    assert "DONNÉES RECTIFIÉES" in embed["title"]
    assert "C/2026 A1" in embed["title"]                      # l'objet dans le titre
    noms = [f["name"] for f in embed["fields"]]
    assert any("Message rectifié" in n for n in noms)          # la réf pointée
    assert any("Ce qui change" in n for n in noms)             # le quoi
    valeurs = " ".join(f["value"] for f in embed["fields"])
    assert "COM-20260929" in valeurs                           # réf affichée
    assert "MISE À JOUR" in embed["description"]


def test_anti_spam_deux_maj_rapprochees(fake_db):
    """Deux MAJ à moins de 30 min : la seconde PATCH sans annonce."""
    event_id = _event_avec_message(db)

    with (
        patch.object(maj.discord_sender, "edit_embed", return_value=True),
        patch.object(maj.discord_sender, "send_embed", return_value="A1") as mock_send,
    ):
        assert maj.notifier_mise_a_jour(
            event_id=event_id, resume="MAJ 1", categorie="cometes",
            nouvel_embed={"title": "V1"},
        )
        assert maj.notifier_mise_a_jour(
            event_id=event_id, resume="MAJ 2", categorie="cometes",
            nouvel_embed={"title": "V2"},
        )
    # Une seule annonce postée au total
    assert mock_send.call_count == 1


def test_anti_spam_max_annonces(fake_db):
    """Au-delà de MAX_MAJ_PAR_EVENT (3), PATCH silencieux définitif."""
    event_id = _event_avec_message(db)
    # Simuler 3 annonces déjà présentes
    for i in range(maj.MAX_MAJ_PAR_EVENT):
        db.enregistrer_message_discord(event_id, "maj", f"annonce-{i}", "cometes")

    with (
        patch.object(maj.discord_sender, "edit_embed", return_value=True) as mock_edit,
        patch.object(maj.discord_sender, "send_embed") as mock_send,
    ):
        ok = maj.notifier_mise_a_jour(
            event_id=event_id, resume="MAJ 4", categorie="cometes",
            nouvel_embed={"title": "V4"},
        )
    assert ok is True          # le PATCH a bien eu lieu
    mock_edit.assert_called_once()
    mock_send.assert_not_called()  # mais pas de 4e annonce


def test_aucun_message_original(fake_db):
    """Event sans message Discord (création silencieuse) → MAJ ignorée."""
    event_id = db.creer_event(categorie="eclipses", titre="Éclipse", source="calcul")
    with patch.object(maj.discord_sender, "edit_embed") as mock_edit:
        ok = maj.notifier_mise_a_jour(
            event_id=event_id, resume="x", categorie="eclipses",
            nouvel_embed={"title": "V"},
        )
    assert ok is False
    mock_edit.assert_not_called()


def test_message_original_pas_une_annonce_maj(fake_db):
    """Le PATCH cible le message principal (detection), jamais une
    annonce 'maj' précédente (sinon on écraserait les annonces)."""
    event_id = _event_avec_message(db, palier="detection")
    db.enregistrer_message_discord(event_id, "maj", "999999", "cometes")

    with patch.object(maj.discord_sender, "edit_embed", return_value=True) as mock_edit:
        maj.notifier_mise_a_jour(
            event_id=event_id, resume="MAJ", categorie="cometes",
            nouvel_embed={"title": "V"},
        )
    assert mock_edit.call_args.args[1] == "111222333"  # le detection


def test_dry_run_rien_envoye(fake_db):
    event_id = _event_avec_message(db)
    with (
        patch.object(maj.discord_sender, "edit_embed") as mock_edit,
        patch.object(maj.discord_sender, "send_embed") as mock_send,
    ):
        ok = maj.notifier_mise_a_jour(
            event_id=event_id, resume="x", categorie="cometes",
            nouvel_embed={"title": "V"}, dry_run=True,
        )
    assert ok is True
    mock_edit.assert_not_called()
    mock_send.assert_not_called()


def test_anciennete_na_pas_d_importance(fake_db):
    """Le message original peut être vieux : posted_messages garde l'ID.
    On simule une date d'envoi de 6 mois."""
    event_id = _event_avec_message(db)
    vieux = (datetime.now(timezone.utc) - timedelta(days=180)).isoformat()
    conn = db.get_connection()
    conn.execute(
        "UPDATE posted_messages SET date_envoi = ? WHERE event_id = ?",
        (vieux, event_id),
    )
    conn.commit()
    conn.close()

    with patch.object(maj.discord_sender, "edit_embed", return_value=True) as mock_edit:
        ok = maj.notifier_mise_a_jour(
            event_id=event_id, resume="MAJ tardive", categorie="cometes",
            nouvel_embed={"title": "V"},
        )
    assert ok is True
    mock_edit.assert_called_once()  # retrouvé instantanément en base


def test_eviction_des_rectifications_garde_les_plus_recentes(
    fake_db, monkeypatch
):
    """La mémoire est bornée : l'éviction ne touche que les plus anciennes.

    Une même correction reste mémorisée par `event_id` ; seule une entrée
    d'un autre événement, plus ancienne que la borne, peut être évincée.
    """
    monkeypatch.setattr(maj, "RECTIFICATIONS_MAX", 2)
    for event_id in (1, 2, 3):
        maj._memoriser_rectification(event_id, f"e{event_id}", f"m{event_id}")
    etat = maj._etat_rectifications()
    assert set(etat) == {"2", "3"}
    # Réécrire un événement déjà présent ne consomme pas de place.
    maj._memoriser_rectification(3, "e3bis", "m3")
    assert set(maj._etat_rectifications()) == {"2", "3"}
    assert maj._etat_rectifications()["3"]["empreinte"] == "e3bis"


def _coro(valeur):
    async def _f(*args, **kwargs):
        return valeur

    return _f


def test_patch_impossible_ancien_webhook_publie_une_rectification_honnete(
    fake_db, monkeypatch
):
    """G02-B3 : ne jamais annoncer un PATCH qui a échoué.

    Après rotation, le message d'origine appartient à l'ancien webhook :
    il reste en ligne mais n'est plus modifiable. L'annonce « le message
    d'origine vient d'être mis à jour » serait fausse ; on publie une
    rectification séparée, qui pointe l'original et dit qu'il est inchangé.
    """
    event_id = _event_avec_message(db)
    detail: dict = {}
    monkeypatch.setattr(
        maj.continuite, "qualifier_echec",
        _coro(maj.continuite.ANCIEN_PROPRIETAIRE),
    )
    monkeypatch.setattr(
        maj, "_lien_du_message",
        lambda webhook, message_id: "https://discord.com/channels/1/2/333",
    )
    monkeypatch.setattr(
        maj.config, "get_webhook",
        lambda categorie: "https://discord.com/api/webhooks/111/aaa",
    )

    with (
        patch.object(maj.discord_sender, "edit_embed", return_value=False),
        patch.object(maj.discord_sender, "send_embed", return_value="R1") as mock_send,
    ):
        ok = maj.notifier_mise_a_jour(
            event_id=event_id, resume="La magnitude a été corrigée.",
            categorie="cometes", objet="C/2026 A1",
            nouvel_embed={"title": "V2"}, details="11,2 → 11,6",
            detail=detail,
        )

    assert ok is True
    assert detail == {
        "edition": False, "rectification": True,
        "etat": maj.continuite.ANCIEN_PROPRIETAIRE,
    }
    mock_send.assert_called_once()
    payload = mock_send.call_args.args[1]
    texte = payload["title"] + " " + payload["description"]
    assert "RECTIFICATION" in payload["title"]
    assert "n'a pas pu être modifiée" in payload["description"]
    champs = " ".join(f["value"] for f in payload.get("fields", []))
    assert "https://discord.com/channels/1/2/333" in champs

    # Deuxième cycle avec la MÊME correction : aucune répétition.
    with (
        patch.object(maj.discord_sender, "edit_embed", return_value=False),
        patch.object(maj.discord_sender, "send_embed", return_value="R2") as mock_encore,
    ):
        encore = maj.notifier_mise_a_jour(
            event_id=event_id, resume="La magnitude a été corrigée.",
            categorie="cometes", objet="C/2026 A1",
            nouvel_embed={"title": "V2"}, details="11,2 → 11,6",
        )
    assert encore is False
    mock_encore.assert_not_called()


def test_patch_impossible_message_absent_n_annonce_rien(fake_db, monkeypatch):
    """Message réellement supprimé : ni annonce, ni rectification."""
    event_id = _event_avec_message(db)
    detail: dict = {}
    monkeypatch.setattr(
        maj.continuite, "qualifier_echec", _coro(maj.continuite.ABSENT),
    )
    monkeypatch.setattr(
        maj.config, "get_webhook",
        lambda categorie: "https://discord.com/api/webhooks/111/aaa",
    )
    with (
        patch.object(maj.discord_sender, "edit_embed", return_value=False),
        patch.object(maj.discord_sender, "send_embed") as mock_send,
    ):
        ok = maj.notifier_mise_a_jour(
            event_id=event_id, resume="x", categorie="cometes",
            nouvel_embed={"title": "V"}, detail=detail,
        )
    assert ok is False
    assert detail["edition"] is False
    assert detail["rectification"] is False
    mock_send.assert_not_called()
