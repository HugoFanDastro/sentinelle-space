"""Garde-fous Windows : lanceurs .cmd en CRLF, UTF-8 sans BOM."""

from pathlib import Path

RACINE = Path(__file__).resolve().parents[1]
LANCEURS = ("Sauvegarder_Sentinelle.cmd", "Verifier_Sauvegarde_Sentinelle.cmd")


def test_gitattributes_impose_crlf_aux_cmd():
    lignes = (RACINE / ".gitattributes").read_text(encoding="utf-8").splitlines()
    assert "*.cmd text eol=crlf" in [ligne.strip() for ligne in lignes]


def test_lanceurs_crlf_sans_bom():
    for nom in LANCEURS:
        brut = (RACINE / nom).read_bytes()
        assert not brut.startswith(b"\xef\xbb\xbf"), f"BOM UTF-8 dans {nom}"
        assert brut.count(b"\n") == brut.count(b"\r\n"), f"LF isolé dans {nom}"
        texte = brut.decode("utf-8")
        assert texte.startswith("@echo off\r\n"), nom
