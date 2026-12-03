"""P07 — erreurs réseau et HTTP du sender webhook, sans Discord réel."""

import asyncio
import json
from datetime import datetime, timezone
from unittest.mock import patch

import aiohttp
import pytest

from sentinelle.core import database as db
from sentinelle.core import discord_sender as ds
from sentinelle.core import sante_webhooks as sw
from sentinelle.core import superviseur as sup
from sentinelle.core.discord_sender import DiscordSender

URL = "https://discord.com/api/webhooks/12345/faux"


@pytest.fixture(autouse=True)
def _etat_webhooks_propre(monkeypatch):
    sw.reinitialiser()
    ds._reinitialiser_garde_fous()
    monkeypatch.setattr(ds.config, "get_webhook", lambda categorie: URL)
    monkeypatch.setattr(ds.config, "est_webhook_prive", lambda url: False)
    yield
    sw.reinitialiser()
    ds._reinitialiser_garde_fous()


class _Reponse:
    def __init__(self, status: int, payload=None):
        self.status = status
        self._payload = payload or {}

    async def text(self):
        return "erreur de test"

    async def json(self):
        return self._payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class _Session:
    status = 503

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    def post(self, *args, **kwargs):
        return _Reponse(self.status)


class _SessionTimeout(_Session):
    def post(self, *args, **kwargs):
        raise asyncio.TimeoutError()


class _SessionReseau(_Session):
    def post(self, *args, **kwargs):
        raise aiohttp.ClientError("réseau coupé")


class _SessionSucces(_Session):
    status = 200

    def post(self, *args, **kwargs):
        return _Reponse(200, {"id": "42"})


class _SessionSuppressionTimeout(_Session):
    def delete(self, *args, **kwargs):
        raise asyncio.TimeoutError()


class _SessionEditionTimeout(_Session):
    def patch(self, *args, **kwargs):
        raise asyncio.TimeoutError()


class _Session401(_Session):
    status = 401


class _SessionRetryLong(_Session):
    appels = 0

    def post(self, *args, **kwargs):
        type(self).appels += 1
        return _Reponse(429, {"retry_after": 3600})


class _Session200Illisible(_Session):
    def post(self, *args, **kwargs):
        reponse = _Reponse(200)

        async def _json_ko():
            raise ValueError("corps non JSON")

        reponse.json = _json_ko
        return reponse


def test_un_503_repete_devient_durable_sans_etre_rejoue(monkeypatch):
    monkeypatch.setattr(ds.aiohttp, "ClientSession", _Session)
    sender = DiscordSender()

    # Des messages distincts (comme trois alertes différentes) permettent
    # d'atteindre le seuil ; le rejeu du MÊME message est couvert plus bas.
    for i in range(3):
        assert asyncio.run(
            sender.send_embed("test_reseau", {"title": f"test {i}"})
        ) is None

    info = sw.etat("prive:test_reseau")
    assert info["echecs"] == 3
    assert info["durable"] is True
    assert info["statut"] == 503


def test_timeout_est_compte_sans_exception(monkeypatch):
    monkeypatch.setattr(ds.aiohttp, "ClientSession", _SessionTimeout)
    sender = DiscordSender()

    assert asyncio.run(
        sender.send_embed("test_timeout", {"title": "test"})
    ) is None
    assert sw.etat("prive:test_timeout")["echecs"] == 1


def test_erreur_reseau_est_comptee_sans_exception(monkeypatch):
    monkeypatch.setattr(ds.aiohttp, "ClientSession", _SessionReseau)
    sender = DiscordSender()

    assert asyncio.run(
        sender.send_embed("test_reseau_ko", {"title": "test"})
    ) is None
    assert sw.etat("prive:test_reseau_ko")["echecs"] == 1


def test_un_succes_remet_le_compteur_a_zero(monkeypatch):
    monkeypatch.setattr(ds.aiohttp, "ClientSession", _SessionSucces)
    sender = DiscordSender()
    diagnostic = {}

    assert asyncio.run(
        sender.send_embed("test_succes", {"title": "test"}, diagnostic=diagnostic)
    ) == "42"
    assert sw.etat("prive:test_succes")["echecs"] == 0
    assert diagnostic == {"livraison": "confirmee", "statut": 200}


def test_401_immediat_marque_l_alerte_sans_doublon_du_superviseur(monkeypatch):
    """Le signal 401 historique et l'alerte de santé ne se doublonnent pas."""
    monkeypatch.setattr(ds.aiohttp, "ClientSession", _Session401)
    monkeypatch.setattr(ds, "send_error_to_discord", lambda *a, **k: True)
    sender = DiscordSender()

    assert asyncio.run(
        sender.send_embed("test_401", {"title": "test"})
    ) is None
    destination = "prive:test_401"
    assert sw.etat(destination)["durable"] is True
    assert sw.etat(destination)["alerte_envoyee"] is True

    with patch.object(sup, "_envoyer_log") as mock_log:
        assert sup.verifier_webhooks(datetime.now(timezone.utc)) == []
    mock_log.assert_not_called()


def test_multipart_expose_le_meme_diagnostic(monkeypatch):
    monkeypatch.setattr(ds.aiohttp, "ClientSession", _SessionSucces)
    sender = DiscordSender()
    diagnostic = {}

    assert asyncio.run(
        sender.send_embed_with_file(
            "test_image", {"title": "test"}, b"png", diagnostic=diagnostic
        )
    ) == "42"
    assert diagnostic == {"livraison": "confirmee", "statut": 200}


def test_timeout_distingue_une_livraison_incertaine(monkeypatch):
    monkeypatch.setattr(ds.aiohttp, "ClientSession", _SessionTimeout)
    sender = DiscordSender()
    diagnostic = {}

    assert asyncio.run(
        sender.send_embed("test_incertain", {"title": "test"}, diagnostic=diagnostic)
    ) is None
    assert diagnostic["livraison"] == "incertaine"


def test_503_est_ambigu_et_non_un_echec_certain(monkeypatch):
    """Un 5xx ne prouve pas que Discord n'a pas créé le message."""
    monkeypatch.setattr(ds.aiohttp, "ClientSession", _Session)
    sender = DiscordSender()
    diagnostic = {}

    assert asyncio.run(
        sender.send_embed("test_certain", {"title": "test"}, diagnostic=diagnostic)
    ) is None
    assert diagnostic == {"livraison": "incertaine", "statut": 503}


def test_retry_after_tres_long_est_abandonne_sans_attente(monkeypatch):
    """Un Retry-After d'une heure ne doit pas immobiliser le scheduler.

    On ne retente pas avant l'échéance : on abandonne ce cycle, le cron
    naturel reprendra plus tard. Aucun `sleep(3600)` ne doit être exécuté.
    """
    _SessionRetryLong.appels = 0
    monkeypatch.setattr(ds.aiohttp, "ClientSession", _SessionRetryLong)
    monkeypatch.setattr(ds.asyncio, "sleep", _boom_sleep)
    sender = DiscordSender()
    diagnostic = {}

    assert asyncio.run(
        sender.send_embed("test_429_long", {"title": "test"}, diagnostic=diagnostic)
    ) is None
    assert _SessionRetryLong.appels == 1
    assert diagnostic["livraison"] == "echouee"
    assert sw.etat("prive:test_429_long")["statut"] == 429


def _boom_sleep(*args, **kwargs):
    raise AssertionError("aucun sleep ne doit être exécuté pour un Retry-After long")


def test_rejeu_immediat_d_un_timeout_est_bloque_sans_reseau(monkeypatch):
    class _TimeoutCompteur(_SessionTimeout):
        appels = 0

        def post(self, *args, **kwargs):
            type(self).appels += 1
            raise asyncio.TimeoutError()

    _TimeoutCompteur.appels = 0
    monkeypatch.setattr(ds.aiohttp, "ClientSession", _TimeoutCompteur)
    sender = DiscordSender()

    assert asyncio.run(
        sender.send_embed("test_rejeu", {"title": "même alerte"})
    ) is None
    assert asyncio.run(
        sender.send_embed("test_rejeu", {"title": "même alerte"})
    ) is None
    assert _TimeoutCompteur.appels == 1


def test_le_rejeu_incertain_redevient_possible_apres_le_delai(monkeypatch):
    class _TimeoutCompteur(_SessionTimeout):
        appels = 0

        def post(self, *args, **kwargs):
            type(self).appels += 1
            raise asyncio.TimeoutError()

    _TimeoutCompteur.appels = 0
    monkeypatch.setattr(ds.aiohttp, "ClientSession", _TimeoutCompteur)
    instant = [1000.0]
    monkeypatch.setattr(ds, "_horloge", lambda: instant[0])
    sender = DiscordSender()

    assert asyncio.run(
        sender.send_embed("test_rejeu_delai", {"title": "même alerte"})
    ) is None
    instant[0] += ds.RETRY_INCERTAIN_S + 1
    assert asyncio.run(
        sender.send_embed("test_rejeu_delai", {"title": "même alerte"})
    ) is None
    assert _TimeoutCompteur.appels == 2


def test_un_5xx_ambigu_bloque_le_rejeu_immediat(monkeypatch):
    class _503Compteur(_Session):
        appels = 0

        def post(self, *args, **kwargs):
            type(self).appels += 1
            return _Reponse(503)

    _503Compteur.appels = 0
    monkeypatch.setattr(ds.aiohttp, "ClientSession", _503Compteur)
    sender = DiscordSender()

    assert asyncio.run(
        sender.send_embed("test_503_rejeu", {"title": "même alerte"})
    ) is None
    assert asyncio.run(
        sender.send_embed("test_503_rejeu", {"title": "même alerte"})
    ) is None
    assert _503Compteur.appels == 1


def test_200_illisible_est_incertain_sans_renvoi(monkeypatch):
    monkeypatch.setattr(ds.aiohttp, "ClientSession", _Session200Illisible)
    sender = DiscordSender()
    diagnostic = {}

    assert asyncio.run(
        sender.send_embed("test_200_flou", {"title": "test"}, diagnostic=diagnostic)
    ) is None
    assert diagnostic["livraison"] == "incertaine"
    assert sw.etat("prive:test_200_flou")["echecs"] == 1


def test_retry_after_long_est_respecte_au_cycle_suivant(monkeypatch):
    """Le second appel, même depuis une autre catégorie, ne part pas."""
    _SessionRetryLong.appels = 0
    monkeypatch.setattr(ds.aiohttp, "ClientSession", _SessionRetryLong)
    instant = [2000.0]
    monkeypatch.setattr(ds, "_horloge", lambda: instant[0])
    sender = DiscordSender()

    assert asyncio.run(
        sender.send_embed("test_429_cycle", {"title": "alerte A"})
    ) is None
    assert asyncio.run(
        sender.send_embed("test_429_autre_module", {"title": "alerte B"})
    ) is None
    assert _SessionRetryLong.appels == 1

    instant[0] += 3601
    assert asyncio.run(
        sender.send_embed("test_429_cycle", {"title": "alerte A"})
    ) is None
    assert _SessionRetryLong.appels == 2


def test_retry_after_global_bloque_les_autres_destinations(monkeypatch):
    class _Global429(_Session):
        appels = 0

        def post(self, *args, **kwargs):
            type(self).appels += 1
            return _Reponse(429, {"retry_after": 3600, "global": True})

    _Global429.appels = 0
    monkeypatch.setattr(ds.aiohttp, "ClientSession", _Global429)
    autre = "https://discord.com/api/webhooks/999/autre"
    monkeypatch.setattr(
        ds.config, "get_webhook",
        lambda categorie: autre if categorie == "test_global_autre" else URL,
    )
    sender = DiscordSender()

    assert asyncio.run(
        sender.send_embed("test_global", {"title": "alerte globale"})
    ) is None
    assert asyncio.run(
        sender.send_embed("test_global_autre", {"title": "autre alerte"})
    ) is None
    assert _Global429.appels == 1


def test_timeout_de_suppression_ne_leve_pas(monkeypatch):
    monkeypatch.setattr(ds.aiohttp, "ClientSession", _SessionSuppressionTimeout)
    sender = DiscordSender()

    assert asyncio.run(sender.delete_embed("test", "42")) is False


def test_timeout_d_edition_ne_leve_pas(monkeypatch):
    monkeypatch.setattr(ds.aiohttp, "ClientSession", _SessionEditionTimeout)
    sender = DiscordSender()

    assert asyncio.run(
        sender.edit_embed("test", "42", {"title": "test"})
    ) is False


# ── Identité de rejeu stable (P08 final) ─────────────────────────

def test_une_variation_de_contenu_ne_rejoue_pas_une_publication_incertaine(
    monkeypatch,
):
    """La clé métier prime sur le texte : une correction ne rouvre pas la porte.

    Le superviseur a demandé une identité de rejeu stable : le titre et la
    description peuvent changer entre deux cycles (correction scientifique)
    sans transformer la MÊME publication en une nouvelle alerte.
    """
    class _TimeoutCompteur(_SessionTimeout):
        appels = 0

        def post(self, *args, **kwargs):
            type(self).appels += 1
            raise asyncio.TimeoutError()

    _TimeoutCompteur.appels = 0
    monkeypatch.setattr(ds.aiohttp, "ClientSession", _TimeoutCompteur)
    sender = DiscordSender()

    assert asyncio.run(
        sender.send_embed(
            "test_identite",
            {"title": "Alerte v1", "description": "distance 10 km"},
            identite_rejeu="evenement:42:J-1",
        )
    ) is None
    assert asyncio.run(
        sender.send_embed(
            "test_identite",
            {"title": "Alerte corrigée", "description": "distance 12 km"},
            identite_rejeu="evenement:42:J-1",
        )
    ) is None
    assert _TimeoutCompteur.appels == 1


def test_deux_paliers_du_meme_evenement_ne_se_bloquent_pas(monkeypatch):
    class _TimeoutCompteur(_SessionTimeout):
        appels = 0

        def post(self, *args, **kwargs):
            type(self).appels += 1
            raise asyncio.TimeoutError()

    _TimeoutCompteur.appels = 0
    monkeypatch.setattr(ds.aiohttp, "ClientSession", _TimeoutCompteur)
    sender = DiscordSender()
    payload = {"title": "Même texte", "description": "même fiche"}

    assert asyncio.run(
        sender.send_embed(
            "test_paliers", payload, identite_rejeu="evenement:7:J-1"
        )
    ) is None
    assert asyncio.run(
        sender.send_embed(
            "test_paliers", payload, identite_rejeu="evenement:7:J-7"
        )
    ) is None
    assert _TimeoutCompteur.appels == 2


def test_prive_et_public_ne_partagent_pas_l_incertitude(monkeypatch):
    class _TimeoutCompteur(_SessionTimeout):
        appels = 0

        def post(self, *args, **kwargs):
            type(self).appels += 1
            raise asyncio.TimeoutError()

    _TimeoutCompteur.appels = 0
    monkeypatch.setattr(ds.aiohttp, "ClientSession", _TimeoutCompteur)
    public = "https://discord.com/api/webhooks/67890/public"
    sender = DiscordSender()
    payload = {"title": "Même alerte"}

    assert asyncio.run(
        sender.send_embed("test_public", payload, identite_rejeu="evt:1:J-1")
    ) is None
    assert asyncio.run(
        sender.send_embed(
            "test_public",
            payload,
            webhook_url_override=public,
            public=True,
            identite_rejeu="evt:1:J-1",
        )
    ) is None
    assert _TimeoutCompteur.appels == 2


def test_deux_destinations_reelles_ne_partagent_pas_l_incertitude(monkeypatch):
    class _TimeoutCompteur(_SessionTimeout):
        appels = 0

        def post(self, *args, **kwargs):
            type(self).appels += 1
            raise asyncio.TimeoutError()

    _TimeoutCompteur.appels = 0
    monkeypatch.setattr(ds.aiohttp, "ClientSession", _TimeoutCompteur)
    autre = "https://discord.com/api/webhooks/999/autre"
    sender = DiscordSender()
    payload = {"title": "Même alerte"}

    assert asyncio.run(
        sender.send_embed("test_destinations", payload, identite_rejeu="evt:9:J-1")
    ) is None
    assert asyncio.run(
        sender.send_embed(
            "test_destinations",
            payload,
            webhook_url_override=autre,
            identite_rejeu="evt:9:J-1",
        )
    ) is None
    assert _TimeoutCompteur.appels == 2


def test_la_reservation_est_renouvelee_pendant_un_envoi_multi_tentatives(
    monkeypatch,
):
    """Une séquence 429 + attentes peut dépasser 60 s sans perdre la place."""
    class _429PuisSucces(_Session):
        appels = 0

        def post(self, *args, **kwargs):
            type(self).appels += 1
            if type(self).appels < 3:
                return _Reponse(429, {"retry_after": 40})
            return _Reponse(200, {"id": "77"})

    _429PuisSucces.appels = 0
    monkeypatch.setattr(ds.aiohttp, "ClientSession", _429PuisSucces)
    instant = [1000.0]
    monkeypatch.setattr(ds, "_horloge", lambda: instant[0])
    empreinte = ds.empreinte_livraison(
        "test_renouvellement", "evt:1:J-1", webhook_url=URL
    )

    async def _attente_surveillee(secondes):
        instant[0] += secondes
        autorise, raison, _ = ds._reserver_livraison(empreinte)
        assert (autorise, raison) == (False, "en_cours"), (
            "la réservation a expiré pendant l'envoi en cours"
        )

    monkeypatch.setattr(ds.asyncio, "sleep", _attente_surveillee)
    sender = DiscordSender()

    assert asyncio.run(
        sender.send_embed(
            "test_renouvellement",
            {"title": "alerte"},
            identite_rejeu="evt:1:J-1",
        )
    ) == "77"
    assert _429PuisSucces.appels == 3


def test_la_reservation_est_liberee_apres_succes_echec_et_exception(
    monkeypatch,
):
    monkeypatch.setattr(ds.aiohttp, "ClientSession", _SessionSucces)
    sender = DiscordSender()
    assert asyncio.run(
        sender.send_embed("test_liberation", {"title": "ok"})
    ) == "42"
    assert ds._ENVOIS_EN_COURS == {}

    monkeypatch.setattr(ds.aiohttp, "ClientSession", _Session401)
    monkeypatch.setattr(ds, "send_error_to_discord", lambda *a, **k: True)
    assert asyncio.run(
        sender.send_embed("test_liberation_401", {"title": "refus"})
    ) is None
    assert ds._ENVOIS_EN_COURS == {}

    class _SessionBoom(_Session):
        def post(self, *args, **kwargs):
            raise RuntimeError("panne inattendue")

    monkeypatch.setattr(ds.aiohttp, "ClientSession", _SessionBoom)
    with pytest.raises(RuntimeError):
        asyncio.run(sender.send_embed("test_liberation_boom", {"title": "boom"}))
    assert ds._ENVOIS_EN_COURS == {}
    # Une exception non classée laisse la livraison incertaine sous DEUX
    # clés : l'empreinte technique (URL) et l'empreinte logique, qui
    # survit à une rotation de webhook (G02-B3).
    assert len(ds._LIVRAISONS_INCERTAINES) == 2


def test_une_reservation_perimee_ne_peut_pas_effacer_celle_d_un_autre():
    autorise, _, premier = ds._reserver_livraison("empreinte-jeton", 1000.0)
    assert autorise and premier
    autorise, _, second = ds._reserver_livraison(
        "empreinte-jeton", 1000.0 + ds.RESERVATION_S + 1
    )
    assert autorise and second != premier

    ds._finaliser_livraison("empreinte-jeton", "confirmee", 2000.0, premier)
    assert "empreinte-jeton" in ds._ENVOIS_EN_COURS
    ds._finaliser_livraison("empreinte-jeton", "confirmee", 2000.0, second)
    assert "empreinte-jeton" not in ds._ENVOIS_EN_COURS


# ── Persistance minimale dans source_state ───────────────────────

def test_les_echeances_survivent_a_un_redemarrage_simule(monkeypatch):
    instant = [5000.0]
    monkeypatch.setattr(ds, "_horloge", lambda: instant[0])
    monkeypatch.setattr(ds, "_instant_mural", lambda: 1_700_000_000.0 + instant[0])
    ds._programmer_attente(URL, 1800)
    empreinte = ds.empreinte_livraison(
        "test_redemarrage", "evt:7:J-1", webhook_url=URL
    )
    autorise, _, jeton = ds._reserver_livraison(empreinte)
    assert autorise
    ds._finaliser_livraison(empreinte, "incertaine", jeton=jeton)

    ds._oublier_memoire_gardes()   # redémarrage : mémoire vide
    ds._charger_gardes_persistees()

    assert ds._attente_restante(URL) > 1700
    autorise, raison, _ = ds._reserver_livraison(empreinte)
    assert (autorise, raison) == (False, "incertaine")


def test_les_etats_expires_sont_nettoyes_et_la_ligne_reste_bornee(monkeypatch):
    instant = [9000.0]
    monkeypatch.setattr(ds, "_horloge", lambda: instant[0])
    monkeypatch.setattr(ds, "_instant_mural", lambda: 1_700_000_000.0 + instant[0])
    autre = "https://discord.com/api/webhooks/999/autre"
    ds._programmer_attente(URL, 10)
    ds._programmer_attente(autre, 3600)

    instant[0] += 20
    ds._sauvegarder_gardes()
    donnees = db.charger_state(ds.PERSISTANCE_MODULE)["donnees_etat"]
    assert ds._cle_webhook(URL) not in donnees["attentes"]
    assert ds._cle_webhook(autre) in donnees["attentes"]

    with ds._VERROU_ATTENTE:
        for i in range(ds.PERSISTANCE_MAX_ENTREES + 10):
            ds._ATTENTES_WEBHOOK[f"cle{i:04d}"] = instant[0] + 600
    ds._sauvegarder_gardes()
    donnees = db.charger_state(ds.PERSISTANCE_MODULE)["donnees_etat"]
    assert len(donnees["attentes"]) == ds.PERSISTANCE_MAX_ENTREES


def test_la_persistance_ne_contient_aucune_url_de_webhook(monkeypatch):
    monkeypatch.setattr(ds, "_instant_mural", lambda: 1_700_000_000.0)
    ds._programmer_attente(URL, 600)
    donnees = db.charger_state(ds.PERSISTANCE_MODULE)["donnees_etat"]
    texte = json.dumps(donnees, ensure_ascii=False)
    assert URL not in texte
    assert "discord.com" not in texte
    assert ds._cle_webhook(URL) in texte


def test_une_erreur_sqlite_ne_casse_pas_l_envoi(monkeypatch):
    def _base_indisponible(*args, **kwargs):
        raise RuntimeError("base indisponible")

    monkeypatch.setattr(ds.db, "sauvegarder_state", _base_indisponible)
    monkeypatch.setattr(ds.aiohttp, "ClientSession", _SessionTimeout)
    sender = DiscordSender()

    assert asyncio.run(
        sender.send_embed("test_bdd_ko", {"title": "test"})
    ) is None
    # La protection mémoire reste active malgré l'échec de persistance.
    empreinte = ds._empreinte_message(
        "test_bdd_ko", {"embeds": [{"title": "test"}], "username": None},
        False, None, destination=ds._cle_webhook(URL),
    )
    assert empreinte in ds._LIVRAISONS_INCERTAINES
