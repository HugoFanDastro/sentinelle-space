"""Lot 3 : saisons, événements, récompenses uniques et mode test.

Les tests utilisent la base jetable de conftest (migrations automatiques).
Ils incarnent les règles coûteuses : multiplicateur de saison, paliers versés
UNE fois, badge de saison, événement mesurable, récompense hors plafond et
rôle temporaire retiré à la clôture.
"""

import asyncio
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

from sentinelle.core import database as db
from sentinelle.core import evenements
from sentinelle.core import niveaux
from sentinelle.core import saisons
from sentinelle.core.config import config


def _aujourdhui() -> str:
    return date.today().isoformat()


def _jours(n: int) -> str:
    return (date.today() + timedelta(days=n)).isoformat()


def _creer_saison(nom="Saison test", multi=1.0, debut=None, fin=None):
    return saisons.creer(
        nom,
        debut or _jours(-5),
        fin or _jours(5),
        theme="Les confins",
        multiplicateur=multi,
        badge_nom="Badge des confins",
        badge_emoji="🌌",
    )


def _creer_evenement(
    nom="Événement test", metric="messages", valeur=2,
    recompense_xp=50, recompense_eclats=10, role_id=None, fil_id=None,
):
    return evenements.creer(
        nom,
        metric,
        valeur,
        _aujourdhui(),
        _jours(5),
        description="Un objectif mesurable",
        recompense_xp=recompense_xp,
        recompense_eclats=recompense_eclats,
        role_id=role_id,
        role_nom="Explorateur temporaire" if role_id else None,
        fil_id=fil_id,
    )


# ── Saisons ────────────────────────────────────────────────────────

def test_une_seule_saison_active_et_creation_suivante_refusee():
    premier = _creer_saison("Saison Alpha")
    assert premier["ok"] is True
    assert saisons.saison_active()["nom"] == "Saison Alpha"
    assert premier["saison"]["badge_id"]

    second = _creer_saison("Saison Bêta")
    assert second["ok"] is False
    assert "active" in second["erreur"].lower()


def test_multiplicateur_saison_applique_aux_gains_mais_pas_aux_recompenses():
    _creer_saison("Saison ×2", multi=2.0)
    etat = niveaux.ajouter_xp("multi", "Ada", 10, source="message")
    assert etat["gagne"] == 20
    assert saisons.xp_saison("multi", saisons.saison_active()) == 20

    # Une récompense de saison ne doit jamais être multipliée par sa propre
    # saison : sinon un palier de 20 XP deviendrait 40 XP au versement.
    recompense = niveaux.ajouter_xp(
        "multi", "Ada", 20, source="saison", appliquer_plafond=False,
        appliquer_multiplicateur=False,
    )
    assert recompense["gagne"] == 20


def test_cloture_verse_les_paliers_une_seule_fois_et_conserve_l_historique():
    saison = _creer_saison("Saison close")["saison"]
    niveaux.ajouter_xp("close", "Ada", 120, source="message")

    premier = saisons.cloturer(saison["id"])
    assert premier["ok"] is True
    assert premier["saison"]["statut"] == "close"
    assert premier["recompenses"] == 1
    assert niveaux.stats_membre("close")["eclats"] == 10
    assert niveaux.stats_membre("close")["xp"] == 140
    assert saisons.saison_active() is None
    assert [s["nom"] for s in saisons.historique()] == ["Saison close"]

    second = saisons.cloturer(saison["id"])
    assert second["ok"] is False
    assert niveaux.stats_membre("close")["eclats"] == 10
    lignes = db.get_connection().execute(
        "SELECT COUNT(*) FROM saison_recompenses WHERE saison_id = ?",
        (saison["id"],),
    ).fetchone()
    assert int(lignes[0]) == 1

    suivante = _creer_saison("Saison suivante")
    assert suivante["ok"] is True
    assert saisons.saison_active()["nom"] == "Saison suivante"


def test_palier_final_donne_un_badge_de_saison_equipe():
    saison = _creer_saison("Saison badge")["saison"]
    niveaux.ajouter_xp(
        "badge", "Ada", 600, source="message", appliquer_plafond=False
    )

    resultat = saisons.cloturer(saison["id"])
    assert resultat["ok"] is True
    assert resultat["badges"] == 1
    stats = niveaux.stats_membre("badge")
    assert stats["badge"] == saison["badge_id"]
    ligne = db.get_connection().execute(
        "SELECT COUNT(*) FROM badges_membres WHERE user_id = 'badge'"
    ).fetchone()
    assert int(ligne[0]) == 1


def test_saison_de_test_isolee_et_effacee_par_reset():
    saison = saisons.creer(
        "Saison test", _jours(-1), _jours(4), environnement="test"
    )["saison"]
    assert saison["environnement"] == "test"
    niveaux.ajouter_xp(
        "test-saison", "Ada", 120, source="test_message", environnement="test"
    )
    resultat = saisons.cloturer(saison["id"], environnement="test")
    assert resultat["ok"] is True
    assert niveaux.stats_membre(
        "test-saison", environnement="test"
    )["eclats"] == 10
    assert niveaux.stats_membre("test-saison")["eclats"] == 0
    assert saisons.saison_active("prod") is None

    niveaux.reinitialiser_environnement_test()
    assert saisons.saison_active("test") is None
    assert db.get_connection().execute(
        "SELECT COUNT(*) FROM saison_recompenses WHERE environnement = 'test'"
    ).fetchone()[0] == 0


# ── Événements ─────────────────────────────────────────────────────

def test_evenement_mesure_les_messages_et_verse_une_seule_fois():
    evenement = _creer_evenement()["evenement"]
    demarrage = evenements.demarrer(evenement["id"])
    assert demarrage["ok"] is True
    assert evenements.evenement_actif()["id"] == evenement["id"]

    niveaux.ajouter_xp("event", "Ada", 2, source="message")
    niveaux.ajouter_xp("event", "Ada", 2, source="message")
    assert evenements.progression("event", evenement) == 2

    premier = evenements.verifier_et_recompenser("event", "Ada")
    assert len(premier) == 1
    assert premier[0]["gagne"] == 50
    assert premier[0]["eclats"] == 10
    assert niveaux.stats_membre("event")["eclats"] == 10

    second = evenements.verifier_et_recompenser("event", "Ada")
    assert second == []
    assert niveaux.stats_membre("event")["eclats"] == 10
    assert db.get_connection().execute(
        "SELECT COUNT(*) FROM evenements_recompenses"
    ).fetchone()[0] == 1

    cloture = evenements.cloturer(evenement["id"])
    assert cloture["ok"] is True
    assert evenements.evenement_actif() is None
    assert evenements.trouver(evenement["id"])["statut"] == "termine"


def test_recompense_evenement_est_hors_plafond_quotidien():
    evenement = _creer_evenement(
        "Événement hors plafond", recompense_xp=50
    )["evenement"]
    evenements.demarrer(evenement["id"])
    # Épuise le plafond avec une source normale.
    niveaux.ajouter_xp("plafond", "Ada", 250, source="message")
    assert niveaux.stats_membre("plafond")["plafond_atteint"] is True
    niveaux.ajouter_xp(
        "plafond", "Ada", 2, source="message", appliquer_plafond=False
    )

    recompenses = evenements.verifier_et_recompenser("plafond", "Ada")
    assert len(recompenses) == 1
    assert recompenses[0]["gagne"] == 50
    assert niveaux.stats_membre("plafond")["xp"] == 252


def test_objectif_fil_utilise_le_fil_id_du_journal():
    evenement = _creer_evenement(
        "Fil de discussion", metric="fil", valeur=1, fil_id="777"
    )["evenement"]
    evenements.demarrer(evenement["id"])
    niveaux.ajouter_xp(
        "fil", "Ada", 2, source="message", fil_id="777"
    )
    niveaux.ajouter_xp("fil", "Ada", 2, source="message", fil_id="888")

    assert evenements.progression("fil", evenement) == 1
    assert len(evenements.verifier_et_recompenser("fil", "Ada")) == 1


def test_role_temporaire_attribue_puis_retire_a_la_cloture():
    role = SimpleNamespace(id=4242, name="Explorateur temporaire")

    class _Membre:
        id = 9
        roles = []
        add_roles = AsyncMock()
        remove_roles = AsyncMock()

    membre = _Membre()
    guilde = SimpleNamespace(
        get_role=lambda identifiant: role if int(identifiant) == 4242 else None,
        get_member=lambda identifiant: membre if int(identifiant) == 9 else None,
    )
    evenement = _creer_evenement(
        "Événement rôle", valeur=1, role_id=4242
    )["evenement"]
    evenements.demarrer(evenement["id"])
    niveaux.ajouter_xp("role-event", "Ada", 2, source="message")

    recompense = evenements.verifier_et_recompenser("role-event", "Ada")[0]
    assert asyncio.run(evenements.attribuer_role(membre, guilde, recompense)) is True
    membre.add_roles.assert_awaited_once()
    # Le vrai membre Discord reçoit le rôle : on le simule avant la clôture.
    membre.roles.append(role)
    assert evenements.cloturer(evenement["id"])["ok"] is True
    assert asyncio.run(evenements.retirer_roles(guilde, evenement["id"])) == 1
    membre.remove_roles.assert_awaited_once()
    assert db.get_connection().execute(
        "SELECT date_retrait IS NOT NULL FROM evenements_roles"
    ).fetchone()[0] == 1


def test_evenement_de_test_isole_de_la_production():
    evenement = evenements.creer(
        "Événement test", "messages", 1, _jours(-1), _jours(3),
        recompense_xp=30, recompense_eclats=5, environnement="test",
    )["evenement"]
    evenements.demarrer(evenement["id"], "test")
    niveaux.ajouter_xp(
        "event-test", "Ada", 2, source="test_message", environnement="test"
    )
    recompenses = evenements.verifier_et_recompenser(
        "event-test", "Ada", environnement="test"
    )
    assert len(recompenses) == 1
    assert niveaux.stats_membre(
        "event-test", environnement="test"
    )["eclats"] == 5
    assert niveaux.stats_membre("event-test")["eclats"] == 0
    assert evenements.evenement_actif("prod") is None

    niveaux.reinitialiser_environnement_test()
    assert evenements.evenement_actif("test") is None
    assert db.get_connection().execute(
        "SELECT COUNT(*) FROM evenements_recompenses WHERE environnement='test'"
    ).fetchone()[0] == 0


def test_cloture_evenement_verse_les_participants_et_ferme_l_evenement():
    evenement = _creer_evenement("Clôture auto", valeur=1)["evenement"]
    evenements.demarrer(evenement["id"])
    niveaux.ajouter_xp("participant", "Ada", 2, source="message")
    resultat = evenements.cloturer(evenement["id"])
    assert resultat["ok"] is True
    assert resultat["recompenses"] == 1
    assert evenements.trouver(evenement["id"])["statut"] == "termine"
    assert evenements.recompense_membre("participant", evenement["id"])["xp"] == 50
