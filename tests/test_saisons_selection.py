"""Sélection IA de la saison suivante : fenêtre, choix, rotation, ouverture.

La saison active de référence court du 15/11 au 27/12/2026. La fenêtre de
choix doit couvrir les sept derniers jours (20 → 27/12) et se verrouiller
au basculement du 28/12 à 00:00 Paris. Sans choix, la première candidate
(la plus accessible) ouvre la saison suivante. Un choix admin ne doit
jamais être écrasé par une régénération Gemini.
"""

from datetime import datetime
from zoneinfo import ZoneInfo

from sentinelle.core import saisons
from sentinelle.core import saisons_selection

PARIS = ZoneInfo("Europe/Paris")


def _maintenant(jour: str, heure: int = 12) -> datetime:
    return datetime.fromisoformat(f"{jour}T{heure:02d}:00:00").replace(
        tzinfo=PARIS
    )


def _saison_active():
    return saisons.creer(
        "Saison active",
        "2026-11-15",
        "2026-12-27",
        theme="La saison en cours",
        multiplicateur=1.0,
        badge_nom="Badge actif",
        badge_emoji="🌌",
    )["saison"]


def _gemini(noms=("Les veilleurs", "Poussière d'étoiles", "Au-delà de la ceinture")):
    return [
        {
            "nom": noms[0],
            "theme": (
                "Une saison de veille et de coopération pour toute la "
                "station spatiale."
            ),
            "badge_nom": "Veilleur orbital",
            "badge_emoji": "🛰️",
            "multiplicateur": 1.0,
        },
        {
            "nom": noms[1],
            "theme": (
                "Traverser un nuage de poussière cosmique en semant des "
                "étoiles et de l'entraide."
            ),
            "badge_nom": "Semeur d'étoiles",
            "badge_emoji": "✨",
            "multiplicateur": 1.25,
        },
        {
            "nom": noms[2],
            "theme": (
                "Cap sur la ceinture d'astéroïdes et les confins pour les "
                "explorateurs les plus déterminés."
            ),
            "badge_nom": "Explorateur des confins",
            "badge_emoji": "🪐",
            "multiplicateur": 1.5,
        },
    ]


def _preparer(montenant=None, **kwargs):
    return saisons_selection.preparer_selection(
        maintenant=montenant or _maintenant("2026-12-20"),
        **kwargs,
    )


def test_fenetre_de_selection_s_ouvre_sept_jours_avant_la_fin():
    _saison_active()

    avant = saisons_selection.etat_selection(
        maintenant=_maintenant("2026-12-19", 23)
    )
    assert avant["statut"] == "hors_fenetre"
    assert avant["periode"] == "2026-12-28"

    ouverture = saisons_selection.etat_selection(
        maintenant=_maintenant("2026-12-20", 0)
    )
    assert ouverture["statut"] == "ouverte"
    assert ouverture["debut"] == "2026-12-28"
    assert ouverture["fin"] == "2027-02-08"

    dernier_jour = saisons_selection.etat_selection(
        maintenant=_maintenant("2026-12-27", 23)
    )
    assert dernier_jour["statut"] == "ouverte"

    bascule = saisons_selection.etat_selection(
        maintenant=_maintenant("2026-12-28", 0)
    )
    assert bascule["statut"] == "echeance"


def test_catalogue_gemini_est_fige_pour_la_periode():
    _saison_active()
    paquet = _preparer(demander_json=lambda prompt: _gemini())

    assert paquet["statut"] == "ouverte"
    assert paquet["source_catalogue"] == saisons_selection.SOURCE_GEMINI
    assert [c["id"] for c in paquet["catalogue"]] == list(
        saisons_selection.CANDIDAT_IDS
    )
    assert [c["multiplicateur"] for c in paquet["catalogue"]] == [1.0, 1.25, 1.5]
    noms = [c["nom"] for c in paquet["catalogue"]]

    appels = []

    def _autre(prompt):
        appels.append(prompt)
        return _gemini(("Autre A", "Autre B", "Autre C"))

    second = _preparer(
        montenant=_maintenant("2026-12-21"),
        demander_json=_autre,
    )
    assert appels == []
    assert [c["nom"] for c in second["catalogue"]] == noms


def test_catalogue_invalide_replie_puis_est_recalé_tant_que_rotation():
    _saison_active()

    def _invalide(prompt):
        return [
            {
                "nom": "Trop court",
                "theme": "x",
                "badge_nom": "B",
                "badge_emoji": "🌌",
                "multiplicateur": 9.0,
            }
        ]

    paquet = _preparer(demander_json=_invalide)
    assert paquet["source_catalogue"] == saisons_selection.SOURCE_FALLBACK
    assert [c["nom"] for c in paquet["catalogue"]] == [
        "Les veilleurs de l'orbite",
        "Poussière d'étoiles",
        "Au-delà de la ceinture",
    ]
    assert paquet["selection"]["source"] == saisons_selection.SOURCE_ROTATION

    recalé = _preparer(
        montenant=_maintenant("2026-12-21"),
        demander_json=lambda prompt: _gemini(),
    )
    assert recalé["source_catalogue"] == saisons_selection.SOURCE_GEMINI
    assert recalé["catalogue"][0]["nom"] == "Les veilleurs"


def test_choix_admin_reste_modifiable_puis_ouvre_la_saison():
    _saison_active()
    _preparer(demander_json=lambda prompt: _gemini())

    premier = saisons_selection.choisir(
        "2026-12-28", "candidat_3", "Ada",
        maintenant=_maintenant("2026-12-21"),
    )
    assert premier["ok"] is True
    assert premier["selection"]["source"] == saisons_selection.SOURCE_ADMIN

    second = saisons_selection.choisir(
        "2026-12-28", "candidat_2", "Grace",
        maintenant=_maintenant("2026-12-22"),
    )
    assert second["ok"] is True
    assert second["selection"]["candidat_id"] == "candidat_2"
    assert second["selection"]["choisie_par"] == "Grace"

    verrouillees = saisons_selection.verrouiller_echeances(
        maintenant=_maintenant("2026-12-28", 0)
    )
    assert len(verrouillees) == 1
    assert verrouillees[0]["statut"] == saisons_selection.STATUT_VERROUILLEE

    activation = saisons_selection.activer_saison_suivante(jour="2026-12-28")
    assert activation["ok"] is True
    assert activation["creee"] is True
    saison = activation["saison"]
    assert saison["nom"] == "Poussière d'étoiles"
    assert saison["date_debut"] == "2026-12-28"
    assert saison["date_fin"] == "2027-02-08"
    assert saison["multiplicateur"] == 1.25
    assert saison["badge_nom"] == "Semeur d'étoiles"
    assert saisons.saison_active()["id"] == saison["id"]

    selection = saisons_selection.selection_pour("2026-12-28")
    assert selection["statut"] == saisons_selection.STATUT_ACTIVEE
    assert selection["saison_id"] == saison["id"]

    encore = saisons_selection.activer_saison_suivante(jour="2026-12-29")
    assert encore["ok"] is True
    assert encore["creee"] is False
    assert encore["saison"]["id"] == saison["id"]


def test_sans_choix_la_rotation_ouvre_la_premiere_candidate():
    _saison_active()
    _preparer(demander_json=lambda prompt: _gemini())
    saisons_selection.verrouiller_echeances(
        maintenant=_maintenant("2026-12-28", 0)
    )

    activation = saisons_selection.activer_saison_suivante(jour="2026-12-28")
    assert activation["ok"] is True
    assert activation["saison"]["nom"] == "Les veilleurs"
    assert activation["saison"]["multiplicateur"] == 1.0

    selection = saisons_selection.selection_pour("2026-12-28")
    assert selection["source"] == saisons_selection.SOURCE_ROTATION
    assert selection["candidat_id"] == "candidat_1"


def test_un_choix_admin_n_est_jamais_ecrase_par_un_repli():
    _saison_active()
    _preparer(demander_json=lambda prompt: None)
    saisons_selection.choisir(
        "2026-12-28", "candidat_2", "Ada",
        maintenant=_maintenant("2026-12-21"),
    )

    paquet = _preparer(
        montenant=_maintenant("2026-12-22"),
        demander_json=lambda prompt: _gemini(("Nouveau A", "Nouveau B", "Nouveau C")),
    )
    assert paquet["source_catalogue"] == saisons_selection.SOURCE_FALLBACK
    assert paquet["catalogue"][0]["nom"] == "Les veilleurs de l'orbite"
    assert paquet["selection"]["candidat_id"] == "candidat_2"


def test_choisir_refuse_hors_fenetre_et_apres_echeance():
    _saison_active()
    _preparer(demander_json=lambda prompt: _gemini())

    avant = saisons_selection.choisir(
        "2026-12-28", "candidat_1", "Ada",
        maintenant=_maintenant("2026-12-19"),
    )
    assert avant["ok"] is False
    assert "pas ouverte" in avant["erreur"]

    apres = saisons_selection.choisir(
        "2026-12-28", "candidat_1", "Ada",
        maintenant=_maintenant("2026-12-28", 0),
    )
    assert apres["ok"] is False

    inconnu = saisons_selection.choisir(
        "2026-12-28", "candidat_9", "Ada",
        maintenant=_maintenant("2026-12-22"),
    )
    assert inconnu["ok"] is False


def test_saison_de_continuite_si_la_fenetre_est_entierement_manquee():
    absent = saisons_selection.activer_saison_suivante(jour="2026-12-28")
    assert absent["ok"] is True
    assert absent["saison"] is None

    continuite = saisons_selection.activer_saison_suivante(
        jour="2026-12-28", creer_sans_selection=True
    )
    assert continuite["ok"] is True
    assert continuite["creee"] is True
    assert continuite["saison"]["nom"] == "Les veilleurs de l'orbite"
    assert continuite["saison"]["date_debut"] == "2026-12-28"
    assert continuite["saison"]["date_fin"] == "2027-02-08"


def test_nom_deja_utilise_est_date_a_l_ouverture():
    ancienne = saisons.creer(
        "Les veilleurs de l'orbite",
        "2026-01-01",
        "2026-02-12",
        badge_nom="Ancien badge",
        badge_emoji="🌌",
    )["saison"]
    saisons.cloturer(ancienne["id"])
    _saison_active()

    _preparer(demander_json=lambda prompt: None)
    saisons_selection.verrouiller_echeances(
        maintenant=_maintenant("2026-12-28", 0)
    )
    activation = saisons_selection.activer_saison_suivante(jour="2026-12-28")

    assert activation["ok"] is True
    assert activation["saison"]["nom"] == (
        "Les veilleurs de l'orbite (2026-12-28)"
    )
    assert activation["saison"]["badge_nom"] == (
        "Veilleur orbital (2026-12-28)"
    )


def test_annonce_publique_est_idempotente():
    _saison_active()
    _preparer(demander_json=lambda prompt: _gemini())
    saisons_selection.verrouiller_echeances(
        maintenant=_maintenant("2026-12-28", 0)
    )
    saisons_selection.activer_saison_suivante(jour="2026-12-28")

    elements = saisons_selection.selections_a_annoncer()
    assert len(elements) == 1
    assert elements[0]["saison"]["nom"] == "Les veilleurs"

    saisons_selection.marquer_annonce(elements[0]["selection"]["id"])
    assert saisons_selection.selections_a_annoncer() == []
