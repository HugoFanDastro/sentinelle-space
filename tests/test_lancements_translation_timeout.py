"""Retour 13/11 : un J-1 ne doit jamais attendre Gemini sans borne.

Le J-1 du Starship Flight 15 est resté suspendu ~3 min sur un 429
Gemini : `generate_content` n'avait aucun timeout. La fiche doit partir
avec la description VO si la traduction échoue, jamais bloquer le palier.
"""

from unittest.mock import MagicMock, patch

from sentinelle.modules.lancements import translation_service as ts


def test_client_gemini_est_borne_par_un_timeout():
    client = MagicMock()
    client.models.generate_content.return_value.text = "Traduction"

    with (
        patch.object(ts, "_load_from_cache", return_value=None),
        patch.object(ts, "_save_to_cache"),
        patch.object(ts, "_get_gemini_key", return_value="cle-test"),
        patch.object(ts.genai, "Client", return_value=client) as mock_client,
    ):
        assert ts.translate_to_french("Hello") == "Traduction"

    options = mock_client.call_args.kwargs["http_options"]
    assert options.timeout == ts.GEMINI_TIMEOUT_MS
    assert ts.GEMINI_TIMEOUT_MS <= 8000
