"""P09-D — la génération ne peut reformuler qu'un fait du catalogue."""

from unittest.mock import patch

from sentinelle.core import gemini_utils
from sentinelle.core import quiz
from sentinelle.core import scientific_sources as ss
from sentinelle.modules.anecdotes import anecdotes_service as ans


class FakeService:
    pass


def test_generation_anecdote_sourcee_recoit_le_document_et_le_refuse_sans_fait():
    reponse = [{
        "fait_id": "parker_record_2024",
        "titre": "Parker et le record",
        "texte": (
            "Parker Solar Probe a atteint environ 692 000 km/h lors de son "
            "approche du 24 décembre 2024. Cette mesure de vitesse est un "
            "record instrumental, pas une vitesse de la lumière."
        ),
    }]
    appels = []

    def faux_json(service, prompt, type_attendu=list):
        appels.append(prompt)
        return reponse

    with (
        patch.object(gemini_utils, "_gemini_service", return_value=FakeService()),
        patch.object(gemini_utils, "demander_json", side_effect=faux_json),
        patch.object(ans, "toutes_les_anecdotes", return_value=[]),
    ):
        lot = ans.generer_lot_gemini()

    assert len(lot) == 1
    assert lot[0]["source_id"] == "nasa_parker"
    assert "DOCUMENT SOURCE" in appels[0]
    assert (
        "https://science.nasa.gov/blogs/parker-solar-probe/2025/03/21/"
        "parker-solar-probe-primed-for-next-close-solar-approach"
    ) in appels[0]
    assert "692000" not in appels[0]  # la valeur est fournie par la fiche, pas par le modèle


def test_generation_anecdote_refuse_une_valeur_inventee():
    reponse = [{
        "fait_id": "parker_record_2024",
        "titre": "Parker et le record",
        "texte": (
            "Parker Solar Probe a atteint environ 635 000 km/h lors de son "
            "approche du 24 décembre 2024. Cette mesure de vitesse est un "
            "record instrumental, pas une vitesse de la lumière."
        ),
    }]
    with (
        patch.object(gemini_utils, "_gemini_service", return_value=FakeService()),
        patch.object(gemini_utils, "demander_json", return_value=reponse),
        patch.object(ans, "toutes_les_anecdotes", return_value=[]),
    ):
        assert ans.generer_lot_gemini() == []


def test_generation_quiz_sourcee_acceptee():
    reponse = [{
        "fait_id": "parker_record_2024",
        "question": "Quelle sonde a atteint environ 692 000 km/h près du Soleil ?",
        "choix": ["Parker Solar Probe", "Voyager 1", "Cassini", "Juno"],
        "bonne": 0,
        "explication": (
            "Parker Solar Probe a atteint ce record instrumental en décembre "
            "2024, lors d'une approche rapprochée du Soleil."
        ),
    }]
    with (
        patch.object(gemini_utils, "_gemini_service", return_value=FakeService()),
        patch.object(gemini_utils, "demander_json", return_value=reponse),
        patch.object(quiz, "questions_toutes", return_value=[]),
    ):
        lot = quiz.generer_lot_gemini()

    assert len(lot) == 1
    assert lot[0]["source_id"] == "nasa_parker"
    assert lot[0]["difficulte"] == "intermediaire"


def test_generation_quiz_refuse_une_question_sans_source_dans_le_catalogue():
    reponse = [{
        "fait_id": "fait_inconnu",
        "question": "Quelle sonde a atteint environ 692 000 km/h près du Soleil ?",
        "choix": ["Parker Solar Probe", "Voyager 1", "Cassini", "Juno"],
        "bonne": 0,
        "explication": "Une explication assez longue pour franchir la borne.",
    }]
    with (
        patch.object(gemini_utils, "_gemini_service", return_value=FakeService()),
        patch.object(gemini_utils, "demander_json", return_value=reponse),
        patch.object(quiz, "questions_toutes", return_value=[]),
    ):
        assert quiz.generer_lot_gemini() == []


def test_catalogue_source_est_complet_et_relu():
    for fait in ss.FAITS:
        source = ss.source_pour_fait(fait)
        assert source["source_id"] == fait["source_id"]
        assert fait["fait_id"]
        assert fait["domaine"]
        assert fait["difficulte"] in ("decouverte", "intermediaire", "avance")
