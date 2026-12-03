"""P08 — les lanceurs de sauvegarde ne dépendent plus d'un venv figé.

Le poste de référence utilise `.venv-p05-312`, mais la reconstruction sur un
autre ordinateur peut avoir `.venv` ou un autre chemin. Le lanceur doit donc
rester configurable sans installer d'interpréteur ni modifier les versions.
"""

from pathlib import Path


def _texte(nom: str) -> str:
    return Path(nom).read_text(encoding="utf-8-sig")


def test_les_deux_lanceurs_sont_configurables():
    for nom in ("Sauvegarder_Sentinelle.cmd", "Verifier_Sauvegarde_Sentinelle.cmd"):
        texte = _texte(nom)
        assert "SENTINELLE_PYTHON" in texte
        assert ".venv-p05-312" in texte
        assert ".venv\\Scripts\\python.exe" in texte


def test_le_venv_de_reference_est_prioritaire_sur_l_ancien():
    for nom in ("Sauvegarder_Sentinelle.cmd", "Verifier_Sauvegarde_Sentinelle.cmd"):
        texte = _texte(nom)
        assert texte.index("%~dp0.venv-p05-312\\Scripts") < texte.index(
            "%~dp0.venv\\Scripts"
        )


def test_aucun_chemin_absolu_dans_les_lanceurs():
    for nom in ("Sauvegarder_Sentinelle.cmd", "Verifier_Sauvegarde_Sentinelle.cmd"):
        texte = _texte(nom)
        assert "C:\\Users" not in texte
        assert "Projects\\Sentinelle" not in texte
