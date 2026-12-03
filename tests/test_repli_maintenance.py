"""P07 — le canal de maintenance ne perd pas une alerte en silence."""

import json

from sentinelle.core import discord_log_handler as dlh
from sentinelle.core import superviseur as sup

URL = "https://discord.com/api/webhooks/99999/logs"


class _Reponse:
    def __init__(self, status_code: int):
        self.status_code = status_code
        self.text = ""


def test_echec_reseau_ecrit_un_repli_local_sans_url(tmp_path, monkeypatch):
    fichier = tmp_path / "alertes.jsonl"
    monkeypatch.setattr(dlh, "FICHIER_REPLI", fichier)
    monkeypatch.setattr(dlh.config, "get_webhook", lambda categorie: URL)

    def _boom(*args, **kwargs):
        raise OSError("réseau coupé")

    monkeypatch.setattr(dlh.requests, "post", _boom)
    assert dlh.send_error_to_discord(
        "test", f"panne {URL}", public=False
    ) is False

    lignes = fichier.read_text(encoding="utf-8").splitlines()
    entree = json.loads(lignes[0])
    assert entree["module"] == "test"
    assert "https://" not in entree["message"]
    assert "<url>" in entree["message"]


def test_un_secret_dans_le_message_est_masque(tmp_path, monkeypatch):
    fichier = tmp_path / "alertes.jsonl"
    monkeypatch.setattr(dlh, "FICHIER_REPLI", fichier)
    monkeypatch.setattr(dlh.config, "get_webhook", lambda categorie: URL)
    monkeypatch.setattr(
        dlh.requests, "post",
        lambda *a, **k: (_ for _ in ()).throw(OSError("réseau coupé")),
    )

    assert dlh.send_error_to_discord(
        "test", "échec token=super-secret Authorization: Bearer abcdef123456"
    ) is False

    texte = fichier.read_text(encoding="utf-8")
    assert "super-secret" not in texte
    assert "abcdef123456" not in texte
    assert "<secret>" in texte


def test_rotation_conserve_l_ancien_fichier(tmp_path, monkeypatch):
    fichier = tmp_path / "alertes.jsonl"
    monkeypatch.setattr(dlh, "FICHIER_REPLI", fichier)
    monkeypatch.setattr(dlh, "TAILLE_MAX_REPLI", 10)
    monkeypatch.setattr(dlh.config, "get_webhook", lambda categorie: URL)
    monkeypatch.setattr(
        dlh.requests, "post", lambda *a, **k: (_ for _ in ()).throw(OSError("ko"))
    )

    dlh.consigner_repli("test", "premier message")
    dlh.consigner_repli("test", "deuxieme message")

    assert fichier.exists()
    assert fichier.with_suffix(".jsonl.1").exists()
    assert "premier message" in fichier.with_suffix(".jsonl.1").read_text(
        encoding="utf-8"
    )
    assert "deuxieme message" in fichier.read_text(encoding="utf-8")


def test_echec_ecriture_locale_ne_leve_pas(tmp_path, monkeypatch):
    bloquant = tmp_path / "bloquant"
    bloquant.write_text("pas un dossier", encoding="utf-8")
    monkeypatch.setattr(dlh, "FICHIER_REPLI", bloquant / "alertes.jsonl")
    critiques = []
    monkeypatch.setattr(
        dlh.scheduler_logger, "critical",
        lambda message, *args: critiques.append((message, args)),
    )

    dlh.consigner_repli("test", "alerte critique")

    assert critiques
    assert "repli local impossible" in critiques[-1][0]


def test_recursion_d_envoi_est_evitee(monkeypatch):
    appels = []
    monkeypatch.setattr(
        dlh.scheduler_logger, "critical",
        lambda message, *args: appels.append((message, args)),
    )

    def _recursif(module, message, traceback_str="", public=False):
        return dlh.send_error_to_discord("encore", message)

    monkeypatch.setattr(dlh, "_envoyer_alerte", _recursif)

    assert dlh.send_error_to_discord("test", "panne") is False
    assert any("récursion" in appel[0] for appel in appels)


def test_succes_ne_cree_pas_de_repli(tmp_path, monkeypatch):
    fichier = tmp_path / "alertes.jsonl"
    monkeypatch.setattr(dlh, "FICHIER_REPLI", fichier)
    monkeypatch.setattr(dlh.config, "get_webhook", lambda categorie: URL)
    monkeypatch.setattr(
        dlh.requests, "post", lambda *a, **k: _Reponse(204)
    )

    assert dlh.send_error_to_discord("test", "ok") is True
    assert not fichier.exists()


def test_supervision_refusee_ecrit_aussi_un_repli(tmp_path, monkeypatch):
    fichier = tmp_path / "alertes.jsonl"
    monkeypatch.setattr(dlh, "FICHIER_REPLI", fichier)
    monkeypatch.setattr(
        dlh.config, "get_webhook", lambda categorie: URL
    )
    monkeypatch.setattr(
        "requests.post", lambda *a, **k: _Reponse(500)
    )

    sup._envoyer_log("⚠️", "gateway déconnectée")

    assert fichier.exists()
    assert "gateway déconnectée" in fichier.read_text(encoding="utf-8")
