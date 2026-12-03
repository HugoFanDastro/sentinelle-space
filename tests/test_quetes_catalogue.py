"""Catalogues de quêtes générés : diversité, difficulté, repli et immuabilité.

Le catalogue legacy ne proposait que trois quêtes fixes par portée. Ici on
vérifie le nouveau contrat : trois difficultés, trois métriques distinctes,
objectifs bornés par le code, récompenses fixées par difficulté, et repli
statique diversifié quand Gemini échoue. Un catalogue déjà écrit pour une
période ne doit jamais être régénéré, et un choix admin ne doit jamais être
écrasé par une génération tardive.
"""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from sentinelle.core import database as db
from sentinelle.core import quetes
from sentinelle.core import quetes_public

PARIS = ZoneInfo("Europe/Paris")
PERIODE = "2026-W48"
DIMANCHE_MIDI = datetime(2026, 11, 22, 12, 0, tzinfo=PARIS)
BASCULE = datetime(2026, 11, 23, 0, 5, tzinfo=PARIS)
JEUDI = datetime(2026, 11, 19, 12, 0, tzinfo=PARIS)
VENDREDI = datetime(2026, 11, 20, 12, 0, tzinfo=PARIS)


def _reponse_valide() -> list[dict]:
    """Trois quêtes valides, volontairement dans le désordre."""
    return [
        {
            "difficulte": "difficile",
            "metric": "xp",
            "objectif": 900,
            "titre": "Poussée orbitale",
            "description": (
                "Gagne {objectif} XP cette semaine (hors quêtes) pour "
                "atteindre l'orbite."
            ),
        },
        {
            "difficulte": "facile",
            "metric": "messages",
            "objectif": 45,
            "titre": "Balise de proximité",
            "description": (
                "Envoie {objectif} messages cette semaine pour signaler ta "
                "présence à l'équipage."
            ),
        },
        {
            "difficulte": "moyen",
            "metric": "quiz",
            "objectif": 9,
            "titre": "Alignement des étoiles",
            "description": (
                "Donne {objectif} bonnes réponses au quiz cette semaine."
            ),
        },
    ]


def _inserer_selection(
    quete_id: str, *, source: str = "rotation", statut: str = "en_attente"
) -> None:
    conn = db.get_connection()
    try:
        conn.execute(
            """
            INSERT INTO quetes_selections
                (portee, periode, quete_id, source, statut, date_echeance,
                 environnement)
            VALUES ('hebdo', ?, ?, ?, ?, '2026-11-22T23:00:00+00:00', 'prod')
            """,
            (PERIODE, quete_id, source, statut),
        )
        conn.commit()
    finally:
        conn.close()


def _verifier_catalogue(catalogue: tuple[dict, ...]) -> None:
    assert [q["difficulte"] for q in catalogue] == list(quetes.DIFFICULTES)
    assert [q["id"] for q in catalogue] == list(quetes.SLOTS["hebdo"])
    assert len({q["metric"] for q in catalogue}) == 3
    for quete in catalogue:
        minimum, maximum = quetes.OBJECTIFS["hebdo"][quete["difficulte"]][
            quete["metric"]
        ]
        assert minimum <= quete["objectif"] <= maximum
        assert (quete["xp"], quete["eclats"]) == quetes.RECOMPENSES["hebdo"][
            quete["difficulte"]
        ]
        assert "{objectif}" not in quete["description"]
        assert str(quete["objectif"]) in quete["description"]


def test_generation_valide_trie_les_difficultes_et_fixe_les_recompenses():
    catalogue, source = quetes.generer_catalogue(
        "hebdo", PERIODE, demander_json=lambda _: _reponse_valide()
    )

    assert source == quetes.ORIGINE_GEMINI
    _verifier_catalogue(catalogue)
    assert catalogue[0]["titre"] == "Balise de proximité"
    assert catalogue[1]["titre"] == "Alignement des étoiles"
    assert catalogue[2]["titre"] == "Poussée orbitale"


def test_ia_invalide_ou_absente_replie_sur_trois_quetes_diversifiees():
    invalide = _reponse_valide()
    invalide[1]["metric"] = invalide[0]["metric"]  # deux fois « xp »

    catalogue, source = quetes.generer_catalogue(
        "hebdo", PERIODE, demander_json=lambda _: invalide
    )
    assert source == quetes.ORIGINE_FALLBACK
    _verifier_catalogue(catalogue)

    autre, source_absente = quetes.generer_catalogue(
        "hebdo", PERIODE, demander_json=lambda _: None
    )
    assert source_absente == quetes.ORIGINE_FALLBACK
    _verifier_catalogue(autre)
    assert len({q["metric"] for q in autre}) == 3


def test_catalogue_est_stocke_et_ne_change_plus_pour_la_periode():
    premier = quetes.garantir_catalogue(
        "hebdo", PERIODE, demander_json=lambda _: _reponse_valide()
    )
    assert premier["generee"] is True
    assert premier["stockee"] is True
    assert quetes.catalogue_pour("hebdo", PERIODE)[1]["titre"] == (
        "Alignement des étoiles"
    )
    conn = db.get_connection()
    try:
        source = conn.execute(
            "SELECT source FROM quetes_catalogues WHERE portee = 'hebdo' "
            "AND periode = ? AND environnement = 'prod'",
            (PERIODE,),
        ).fetchone()["source"]
    finally:
        conn.close()
    assert source == quetes.ORIGINE_GEMINI

    autre = _reponse_valide()
    autre[0]["titre"] = "Titre qui ne doit jamais remplacer l'existant"
    second = quetes.garantir_catalogue(
        "hebdo", PERIODE, demander_json=lambda _: autre
    )
    assert second["generee"] is False
    assert quetes.catalogue_pour("hebdo", PERIODE)[2]["titre"] == (
        "Poussée orbitale"
    )


def test_rotation_en_attente_est_normalisee_sur_le_slot_moyen():
    _inserer_selection("hebdo_xp_120")

    resultat = quetes.garantir_catalogue(
        "hebdo", PERIODE, demander_json=lambda _: _reponse_valide()
    )
    assert resultat["normalisee"] is True

    choix = quetes.selection_pour("hebdo", PERIODE)
    assert choix["quete"]["id"] == "hebdo_vocal_20"
    assert choix["quete"]["metric"] == "quiz"
    conn = db.get_connection()
    try:
        ligne = conn.execute(
            "SELECT quete_id FROM quetes_selections WHERE periode = ?",
            (PERIODE,),
        ).fetchone()
    finally:
        conn.close()
    assert ligne["quete_id"] == "hebdo_vocal_20"


@pytest.mark.parametrize(
    "source,statut,raison",
    [
        ("admin", "en_attente", "selection_admin"),
        ("rotation", "verrouillee", "selection_verrouillee"),
    ],
)
def test_une_selection_admin_ou_verrouillee_n_est_pas_ecrasee(
    source, statut, raison
):
    _inserer_selection("hebdo_xp_120", source=source, statut=statut)
    appels = []

    resultat = quetes.garantir_catalogue(
        "hebdo",
        PERIODE,
        demander_json=lambda prompt: appels.append(prompt) or _reponse_valide(),
    )

    assert resultat["generee"] is False
    assert resultat["raison"] == raison
    assert appels == []
    assert quetes.catalogue_pour("hebdo", PERIODE) == quetes.QUETES_HEBDO


def test_un_repli_statique_est_remplace_quand_gemini_revient():
    premier = quetes.garantir_catalogue(
        "hebdo", PERIODE, demander_json=lambda _: None
    )
    assert premier["source"] == quetes.ORIGINE_FALLBACK
    assert quetes.catalogue_pour("hebdo", PERIODE)[0]["titre"] == "Silence radio"

    second = quetes.garantir_catalogue(
        "hebdo", PERIODE, demander_json=lambda _: _reponse_valide()
    )
    assert second["generee"] is True
    assert second["source"] == quetes.ORIGINE_GEMINI
    assert quetes.catalogue_pour("hebdo", PERIODE)[0]["titre"] == (
        "Balise de proximité"
    )


def test_un_repli_avec_choix_admin_n_est_pas_retente():
    quetes.garantir_catalogue("hebdo", PERIODE, demander_json=lambda _: None)
    _inserer_selection("hebdo_xp_120", source="admin", statut="en_attente")
    appels = []

    resultat = quetes.garantir_catalogue(
        "hebdo",
        PERIODE,
        demander_json=lambda prompt: appels.append(prompt) or _reponse_valide(),
    )

    assert resultat["generee"] is False
    assert appels == []
    assert quetes.catalogue_pour("hebdo", PERIODE)[0]["titre"] == "Silence radio"


def test_le_catalogue_genere_alimente_le_choix_et_le_verrouillage():
    quetes.garantir_catalogue(
        "hebdo", PERIODE, demander_json=lambda _: _reponse_valide()
    )

    resultat = quetes.choisir(
        "hebdo", "hebdo_vocal_20", choisie_par="Ada", maintenant=DIMANCHE_MIDI
    )
    assert resultat["ok"] is True
    assert resultat["quete"]["metric"] == "quiz"
    assert resultat["quete"]["titre"] == "Alignement des étoiles"

    choix = quetes.selection_pour("hebdo", PERIODE)
    assert choix["source"] == quetes.SOURCE_ADMIN
    assert choix["quete"]["titre"] == "Alignement des étoiles"

    echeances = quetes.verrouiller_echeances(maintenant=BASCULE)
    hebdo = next(e for e in echeances if e["portee"] == "hebdo")
    assert hebdo["quete"]["id"] == "hebdo_vocal_20"
    assert hebdo["quete"]["metric"] == "quiz"


def test_message_et_boutons_affichent_difficulte_et_recompense():
    quetes.garantir_catalogue(
        "hebdo", PERIODE, demander_json=lambda _: _reponse_valide()
    )
    paquet = quetes.periode_suivante("hebdo", DIMANCHE_MIDI)

    contenu = quetes_public._contenu_selection("hebdo", paquet)
    assert "🟢 Facile" in contenu
    assert "🟠 Moyen" in contenu
    assert "🔴 Difficile" in contenu
    assert "🎁 **120 XP + 18 ✨**" in contenu
    rotation = quetes.rotation_pour("hebdo", PERIODE)
    assert (
        "Sans choix avant l'échéance, la rotation automatique s'appliquera : "
        f"**{quetes.titre_avec_difficulte(rotation)}**."
    ) in contenu

    vue = quetes_public.VueSelectionQuetes("hebdo", periode=PERIODE)
    boutons = list(vue.children)
    assert len(boutons) == 3
    assert boutons[0].label.startswith("🟢 Facile · ")
    assert boutons[1].label.startswith("🟠 Moyen · ")
    assert boutons[2].label.startswith("🔴 Difficile · ")
    assert [b.custom_id for b in boutons] == [
        f"quete:hebdo:{quete_id}" for quete_id in quetes.SLOTS["hebdo"]
    ]


def test_panneau_public_affiche_la_difficulte_de_la_rotation_moyenne():
    quetes.garantir_catalogue(
        "hebdo", PERIODE, demander_json=lambda _: _reponse_valide()
    )

    etat = quetes.etat_quetes("0", jour="2026-11-23")
    embed = quetes.embed_panneau_public(etat)

    assert any("🟠 Moyen ·" in champ.name for champ in embed.fields)
    assert "Rotation automatique" in embed.footer.text


def _ancien_catalogue() -> tuple[dict, ...]:
    """Catalogue figé du 22/11 avant le relèvement des objectifs.

    C'est exactement la forme des données de production pour 2026-W48 :
    « moyen / messages 25 » était trop facile pour une semaine entière.
    """
    return (
        {
            "id": quetes.SLOTS["hebdo"][0], "slot": 0,
            "difficulte": "facile", "metric": "daily", "objectif": 3,
            "titre": "Premier quartier",
            "description": "Réclame ton daily 3 jours cette semaine.",
            "xp": 15, "eclats": 8,
        },
        {
            "id": quetes.SLOTS["hebdo"][1], "slot": 1,
            "difficulte": "moyen", "metric": "messages", "objectif": 25,
            "titre": "Signal radio orbital",
            "description": "Envoie 25 messages cette semaine.",
            "xp": 22, "eclats": 12,
        },
        {
            "id": quetes.SLOTS["hebdo"][2], "slot": 2,
            "difficulte": "difficile", "metric": "quiz", "objectif": 7,
            "titre": "Encyclopédie du Cosmos",
            "description": "Donne 7 bonnes réponses au quiz cette semaine.",
            "xp": 35, "eclats": 18,
        },
    )


def test_les_recompenses_d_un_catalogue_fige_suivent_le_bareme_actuel():
    """La semaine W48 avait été figée avec 15/22/35 XP avant le retour.

    Le staff ne doit pas attendre la semaine suivante pour voir les
    nouvelles récompenses : le barème du code s'applique à la lecture,
    sans changer l'objectif ni le thème du catalogue déjà figé.
    """
    quetes.enregistrer_catalogue(
        "hebdo", PERIODE, _ancien_catalogue(), quetes.ORIGINE_GEMINI
    )

    catalogue = quetes.catalogue_pour("hebdo", PERIODE)

    assert [quete["objectif"] for quete in catalogue] == [3, 25, 7]
    assert [
        (quete["xp"], quete["eclats"]) for quete in catalogue
    ] == [(60, 10), (120, 18), (240, 30)]


def test_un_catalogue_hors_bornes_est_recalibre_avant_la_periode():
    """Retour 22/11 : 25 messages sur 7 jours, c'est trop facile.

    Le catalogue W48 était déjà figé en production avec l'ancien équilibre.
    Le relèvement des bornes doit le remplacer AVANT le début de la semaine,
    sans attendre une intervention manuelle.
    """
    quetes.enregistrer_catalogue(
        "hebdo", PERIODE, _ancien_catalogue(), quetes.ORIGINE_GEMINI
    )
    assert quetes.catalogue_pour("hebdo", PERIODE)[1]["objectif"] == 25

    resultat = quetes.garantir_catalogue(
        "hebdo", PERIODE, demander_json=lambda _: _reponse_valide()
    )

    assert resultat["generee"] is True
    assert resultat["stockee"] is True
    catalogue = quetes.catalogue_pour("hebdo", PERIODE)
    _verifier_catalogue(catalogue)
    assert catalogue[1]["objectif"] == 9  # moyen : plus 25 messages
    assert all(quete["objectif"] != 25 for quete in catalogue)


def test_un_catalogue_hors_bornes_reste_recalibre_si_gemini_tombe():
    """Même sans Gemini, l'ancien équilibre ne doit pas survivre."""
    quetes.enregistrer_catalogue(
        "hebdo", PERIODE, _ancien_catalogue(), quetes.ORIGINE_GEMINI
    )

    resultat = quetes.garantir_catalogue(
        "hebdo", PERIODE, demander_json=lambda _: None
    )

    assert resultat["generee"] is True
    assert resultat["source"] == quetes.ORIGINE_FALLBACK
    catalogue = quetes.catalogue_pour("hebdo", PERIODE)
    _verifier_catalogue(catalogue)
    assert catalogue[1]["objectif"] >= 100


def test_le_lundi_matin_un_catalogue_courant_hors_bornes_est_recalibre():
    """Un déploiement lundi après minuit doit encore corriger la semaine.

    `generer_catalogues_si_besoin` ne regardait que la période SUIVANTE ;
    déployé à 00:10, il laissait la semaine commencée sur 25 messages.
    """
    quetes.enregistrer_catalogue(
        "hebdo", PERIODE, _ancien_catalogue(), quetes.ORIGINE_GEMINI
    )
    lundi_matin = datetime(2026, 11, 23, 6, 0, tzinfo=PARIS)

    resultat = quetes.generer_catalogues_si_besoin(
        maintenant=lundi_matin, demander_json=lambda _: _reponse_valide()
    )

    assert resultat["hebdo"]["periode"] == PERIODE
    assert resultat["hebdo"]["generee"] is True
    assert quetes.catalogue_pour("hebdo", PERIODE)[1]["objectif"] == 9


def test_le_lundi_matin_un_catalogue_conforme_ne_relance_pas_gemini():
    """Un repli déjà conforme ne doit pas retarder l'annonce de 00:00:05."""
    quetes.enregistrer_catalogue(
        "hebdo", PERIODE,
        quetes.catalogue_statique_diversifie("hebdo"),
        quetes.ORIGINE_FALLBACK,
    )
    appels = []

    resultat = quetes.generer_catalogues_si_besoin(
        maintenant=datetime(2026, 11, 23, 6, 0, tzinfo=PARIS),
        demander_json=lambda prompt: appels.append(prompt) or _reponse_valide(),
    )

    assert resultat == {}
    assert appels == []


def test_bonus_extreme_tombe_une_semaine_sur_quatre():
    bonus = quetes.quete_extreme_pour("hebdo", "2026-W48")
    assert bonus is not None
    assert bonus["difficulte"] == "extreme"
    assert bonus["id"] == "hebdo_extreme"
    assert bonus["objectif"] >= max(
        quetes.OBJECTIFS["hebdo"]["difficile"][bonus["metric"]]
    )
    assert (bonus["xp"], bonus["eclats"]) == quetes.RECOMPENSE_EXTREME_HEBDO

    assert quetes.quete_extreme_pour("hebdo", "2026-W47") is None
    assert quetes.quete_extreme_pour("hebdo", "2026-W49") is None
    assert quetes.quete_extreme_pour("mensuel", "2026-11") is None
    assert quetes.quete_extreme_pour("hebdo", "n'importe quoi") is None

    # Déterministe : deux lectures de la même semaine donnent le même bonus.
    assert quetes.quete_extreme_pour("hebdo", "2026-W48") == bonus


def test_panneau_public_affiche_le_bonus_extreme():
    etat = quetes.etat_quetes("0", jour="2026-11-23")
    bonus = next(
        element for element in etat["quetes"] if element["portee"] == "extreme"
    )
    assert bonus["periode"] == "2026-W48"
    assert bonus["quete"]["objectif"] == 300
    assert bonus["quete"]["titre"] == "Quart de veille prolongé"

    embed = quetes.embed_panneau_public(etat)
    assert any(
        "🌠 Bonus" in champ.name and "🔥 Extrême" in champ.name
        for champ in embed.fields
    )


def test_bonus_extreme_est_verse_une_seule_fois():
    from sentinelle.core import niveaux

    niveaux.ajouter_xp(
        "extreme1", "Ada", 300, source="vocal",
        semaine="2026-W48", appliquer_plafond=False,
    )

    premier = quetes.verifier_et_recompenser(
        "extreme1", "Ada", jour="2026-11-23"
    )
    bonus = next(
        r for r in premier if r["quete"]["id"] == "hebdo_extreme"
    )
    assert (bonus["gagne"], bonus["eclats"]) == quetes.RECOMPENSE_EXTREME_HEBDO
    assert quetes.verifier_et_recompenser(
        "extreme1", "Ada", jour="2026-11-23"
    ) == []


def test_generation_seulement_a_l_approche_de_la_fenetre():
    trop_tot = quetes.generer_catalogues_si_besoin(
        maintenant=JEUDI, demander_json=lambda _: _reponse_valide()
    )
    assert trop_tot == {}

    resultat = quetes.generer_catalogues_si_besoin(
        maintenant=VENDREDI, demander_json=lambda _: _reponse_valide()
    )
    assert resultat["hebdo"]["periode"] == PERIODE
    assert resultat["hebdo"]["generee"] is True
