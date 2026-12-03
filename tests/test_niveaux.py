"""Tests des niveaux communautaires par activité (14/11/2026).

La BDD jetable de `conftest.py` est utilisée : aucun accès à la vraie base,
aucun appel Discord, aucun réseau.
"""

from datetime import datetime
from pathlib import Path

from sentinelle.core import database as db
from sentinelle.core import niveaux
from sentinelle.core import roles_publics as rp


def test_courbe_des_niveaux_et_titres():
    assert niveaux.xp_pour_niveau(1) == 0
    assert niveaux.xp_pour_niveau(2) == 100
    assert niveaux.xp_pour_niveau(3) == 300
    assert niveaux.niveau_pour_xp(0) == 1
    assert niveaux.niveau_pour_xp(99) == 1
    assert niveaux.niveau_pour_xp(100) == 2
    assert niveaux.niveau_pour_xp(299) == 2
    assert niveaux.niveau_pour_xp(300) == 3
    assert niveaux.titre_pour_niveau(1) == "Lune"
    assert niveaux.titre_pour_niveau(5) == "Tchouri"
    assert niveaux.titre_pour_niveau(20) == "SGR 1806-20"
    assert niveaux.titre_pour_niveau(30) == "Univers observable"


def test_grades_objets_suivent_l_echelle_du_plus_petit_au_plus_grand():
    """Les 30 grades sont des objets particuliers, dans l'ordre céleste."""
    titres = [titre for _, titre, _ in niveaux.TITRES_NIVEAUX]
    assert titres == [
        "Lune", "Phobos", "Europe", "Titan",
        "Tchouri", "Halley", "Encke", "Hale-Bopp",
        "Mars", "Terre", "Saturne", "Jupiter",
        "Soleil", "Sirius", "Arcturus", "Bételgeuse",
        "Sirius B", "RX J1856", "Pulsar du Crabe", "SGR 1806-20",
        "Cygnus X-1", "Sagittarius A*", "TON 618",
        "Voie lactée", "Andromède", "IC 1101",
        "Amas de la Vierge", "Laniakea", "Grand Mur d'Hercule",
        "Univers observable",
    ]
    assert titres.index("Lune") < titres.index("Terre")
    assert titres.index("Terre") < titres.index("Soleil")
    assert titres.index("Soleil") < titres.index("Cygnus X-1")
    assert titres.index("Cygnus X-1") < titres.index("Voie lactée")
    assert titres.index("Voie lactée") < titres.index("Amas de la Vierge")
    assert titres.index("Amas de la Vierge") < titres.index("Univers observable")


def test_les_huit_roles_sont_les_categories_des_grades():
    """Un rôle = une catégorie générique ; un grade = un objet particulier."""
    assert niveaux.CATEGORIES_NIVEAUX == (
        "Lunes", "Comètes", "Planètes", "Étoiles",
        "Objets compacts", "Trous noirs", "Galaxies", "Structures cosmiques",
    )
    assert len(niveaux.CATEGORIES_NIVEAUX) == 8
    assert niveaux.SEUILS_ROLES == (1, 5, 9, 13, 17, 21, 24, 27)
    for niveau, _, categorie in niveaux.TITRES_NIVEAUX:
        assert niveaux.categorie_pour_niveau(niveau) == categorie
    assert niveaux.categorie_pour_niveau(2) == "Lunes"
    assert niveaux.categorie_pour_niveau(12) == "Planètes"
    assert niveaux.categorie_pour_niveau(30) == "Structures cosmiques"


def test_tableau_documente_les_30_grades_et_les_8_roles():
    """Le tableau public reste aligné sur la source de vérité du code."""
    texte = (Path(__file__).resolve().parents[1] / "TABLEAU_NIVEAUX.md").read_text(
        encoding="utf-8"
    )
    for niveau, titre, categorie in niveaux.TITRES_NIVEAUX:
        assert f"| **{niveau}**" in texte
        assert f"| {titre} |" in texte
        assert categorie.upper() in texte
    for role in rp.ROLES_NIVEAUX.values():
        assert role in texte


def test_progression_et_barre():
    infos = niveaux.progression(150)
    assert infos["niveau"] == 2
    assert infos["xp_dans_niveau"] == 50
    assert infos["xp_requis"] == 200
    assert infos["pourcentage"] == 25
    assert niveaux.barre_progression(25) == "███░░░░░░░"


def test_semaine_iso_en_heure_de_paris():
    moment = datetime(2026, 11, 14, 12, 0, tzinfo=niveaux.TZ_PARIS)
    assert niveaux.semaine_iso(moment) == "2026-W46"
    assert niveaux.semaine_precedente(moment) == "2026-W45"


def test_libelles_de_periode_sont_lisibles():
    assert niveaux.libelle_semaine("2026-W46") == "Semaine 1"
    assert niveaux.libelle_semaine("2026-S47") == "Semaine 2"
    assert niveaux.libelle_mois("2026-11") == "Novembre 2026"
    assert niveaux.libelle_semaine("inconnu") == "inconnu"


def test_semaine_serveur_ne_se_remet_pas_a_zero_au_nouvel_an():
    """Le compteur traverse 2026-W53 puis 2027-W01 sans revenir à 1."""
    assert niveaux.numero_semaine_serveur("2026-W52") == 7
    assert niveaux.numero_semaine_serveur("2026-W53") == 8
    assert niveaux.numero_semaine_serveur("2027-W01") == 9
    assert niveaux.libelle_semaine("2027-W01") == "Semaine 9"


def test_ajouter_xp_cumule_et_suit_la_semaine(monkeypatch):
    # `stats_membre` lit la semaine courante : la figer évite un échec au
    # passage de semaine ISO pendant que le test écrit dans 2026-W46.
    monkeypatch.setattr(niveaux, "semaine_iso", lambda: "2026-W46")
    premier = niveaux.ajouter_xp("u1", "Ada", 60, semaine="2026-W46")
    assert premier["xp"] == 60
    assert premier["niveau"] == 1
    assert premier["gagne"] == 60
    assert premier["xp_semaine"] == 60

    second = niveaux.ajouter_xp("u1", "Ada", 40, semaine="2026-W46")
    assert second["xp"] == 100
    assert second["niveau"] == 2
    assert second["niveau_avant"] == 1
    assert second["xp_semaine"] == 100
    assert second["titre"] == "Phobos"
    assert second["categorie"] == "Lunes"

    stats = niveaux.stats_membre("u1")
    assert stats["xp"] == 100
    assert stats["xp_semaine"] == 100


def test_les_semaines_ne_se_melangent_pas():
    niveaux.ajouter_xp("a", "Ada", 20, semaine="2026-W45")
    niveaux.ajouter_xp("a", "Ada", 30, semaine="2026-W46")
    niveaux.ajouter_xp("b", "Bob", 10, semaine="2026-W46")

    top = niveaux.classement_hebdo(5, "2026-W46")

    assert [m["user_id"] for m in top] == ["a", "b"]
    assert [m["xp_gagne"] for m in top] == [30, 10]
    assert top[0]["rang"] == 1


def test_classement_general_trie_par_xp():
    niveaux.ajouter_xp("a", "Ada", 20)
    niveaux.ajouter_xp("b", "Bob", 50)
    niveaux.ajouter_xp("b", "Bob", 10)

    top = niveaux.classement(10)

    assert [m["user_id"] for m in top] == ["b", "a"]
    assert top[0]["rang"] == 1
    assert top[1]["rang"] == 2


def test_membre_inconnu_est_niveau_1_sans_ecriture():
    etat = niveaux.stats_membre("inconnu", "Inconnu")

    assert etat["niveau"] == 1
    assert etat["xp"] == 0
    assert etat["rang"] is None
    conn = db.get_connection()
    try:
        ligne = conn.execute(
            "SELECT COUNT(*) FROM membres_niveaux WHERE user_id = 'inconnu'"
        ).fetchone()
    finally:
        conn.close()
    assert ligne[0] == 0
