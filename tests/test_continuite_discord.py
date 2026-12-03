"""Continuité Discord après rotation d'un webhook (G02-B3).

Décision G02-B2 : remplacer un webhook ne supprime pas les messages, mais
seul le webhook propriétaire peut les modifier. Un `404` devient donc
ambigu — message supprimé, ou message appartenant à l'ancien webhook. Ces
tests verrouillent la qualification, la garde de livraison qui survit à la
rotation, et la suppression qui n'efface une trace que sur preuve.
"""

import asyncio
import json

import pytest

from sentinelle.core import continuite_discord as cont
from sentinelle.core import discord_sender as ds
from sentinelle.core.discord_sender import DiscordSender


@pytest.fixture(autouse=True)
def _gardes_isoles(monkeypatch):
    """Aucune persistance réelle, aucun réseau, horloge contrôlée."""
    ds._reinitialiser_garde_fous()
    monkeypatch.setattr(ds, "_sauvegarder_gardes", lambda *a, **k: None)
    cont.reinitialiser_cache()
    yield
    ds._reinitialiser_garde_fous()
    cont.reinitialiser_cache()


def _coro(valeur):
    async def _f(*args, **kwargs):
        return valeur

    return _f


# ── Qualification pure ────────────────────────────────────────────

def test_qualifier_distingue_les_cinq_situations():
    assert cont.qualifier(200, None, None) == cont.EDITE
    assert cont.qualifier(204, None, None) == cont.EDITE
    assert cont.qualifier(401, None, None) == cont.PERMISSION
    assert cont.qualifier(403, None, None) == cont.PERMISSION
    # Webhook inconnu (10015) : notre URL est morte, ce n'est pas le message.
    assert cont.qualifier(404, 10015, True) == cont.PERMISSION
    # 404 ambigu : seule la présence réelle tranche.
    assert cont.qualifier(404, 10008, True) == cont.ANCIEN_PROPRIETAIRE
    assert cont.qualifier(404, 10008, False) == cont.ABSENT
    assert cont.qualifier(404, 10008, None) == cont.INDETERMINE
    # Jamais définitif.
    assert cont.qualifier(429, None, True) == cont.TEMPORAIRE
    assert cont.qualifier(500, None, True) == cont.TEMPORAIRE
    assert cont.qualifier(None, None, None) == cont.TEMPORAIRE


def test_tout_module_qui_utilise_continuite_l_importe():
    """Un `NameError` latent ne se voit que sur la branche 404 jamais prise.

    G02-B3 : `launch_service` appelait `continuite` sans import ; la branche
    `ANCIEN_PROPRIETAIRE` n'étant couverte par aucun test existant, le défaut
    serait apparu en production après la première rotation.
    """
    import pathlib

    racine = pathlib.Path(__file__).resolve().parent.parent / "sentinelle"
    manquants = []
    for chemin in racine.rglob("*.py"):
        texte = chemin.read_text(encoding="utf-8")
        if "continuite." not in texte:
            continue
        if "import continuite_discord as continuite" not in texte:
            manquants.append(str(chemin.relative_to(racine)))
    assert manquants == []


def test_lien_message_exige_les_trois_identifiants():
    assert cont.lien_message(1, 2, 3) == "https://discord.com/channels/1/2/3"
    assert cont.lien_message(1, None, 3) is None
    assert cont.lien_message(None, 2, 3) is None


def test_qualifier_echec_ne_verifie_l_existence_que_sur_un_404(monkeypatch):
    appels = []

    async def _existe(*args, **kwargs):
        appels.append(1)
        return True

    monkeypatch.setattr(cont, "message_existe", _existe)

    assert asyncio.run(cont.qualifier_echec(
        "42", "https://x", statut=403, code=None,
    )) == cont.PERMISSION
    assert asyncio.run(cont.qualifier_echec(
        "42", "https://x", statut=404, code=10015,
    )) == cont.PERMISSION
    assert appels == [], "aucune vérification inutile sur 403/10015"

    assert asyncio.run(cont.qualifier_echec(
        "42", "https://x", statut=404, code=10008,
    )) == cont.ANCIEN_PROPRIETAIRE
    assert appels == [1]


# ── Gardes de livraison et rotation ───────────────────────────────

def test_la_garde_incertaine_survit_a_la_rotation_du_webhook(monkeypatch):
    """Remplacer l'URL ne doit pas rouvrir la porte à un rejeu (G02-B3).

    La réservation technique reste propre à chaque webhook (deux envois
    concurrents ne se mélangent pas), mais l'incertitude est aussi gravée
    sous une clé LOGIQUE : la rotation ne la perd pas.
    """
    a = "https://discord.com/api/webhooks/111/aaa"
    b = "https://discord.com/api/webhooks/222/bbb"
    technique_a = ds.empreinte_livraison("apod", "apod:20261201", webhook_url=a)
    technique_b = ds.empreinte_livraison("apod", "apod:20261201", webhook_url=b)
    logique_a = ds.empreinte_livraison_logique("apod", "apod:20261201")
    logique_b = ds.empreinte_livraison_logique("apod", "apod:20261201")
    assert technique_a != technique_b
    assert logique_a == logique_b

    autorise, _, jeton = ds._reserver_livraison(technique_a, logique=logique_a)
    assert autorise
    ds._finaliser_livraison(
        technique_a, "incertaine", jeton=jeton, logique=logique_a
    )

    autorise, raison, _ = ds._reserver_livraison(
        technique_b, logique=logique_b
    )
    assert (autorise, raison) == (False, "incertaine")


def test_une_attente_429_reste_propre_a_l_ancien_webhook(monkeypatch):
    """Une limitation HTTP ne se transfère pas au nouveau token."""
    instant = [1000.0]
    monkeypatch.setattr(ds, "_horloge", lambda: instant[0])
    monkeypatch.setattr(ds, "_instant_mural", lambda: 1_700_000_000.0 + instant[0])
    a = "https://discord.com/api/webhooks/111/aaa"
    b = "https://discord.com/api/webhooks/222/bbb"
    ds._programmer_attente(a, 600)
    assert ds._attente_restante(a) > 0
    assert ds._attente_restante(b) == 0


# ── Suppression : un 404 n'est un succès que s'il est prouvé ─────

class _Reponse:
    def __init__(self, statut: int, corps: dict | None = None):
        self.status = statut
        self._corps = corps

    async def text(self):
        return json.dumps(self._corps or {})

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class _Session:
    def __init__(self, *args, **kwargs):
        self.statut = 404
        self.corps = {"code": 10008, "message": "Unknown Message"}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    def delete(self, *args, **kwargs):
        return _Reponse(self.statut, self.corps)


def test_suppression_404_sur_message_existant_ne_detruit_pas_la_trace(monkeypatch):
    """Le message appartient à l'ancien webhook : il est TOUJOURS en ligne."""
    monkeypatch.setattr(ds.aiohttp, "ClientSession", _Session)
    monkeypatch.setattr(
        ds.config, "get_webhook",
        lambda categorie: "https://discord.com/api/webhooks/111/aaa",
    )
    monkeypatch.setattr(cont, "message_existe", _coro(True))
    diag: dict = {}

    assert asyncio.run(
        DiscordSender().delete_embed("missions", "42", diagnostic=diag)
    ) is False
    assert diag["etat"] == cont.ANCIEN_PROPRIETAIRE
    assert diag["statut"] == 404


def test_suppression_404_sur_message_absent_reste_idempotente(monkeypatch):
    """Suppression déjà faite : le retrait reste un succès, comme avant."""
    monkeypatch.setattr(ds.aiohttp, "ClientSession", _Session)
    monkeypatch.setattr(
        ds.config, "get_webhook",
        lambda categorie: "https://discord.com/api/webhooks/111/aaa",
    )
    monkeypatch.setattr(cont, "message_existe", _coro(False))
    diag: dict = {}

    assert asyncio.run(
        DiscordSender().delete_embed("missions", "42", diagnostic=diag)
    ) is True
    assert diag["etat"] == cont.ABSENT


def test_suppression_404_sans_preuve_d_existence_echoue(monkeypatch):
    """Vérification impossible : ne jamais effacer la trace par supposition."""
    monkeypatch.setattr(ds.aiohttp, "ClientSession", _Session)
    monkeypatch.setattr(
        ds.config, "get_webhook",
        lambda categorie: "https://discord.com/api/webhooks/111/aaa",
    )
    monkeypatch.setattr(cont, "message_existe", _coro(None))
    diag: dict = {}

    assert asyncio.run(
        DiscordSender().delete_embed("missions", "42", diagnostic=diag)
    ) is False
    assert diag["etat"] == cont.INDETERMINE
