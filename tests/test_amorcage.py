"""Amorçage idempotent de la première saison et du premier événement."""

from datetime import datetime
from zoneinfo import ZoneInfo

from sentinelle.core import amorcage
from sentinelle.core import database as db
from sentinelle.core import evenements
from sentinelle.core import quetes
from sentinelle.core import saisons
from sentinelle.core import saisons_selection
from sentinelle.core.config import config


JOUR = "2026-11-15"


def test_amorcage_cree_une_saison_et_un_evenement_actifs():
    resultat = amorcage.amorcer_cycle_initial(environnement="test", jour=JOUR)

    assert resultat["ok"] is True
    assert resultat["saison_creee"] is True
    assert resultat["evenement_cree"] is True
    assert resultat["evenement_demarre"] is True

    saison = saisons.saison_active("test")
    evenement = evenements.evenement_actif("test")
    assert saison["nom"] == amorcage.NOM_SAISON
    assert saison["date_debut"] == JOUR
    assert saison["date_fin"] == "2026-12-27"
    assert saison["multiplicateur"] == amorcage.MULTIPLICATEUR_SAISON
    assert len(saisons.paliers(saison["id"], "test")) == 3

    assert evenement["nom"] == amorcage.NOM_EVENEMENT
    assert evenement["statut"] == "actif"
    assert evenement["objectif_metric"] == "xp"
    assert evenement["objectif_valeur"] == amorcage.OBJECTIF_EVENEMENT
    assert evenement["date_debut"] == JOUR
    assert evenement["date_fin"] == "2026-11-22"
    assert evenement["recompense_xp"] == amorcage.RECOMPENSE_XP_EVENEMENT
    assert evenement["recompense_eclats"] == amorcage.RECOMPENSE_ECLATS_EVENEMENT

    # Les quêtes ne dépendent pas de l'amorçage : leur rotation reste active.
    etat_quetes = quetes.etat_quetes("membre", environnement="test", jour=JOUR)
    assert len(etat_quetes["quetes"]) == 2
    assert all(element["quete"]["objectif"] > 0 for element in etat_quetes["quetes"])


def test_un_second_demarrage_ne_cree_aucun_doublon():
    premier = amorcage.amorcer_cycle_initial(environnement="test", jour=JOUR)
    second = amorcage.amorcer_cycle_initial(environnement="test", jour=JOUR)

    assert premier["ok"] is True
    assert second["ok"] is True
    assert second["saison_creee"] is False
    assert second["evenement_cree"] is False
    assert second["evenement_demarre"] is False
    assert second["saison"]["id"] == premier["saison"]["id"]
    assert second["evenement"]["id"] == premier["evenement"]["id"]

    conn = db.get_connection()
    try:
        assert conn.execute(
            "SELECT COUNT(*) FROM saisons WHERE environnement = 'test'"
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM evenements WHERE environnement = 'test'"
        ).fetchone()[0] == 1
    finally:
        conn.close()


def test_instance_sans_serveur_public_ne_seed_pas(monkeypatch):
    monkeypatch.setattr(config, "PUBLIC_GUILD_ID", 0)

    resultat = amorcage.amorcer_cycle_initial(environnement="prod", jour=JOUR)

    assert resultat["ignore"] == "aucun serveur public configuré"
    assert saisons.saison_active("prod") is None
    assert evenements.evenement_actif("prod") is None


def test_amorcage_ouvre_la_saison_choisie_plutot_que_la_statique():
    """Au boot après l'échéance, une sélection verrouillée prime.

    La saison statique « Cap sur les confins » ne doit pas remplacer la
    candidate choisie par le staff pendant la fenêtre.
    """
    paris = ZoneInfo("Europe/Paris")
    saisons.creer(
        "Saison précédente",
        "2026-11-15",
        "2026-12-27",
        theme="La saison qui se termine",
        badge_nom="Ancien badge",
        badge_emoji="🌌",
        environnement="test",
    )
    candidates = [
        {
            "nom": nom,
            "theme": theme,
            "badge_nom": badge,
            "badge_emoji": emoji,
            "multiplicateur": multi,
        }
        for nom, theme, badge, emoji, multi in (
            (
                "Les veilleurs",
                "Une saison de veille et de coopération pour toute la station.",
                "Veilleur orbital",
                "🛰️",
                1.0,
            ),
            (
                "Poussière d'étoiles",
                "Traverser un nuage de poussière cosmique en semant des étoiles.",
                "Semeur d'étoiles",
                "✨",
                1.25,
            ),
            (
                "Au-delà de la ceinture",
                "Cap sur la ceinture d'astéroïdes et les confins lointains.",
                "Explorateur des confins",
                "🪐",
                1.5,
            ),
        )
    ]
    saisons_selection.preparer_selection(
        environnement="test",
        maintenant=datetime(2026, 12, 20, 12, tzinfo=paris),
        demander_json=lambda prompt: candidates,
    )
    saisons_selection.choisir(
        "2026-12-28",
        "candidat_2",
        "Ada",
        environnement="test",
        maintenant=datetime(2026, 12, 22, 12, tzinfo=paris),
    )
    saisons_selection.verrouiller_echeances(
        environnement="test",
        maintenant=datetime(2026, 12, 28, 0, tzinfo=paris),
    )

    resultat = amorcage.amorcer_cycle_initial(
        environnement="test", jour="2026-12-28"
    )

    assert resultat["ok"] is True
    assert resultat["saison_creee"] is True
    saison = saisons.saison_active("test")
    assert saison["nom"] == "Poussière d'étoiles"
    assert saison["date_debut"] == "2026-12-28"
    assert saison["date_fin"] == "2027-02-08"
    assert saison["multiplicateur"] == 1.25
    assert saisons.saisons_passees("test")[0]["nom"] == "Saison précédente"