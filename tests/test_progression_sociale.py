"""Lot 2 : daily, quiz, quêtes et boutique.

Les tests vérifient les propriétés qui coûtent cher si elles régressent :
  - une récompense ne peut pas être créditée deux fois ;
  - le mode #tests ne touche jamais la production ;
  - une quête terminée est versée automatiquement et une seule fois ;
  - une réponse de quiz n'est enregistrée qu'une fois.
"""

from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

from sentinelle.core import boutique
from sentinelle.core import commandes as cmd
from sentinelle.core import daily
from sentinelle.core import database as db
from sentinelle.core import niveaux
from sentinelle.core import niveaux_activite
from sentinelle.core import niveaux_public
from sentinelle.core import quetes
from sentinelle.core import quiz
from sentinelle.core import scientific_sources as ss
from sentinelle.core.config import config


@pytest.fixture(autouse=True)
def _throttle_propre():
    cmd.reinitialiser_throttle()
    yield
    cmd.reinitialiser_throttle()


def _interaction(user_id: int = 1, salon_id: int = 0):
    return SimpleNamespace(
        user=SimpleNamespace(
            id=user_id, name="Ada", display_name="Ada", roles=[], bot=False
        ),
        guild=SimpleNamespace(id=999),
        channel_id=salon_id,
        response=SimpleNamespace(send_message=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock()),
    )


def _appeler(callback, interaction, *args):
    import asyncio

    asyncio.run(callback(interaction, *args))


# ── Daily ─────────────────────────────────────────────────────────

def test_daily_premier_gain_et_idempotence():
    premier = daily.reclamer("u1", "Ada", jour="2026-11-10")

    assert premier["deja"] is False
    assert premier["serie"] == 1
    assert premier["xp_gagne"] == 10
    assert premier["eclats"] == 5
    assert niveaux.stats_membre("u1")["xp"] == 10
    assert niveaux.stats_membre("u1")["eclats"] == 5

    second = daily.reclamer("u1", "Ada", jour="2026-11-10")
    assert second["deja"] is True
    assert second["xp_gagne"] == 0
    assert niveaux.stats_membre("u1")["xp"] == 10


def test_daily_serie_progresse_et_reset_apres_un_jour_manque():
    daily.reclamer("u2", "Ada", jour="2026-11-10")
    suivant = daily.reclamer("u2", "Ada", jour="2026-11-11")
    assert suivant["serie"] == 2
    assert suivant["xp_gagne"] == 12

    # Un jour manqué casse la série, mais ne retire jamais l'XP acquis.
    apres_trou = daily.reclamer("u2", "Ada", jour="2026-11-13")
    assert apres_trou["serie"] == 1
    assert apres_trou["xp_gagne"] == 10
    assert niveaux.stats_membre("u2")["xp"] == 32


def test_daily_plafond_reduit_l_xp_mais_garde_les_eclats_et_la_serie():
    # 150 XP comptent plein, puis 50 % : deux appels atteignent le plafond 200.
    niveaux.ajouter_xp("cap", "Cap", 150, source="message")
    niveaux.ajouter_xp("cap", "Cap", 100, source="message")
    resultat = daily.reclamer("cap", "Cap", jour="2026-11-10")

    assert resultat["deja"] is False
    assert resultat["xp_gagne"] == 0
    assert resultat["eclats"] == 5
    assert resultat["plafonne"] is True
    assert niveaux.stats_membre("cap")["eclats"] == 5
    assert niveaux.stats_membre("cap")["serie"] == 1


def test_daily_test_ne_touche_pas_la_production():
    daily.reclamer("u3", "Ada", environnement="test", jour="2026-11-10")

    assert niveaux.stats_membre("u3", environnement="test")["xp"] == 10
    assert niveaux.stats_membre("u3")["xp"] == 0
    assert niveaux.stats_membre("u3", environnement="test")["serie"] == 1
    assert niveaux.stats_membre("u3")["serie"] == 0


# ── Quiz ──────────────────────────────────────────────────────────

def test_quiz_trois_questions_deterministes_et_melangees():
    premier = quiz.questions_du_jour("2026-11-15")
    second = quiz.questions_du_jour("2026-11-15")

    assert len(premier) == 3
    assert [q["id"] for q in premier] == [q["id"] for q in second]
    assert len({q["id"] for q in premier}) == 3
    assert all(0 <= q["bonne"] < 4 for q in premier)
    assert all(q["choix"][q["bonne"]] in q["choix"] for q in premier)
    # Le mélange déterministe évite que la bonne réponse soit toujours A.
    assert len({q["bonne"] for q in premier}) >= 2


def test_quiz_mauvaise_reponse_sans_penalite_et_sans_double():
    question = quiz.questions_du_jour("2026-11-15")[0]
    mauvaise = (question["bonne"] + 1) % 4

    resultat = quiz.repondre(
        "q1", "Ada", question["id"], mauvaise, jour="2026-11-15"
    )
    assert resultat["ok"] is True
    assert resultat["correct"] is False
    assert resultat["xp_gagne"] == 0
    assert niveaux.stats_membre("q1")["xp"] == 0

    rejoue = quiz.repondre(
        "q1", "Ada", question["id"], mauvaise, jour="2026-11-15"
    )
    assert rejoue["deja"] is True
    assert rejoue["xp_gagne"] == 0
    assert quiz.etat_quiz("q1", jour="2026-11-15")["score"] == 0


def test_quiz_bonne_reponse_credite_5_xp_et_sans_faute_bonus():
    questions = quiz.questions_du_jour("2026-11-15")
    for question in questions:
        resultat = quiz.repondre(
            "q2", "Ada", question["id"], question["bonne"], jour="2026-11-15"
        )
        assert resultat["ok"] is True
        assert resultat["correct"] is True
        assert resultat["xp_gagne"] == 5

    etat = quiz.etat_quiz("q2", jour="2026-11-15")
    assert etat["score"] == 3
    assert etat["restant"] == 0
    assert niveaux.stats_membre("q2")["xp"] == 20  # 15 + 5 sans-faute


def test_quiz_expose_l_etat_xp_pour_l_annonce_du_palier():
    """Le retour du quiz doit porter le dernier état XP (retour 15/11).

    Sans ce champ, le bouton ne peut pas savoir qu'un niveau vient d'être
    franchi : Hugo a atteint le niveau 2 via le quiz, puis son rôle a été
    attribué par `/niveau` sans aucune mention dans #niveaux.
    """
    question = quiz.questions_du_jour("2026-11-15")[0]

    resultat = quiz.repondre(
        "q4", "Ada", question["id"], question["bonne"], jour="2026-11-15"
    )

    assert resultat["etat_xp"] is not None
    assert resultat["etat_xp"]["niveau"] == 1
    assert resultat["etat_xp"]["niveau_avant"] == 1


def test_quiz_annonce_le_passage_de_niveau(monkeypatch):
    """Une bonne réponse qui franchit un palier doit appeler l'annonce."""
    annonces = []
    monkeypatch.setattr(
        niveaux_activite,
        "_annoncer_palier",
        AsyncMock(side_effect=lambda membre, guilde, etat: annonces.append(etat)),
    )
    monkeypatch.setattr(
        quiz,
        "repondre",
        lambda *args, **kwargs: {
            "ok": True,
            "deja": False,
            "correct": True,
            "choix": 0,
            "bonne_reponse": 0,
            "explication": "Mercure orbite près du Soleil.",
            "xp_gagne": 5,
            "bonus": 0,
            "etat_xp": {
                "niveau": 2,
                "niveau_avant": 1,
                "titre": "Phobos",
            },
            "etat": {"score": 1, "total": 3},
        },
    )
    monkeypatch.setattr(quiz.quetes, "verifier_et_recompenser", lambda *a, **k: [])
    monkeypatch.setattr(
        quiz.evenements, "verifier_et_recompenser", lambda *a, **k: []
    )
    interaction = _interaction(user_id=13)
    interaction.response.is_done = lambda: False

    _appeler(quiz.BoutonQuiz(1, 0).callback, interaction)

    assert annonces == [
        {"niveau": 2, "niveau_avant": 1, "titre": "Phobos"}
    ]


def test_quiz_annonce_meme_si_interaction_deja_acquittee(monkeypatch):
    """Le garde-fou d'ACK ne doit jamais faire taire l'annonce de palier."""
    annonces = []
    monkeypatch.setattr(
        niveaux_activite,
        "_annoncer_palier",
        AsyncMock(side_effect=lambda membre, guilde, etat: annonces.append(etat)),
    )
    monkeypatch.setattr(
        quiz,
        "repondre",
        lambda *args, **kwargs: {
            "ok": True,
            "deja": False,
            "correct": True,
            "choix": 0,
            "bonne_reponse": 0,
            "explication": "Mercure orbite près du Soleil.",
            "xp_gagne": 5,
            "bonus": 0,
            "etat_xp": {
                "niveau": 2,
                "niveau_avant": 1,
                "titre": "Phobos",
            },
            "etat": {"score": 1, "total": 3},
        },
    )
    monkeypatch.setattr(quiz.quetes, "verifier_et_recompenser", lambda *a, **k: [])
    monkeypatch.setattr(
        quiz.evenements, "verifier_et_recompenser", lambda *a, **k: []
    )
    interaction = _interaction(user_id=14)
    interaction.response.is_done = lambda: True

    _appeler(quiz.BoutonQuiz(1, 0).callback, interaction)

    assert annonces == [
        {"niveau": 2, "niveau_avant": 1, "titre": "Phobos"}
    ]
    interaction.response.send_message.assert_not_awaited()


def test_quiz_annonce_quete_apres_la_reponse_ephemere(monkeypatch):
    """Le quiz répond d'abord ; l'annonce de quête part hors boucle."""
    ordre = []
    recompense = {
        "portee": "hebdo",
        "quete": {"titre": "Cap vers l'orbite"},
        "gagne": 20,
        "eclats": 10,
    }
    monkeypatch.setattr(
        quiz.quetes, "verifier_et_recompenser", lambda *a, **k: [recompense]
    )
    monkeypatch.setattr(
        quiz.evenements, "verifier_et_recompenser", lambda *a, **k: []
    )
    monkeypatch.setattr(
        quiz.niveaux_activite, "_annoncer_palier", AsyncMock()
    )
    monkeypatch.setattr(
        niveaux_public,
        "annoncer_quete",
        lambda *args, **kwargs: ordre.append("annonce") or True,
    )
    monkeypatch.setattr(
        quiz,
        "repondre",
        lambda *args, **kwargs: {
            "ok": True,
            "deja": False,
            "correct": True,
            "choix": 0,
            "bonne_reponse": 0,
            "explication": "Mercure orbite près du Soleil.",
            "xp_gagne": 5,
            "bonus": 0,
            "etat_xp": None,
            "etat": {"score": 1, "total": 3},
        },
    )
    interaction = _interaction(user_id=15)
    interaction.response.is_done = lambda: False

    async def repondre(*args, **kwargs):
        ordre.append("reponse")

    interaction.response.send_message = AsyncMock(side_effect=repondre)

    _appeler(quiz.BoutonQuiz(1, 0).callback, interaction)

    assert ordre == ["reponse", "annonce"]


def test_quiz_desactive_le_dispatch_automatique_de_discordpy():
    """Un seul callback : le ViewStore ne doit pas enregistrer ces boutons."""
    assert quiz.BoutonQuiz(1, 0).is_dispatchable() is False


def test_tous_les_boutons_persistants_sont_en_routage_direct():
    """Tickets, rôles, boutique, saisons et événements : un seul routage.

    Le 40060 « interaction already acknowledged » vient d'un callback
    exécuté deux fois (ViewStore automatique + on_interaction). Tous les
    boutons exposés par `vues_persistantes()` doivent donc refuser le
    dispatch automatique, sans exception.
    """
    boutons = [
        item
        for vue in cmd.vues_persistantes()
        for item in vue.walk_children()
        if isinstance(item, discord.ui.Button)
    ]
    assert boutons
    assert all(not bouton.is_dispatchable() for bouton in boutons)


def test_routeur_quiz_traite_une_interaction_deja_acquittee():
    """Le routeur direct ne saute pas un quiz déjà acquitté."""
    import asyncio

    appels = []

    async def callback(interaction):
        appels.append(interaction)

    interaction = SimpleNamespace(
        type=3,
        data={"custom_id": "quiz:1:0"},
        response=SimpleNamespace(is_done=lambda: True),
    )
    routed = asyncio.run(
        cmd.router_composant(
            interaction, {(2, "quiz:1:0"): SimpleNamespace(callback=callback)}
        )
    )

    assert routed is True
    assert appels == [interaction]


def test_quiz_test_isole_et_reset_efface_les_reponses():
    question = quiz.questions_du_jour("2026-11-15")[0]
    quiz.repondre(
        "q3", "Ada", question["id"], question["bonne"],
        environnement="test", jour="2026-11-15",
    )
    assert niveaux.stats_membre("q3", environnement="test")["xp"] == 5
    assert niveaux.stats_membre("q3")["xp"] == 0

    niveaux.reinitialiser_environnement_test()
    assert quiz.etat_quiz("q3", environnement="test", jour="2026-11-15")["score"] == 0


def test_quiz_affichage_reste_en_lecture_seule():
    """`/quiz` ne doit pas écrire : la session naît à la première réponse."""
    quiz.etat_quiz("lecture", jour="2026-11-15")
    conn = db.get_connection()
    try:
        sessions = conn.execute(
            "SELECT COUNT(*) FROM quiz_sessions WHERE user_id = 'lecture'"
        ).fetchone()[0]
        etats = conn.execute(
            "SELECT COUNT(*) FROM quiz_etats WHERE user_id = 'lecture'"
        ).fetchone()[0]
    finally:
        conn.close()
    assert sessions == 0
    assert etats == 0


def test_quiz_session_stable_apres_une_reponse():
    """Répondre à Q1 ne doit pas changer Q2/Q3 dans la même session."""
    questions = quiz.questions_du_jour("2026-11-15", "session")
    quiz.repondre(
        "session", "Ada", questions[0]["id"], questions[0]["bonne"],
        jour="2026-11-15",
    )
    apres = quiz.questions_du_jour("2026-11-15", "session")
    assert [q["id"] for q in apres] == [q["id"] for q in questions]
    assert [q["choix"] for q in apres] == [q["choix"] for q in questions]


def test_quiz_question_reussie_ne_revient_plus():
    question = quiz.questions_du_jour("2026-11-15")[0]
    quiz.repondre(
        "memoire", "Ada", question["id"], question["bonne"],
        jour="2026-11-15",
    )
    suivantes = quiz.questions_du_jour("2026-11-16", "memoire")
    assert question["id"] not in {q["id"] for q in suivantes}


def test_quiz_question_ratee_revient_apres_trois_jours():
    question = quiz.questions_du_jour("2026-11-15")[0]
    quiz.repondre(
        "revision", "Ada", question["id"],
        (question["bonne"] + 1) % 4, jour="2026-11-15",
    )
    assert question["id"] not in {
        q["id"] for q in quiz.questions_du_jour("2026-11-16", "revision")
    }
    assert question["id"] not in {
        q["id"] for q in quiz.questions_du_jour("2026-11-17", "revision")
    }
    assert question["id"] in {
        q["id"] for q in quiz.questions_du_jour("2026-11-18", "revision")
    }


def test_quiz_valide_une_question_generee():
    source = ss.SOURCES["nasa_parker"]
    assert quiz.valider_question_generee(
        {
            "fait_id": "parker_record_2024",
            "source_id": "nasa_parker",
            "indice_source": "Parker Solar Probe",
            "question": "Quelle sonde a atteint environ 692 000 km/h près du Soleil ?",
            "choix": ["Parker Solar Probe", "Voyager 1", "Cassini", "Juno"],
            "bonne": 0,
            "explication": "Parker Solar Probe a atteint ce record en décembre 2024.",
        },
        set(),
        source=source,
        difficulte="intermediaire",
    )
    assert not quiz.valider_question_generee(
        {
            "fait_id": "parker_record_2024",
            "source_id": "nasa_parker",
            "indice_source": "Parker Solar Probe",
            "question": "Question incomplète",
            "choix": ["A", "A", "B", "C"],
            "bonne": 0,
            "explication": "Trop courte",
        },
        set(),
        source=source,
        difficulte="intermediaire",
    )
    assert not quiz.valider_question_generee(
        {
            "fait_id": "parker_record_2024",
            "source_id": "nasa_parker",
            "indice_source": "Parker Solar Probe",
            "question": "Quelle sonde a atteint environ 692 000 km/h près du Soleil ?",
            "choix": ["Parker Solar Probe", "Voyager 1", "Cassini", "Juno"],
            "bonne": 0,
            "explication": "Parker Solar Probe a atteint ce record en décembre 2024.",
        },
        set(),
    )  # sans source : refus


def test_quiz_reapprovisionnement_stocke_la_banque_ia(monkeypatch):
    """Le job IA stocke les questions validées, sans appel réseau en test."""
    monkeypatch.setattr(
        quiz,
        "generer_lot_gemini",
        lambda nb=quiz.LOT_REAPPRO: [{
            "id": "ia_test",
            "question": "Quelle sonde a atteint environ 692 000 km/h près du Soleil ?",
            "choix": ("Parker Solar Probe", "Voyager 1", "Cassini", "Juno"),
            "bonne": 0,
            "explication": "Parker Solar Probe a atteint ce record en décembre 2024.",
            "fait_id": "parker_record_2024",
            "difficulte": "intermediaire",
            "source": ss.SOURCES["nasa_parker"],
        }],
    )
    nouvelles = quiz.reapprovisionner_si_besoin()
    assert [q["id"] for q in nouvelles] == ["ia_test"]
    assert "ia_test" in {q["id"] for q in quiz.questions_toutes()}


# ── Quêtes ────────────────────────────────────────────────────────

def _semaine_du_2_novembre() -> str:
    return niveaux.semaine_iso(datetime(2026, 11, 2, 12, 0))


def test_quetes_actives_et_progression_hebdomadaire():
    # Semaine 45 : la quête hebdo active est « 120 XP ».
    semaine = _semaine_du_2_novembre()
    niveaux.ajouter_xp(
        "quete1", "Ada", 120, source="message", semaine=semaine
    )
    etat = quetes.etat_quetes("quete1", jour="2026-11-02")

    hebdo = next(q for q in etat["quetes"] if q["portee"] == "hebdo")
    assert hebdo["quete"]["id"] == "hebdo_xp_120"
    assert hebdo["progression"] == 120
    assert hebdo["complete"] is True
    assert hebdo["recompensee"] is False


def test_quete_terminee_est_versee_une_seule_fois_et_hors_plafond():
    semaine = _semaine_du_2_novembre()
    niveaux.ajouter_xp("quete2", "Ada", 120, source="message", semaine=semaine)

    premier = quetes.verifier_et_recompenser("quete2", "Ada", jour="2026-11-02")
    assert len(premier) == 1
    assert premier[0]["quete"]["id"] == "hebdo_xp_120"
    assert premier[0]["gagne"] == 20
    assert premier[0]["eclats"] == 10
    assert niveaux.stats_membre("quete2")["eclats"] == 10

    second = quetes.verifier_et_recompenser("quete2", "Ada", jour="2026-11-02")
    assert second == []
    assert niveaux.stats_membre("quete2")["eclats"] == 10
    assert quetes.etat_quetes("quete2", jour="2026-11-02")["quetes"][0]["recompensee"] is True

    ligne = db.get_connection().execute(
        "SELECT soumis_plafond FROM xp_journal WHERE reference LIKE 'quete:%'"
    ).fetchone()
    assert ligne is not None
    assert int(ligne[0]) == 0


def test_quetes_verifier_ne_poste_pas_l_annonce_publique(monkeypatch):
    """Le versement reste pur : l'ACK de la commande ne doit pas l'attendre."""
    annonces = []
    monkeypatch.setattr(
        niveaux_public,
        "annoncer_quete",
        lambda *args, **kwargs: annonces.append((args, kwargs)) or True,
    )
    semaine = _semaine_du_2_novembre()
    niveaux.ajouter_xp("quete-publique", "Ada", 120, source="message", semaine=semaine)

    premier = quetes.verifier_et_recompenser(
        "quete-publique", "Ada", jour="2026-11-02"
    )
    second = quetes.verifier_et_recompenser(
        "quete-publique", "Ada", jour="2026-11-02"
    )

    assert len(premier) == 1
    assert second == []
    assert annonces == []


def test_commande_quetes_annonce_apres_la_reponse_ephemere(monkeypatch):
    """L'ACK part avant le webhook : une quête ne bloque pas /quetes."""
    ordre = []
    recompense = {
        "portee": "hebdo",
        "quete": {
            "id": "hebdo_xp_120",
            "titre": "Cap vers l'orbite",
            "xp": 20,
            "eclats": 10,
        },
        "periode": "2026-W45",
        "gagne": 20,
        "eclats": 10,
        "etat": {},
    }
    etat = {
        "jour": "2026-11-02",
        "semaine": "2026-W45",
        "mois": "2026-11",
        "quetes": [],
    }
    monkeypatch.setattr(cmd, "_environnement_interaction", lambda interaction: "prod")
    monkeypatch.setattr(
        cmd.quetes, "verifier_et_recompenser", lambda *a, **k: [recompense]
    )
    monkeypatch.setattr(cmd.quetes, "etat_quetes", lambda *a, **k: etat)
    monkeypatch.setattr(cmd, "_verifier_evenement_membre", AsyncMock(return_value=[]))
    monkeypatch.setattr(cmd, "_attribuer_role_niveau", AsyncMock())
    monkeypatch.setattr(
        niveaux_public,
        "annoncer_quete",
        lambda *args, **kwargs: ordre.append("annonce") or True,
    )
    interaction = _interaction(user_id=21)

    async def repondre(*args, **kwargs):
        ordre.append("reponse")

    interaction.response.send_message = AsyncMock(side_effect=repondre)

    _appeler(cmd.cmd_quetes, interaction)

    assert ordre == ["reponse", "annonce"]


def test_commande_daily_annonce_apres_la_reponse_ephemere(monkeypatch):
    """Le daily ACK d'abord, puis le webhook part dans un thread."""
    ordre = []
    recompense = {
        "portee": "hebdo",
        "quete": {"titre": "Cap vers l'orbite"},
        "gagne": 20,
        "eclats": 10,
        "etat": {},
    }
    monkeypatch.setattr(cmd, "_environnement_interaction", lambda interaction: "prod")
    monkeypatch.setattr(
        cmd.daily,
        "reclamer",
        lambda *a, **k: {
            "deja": False,
            "serie": 1,
            "xp_gagne": 10,
            "eclats": 5,
            "prochain_xp": 12,
            "plafonne": False,
        },
    )
    monkeypatch.setattr(
        cmd.quetes, "verifier_et_recompenser", lambda *a, **k: [recompense]
    )
    monkeypatch.setattr(cmd, "_verifier_evenement_membre", AsyncMock(return_value=[]))
    monkeypatch.setattr(cmd, "_attribuer_role_niveau", AsyncMock())
    monkeypatch.setattr(
        niveaux_public,
        "annoncer_quete",
        lambda *args, **kwargs: ordre.append("annonce") or True,
    )
    interaction = _interaction(user_id=22)

    async def repondre(*args, **kwargs):
        ordre.append("reponse")

    interaction.response.send_message = AsyncMock(side_effect=repondre)

    _appeler(cmd.cmd_daily, interaction)

    assert ordre == ["reponse", "annonce"]


def test_quetes_test_ne_touche_pas_la_production(monkeypatch):
    annonces = []
    monkeypatch.setattr(
        niveaux_public,
        "annoncer_quete",
        lambda *args: annonces.append(args) or True,
    )
    semaine = _semaine_du_2_novembre()
    niveaux.ajouter_xp(
        "quete3", "Ada", 120, source="test_message",
        semaine=semaine, environnement="test",
    )
    recompenses = quetes.verifier_et_recompenser(
        "quete3", "Ada", environnement="test", jour="2026-11-02"
    )

    assert len(recompenses) == 1
    assert annonces == []
    assert niveaux.stats_membre("quete3", environnement="test")["eclats"] == 10
    assert niveaux.stats_membre("quete3")["eclats"] == 0

    niveaux.reinitialiser_environnement_test()
    assert quetes.etat_quetes(
        "quete3", environnement="test", jour="2026-11-02"
    )["quetes"][0]["recompensee"] is False


# ── Boutique ──────────────────────────────────────────────────────

def test_boutique_achat_debite_et_equipe():
    niveaux.ajouter_xp("shop1", "Ada", 0, eclats=100, source="test_gain")
    resultat = boutique.acheter("shop1", "badge_lune")

    assert resultat["ok"] is True
    assert resultat["prix"] == 40
    assert resultat["reste"] == 60
    assert niveaux.stats_membre("shop1")["eclats"] == 60
    assert niveaux.stats_membre("shop1")["badge"] == "badge_lune"


def test_boutique_meme_article_mois_est_gratuit_et_reequipe():
    niveaux.ajouter_xp("shop2", "Ada", 0, eclats=100, source="test_gain")
    boutique.acheter("shop2", "badge_lune")
    resultat = boutique.acheter("shop2", "badge_lune")

    assert resultat["ok"] is True
    assert resultat["deja"] is True
    assert resultat["prix"] == 0
    assert niveaux.stats_membre("shop2")["eclats"] == 60
    assert niveaux.stats_membre("shop2")["badge"] == "badge_lune"


def test_boutique_solde_insuffisant_ne_debite_pas():
    niveaux.ajouter_xp("shop3", "Ada", 0, eclats=10, source="test_gain")
    resultat = boutique.acheter("shop3", "badge_phare")

    assert resultat["ok"] is False
    assert resultat["manque"] == 140
    assert niveaux.stats_membre("shop3")["eclats"] == 10
    assert niveaux.stats_membre("shop3")["badge"] is None


def test_boutique_test_isole_et_reset_efface_achat_et_badge():
    niveaux.ajouter_xp(
        "shop4", "Ada", 0, eclats=100, source="test_gain",
        environnement="test",
    )
    boutique.acheter("shop4", "badge_lune", environnement="test")
    assert niveaux.stats_membre("shop4", environnement="test")["badge"] == "badge_lune"
    assert niveaux.stats_membre("shop4")["badge"] is None

    niveaux.reinitialiser_environnement_test()
    assert niveaux.stats_membre("shop4", environnement="test")["eclats"] == 0
    assert niveaux.stats_membre("shop4", environnement="test")["badge"] is None


# ── Commandes ─────────────────────────────────────────────────────

def test_daily_annonce_le_palier_franchi(monkeypatch):
    """Retour 22/11/2026 : 594 → 620 XP via le daily (niveau 4) restait muet.

    Le `/daily` créditait l'XP et tentait le rôle, mais n'appelait jamais
    `annoncer_niveau` : aucune félicitation dans #niveaux, contrairement
    aux messages, réactions et au quiz.
    """
    # 594 XP acquis les jours précédents : on écrit le capital directement,
    # sinon le plafond quotidien du jour ramènerait le gain de test à 175.
    niveaux.ajouter_xp(33, "Ada", 0, source="message")
    conn = db.get_connection()
    conn.execute("UPDATE membres_niveaux SET xp = 594 WHERE user_id = '33'")
    conn.commit()
    conn.close()
    annonces = []
    monkeypatch.setattr(
        niveaux_public,
        "annoncer_niveau_statut",
        lambda *args, **kwargs: annonces.append((args, kwargs))
        or (niveaux_public.ENVOI_ENVOYEE, "m1"),
    )
    monkeypatch.setattr(
        niveaux_activite.roles_publics,
        "attribuer_role_niveau",
        AsyncMock(return_value=("🌙 LUNES", True)),
    )
    interaction = _interaction(user_id=33)
    # Cas réel : le rôle de la catégorie Lunes est déjà porté au niveau 3.
    interaction.user.roles = [SimpleNamespace(name="🌙 LUNES")]

    _appeler(cmd.cmd_daily, interaction)

    assert annonces == [
        ((33, "Ada", 4, "Titan"),
         {"role": "🌙 LUNES", "role_change": False})
    ]


def test_commande_daily_affiche_le_gain_et_ne_double_pas():
    interaction = _interaction(user_id=10)

    _appeler(cmd.cmd_daily, interaction)
    premier = interaction.response.send_message.await_args
    assert "Daily réclamé" in premier.kwargs["embed"].title
    assert "10 XP" in premier.kwargs["embed"].description

    cmd.reinitialiser_throttle()
    _appeler(cmd.cmd_daily, interaction)
    second = interaction.response.send_message.await_args
    assert "déjà réclamé" in second.kwargs["embed"].title.lower()
    assert niveaux.stats_membre(10)["xp"] == 10


def test_commande_quiz_affiche_les_trois_questions_et_une_vue():
    interaction = _interaction(user_id=11, salon_id=0)

    _appeler(cmd.cmd_quiz, interaction)
    kwargs = interaction.response.send_message.await_args.kwargs
    embed = kwargs["embed"]
    assert len(embed.fields) == 3
    assert kwargs["view"] is not None
    assert kwargs["ephemeral"] is True


def test_commande_boutique_affiche_le_solde_et_les_articles():
    niveaux.ajouter_xp(12, "Ada", 0, eclats=100, source="test_gain")
    interaction = _interaction(user_id=12)

    _appeler(cmd.cmd_boutique, interaction)
    embed = interaction.response.send_message.await_args.kwargs["embed"]
    assert "100 ✨" in embed.description
    assert "Badge Lune" in embed.description
    assert "Badge Phare" in embed.description
