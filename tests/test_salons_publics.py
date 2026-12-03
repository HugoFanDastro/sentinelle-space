"""Provisionnement idempotent des salons communautaires (mission 15/11)."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

from sentinelle.core import database as db
from sentinelle.core import salons_publics
from sentinelle.core.config import config
from sentinelle.core.roles_publics import ROLE_ADMIN, ROLE_MEMBRE, ROLE_REGLES


class _Role(SimpleNamespace):
    # `overwrites` est un dict indexé par rôle : il faut des objets hashables.
    __hash__ = object.__hash__


class _Salon:
    def __init__(self, identifiant: int, nom: str, position: int = 0):
        self.id = identifiant
        self.name = nom
        self.position = position
        self.type = discord.ChannelType.text
        self.overwrites = {}
        self.edit = AsyncMock()


def _guilde(existants=None):
    everyone = _Role(name="@everyone")
    admin = _Role(name=ROLE_ADMIN)
    bot = _Role(name="Sentinelle", bot=True)
    salons = list(existants or [])
    par_id = {salon.id: salon for salon in salons}

    async def _creer(**kwargs):
        salon = _Salon(1000 + len(salons), kwargs["name"], len(salons))
        salons.append(salon)
        par_id[salon.id] = salon
        return salon

    guilde = SimpleNamespace(
        id=999,
        roles=[admin],
        me=bot,
        default_role=everyone,
        text_channels=salons,
        create_text_channel=AsyncMock(side_effect=_creer),
        get_channel=lambda identifiant: par_id.get(int(identifiant)),
    )
    return guilde, everyone, admin, bot


@pytest.fixture(autouse=True)
def _config_isolee(monkeypatch):
    monkeypatch.setattr(config, "PUBLIC_GUILD_ID", 999)
    for attribut in (
        "SALON_NIVEAUX", "SALON_ABONNEMENTS", "SALON_REGLES",
        "SALON_SUGGESTIONS", "SALON_BIENVENUE",
        "SALON_SONDAGES", "SALON_VOCAL",
    ):
        monkeypatch.setattr(config, attribut, 0)
    monkeypatch.setattr(config, "SALONS_PUBLICS_IDS", {}, raising=False)


def test_cree_tous_les_salons_manquants_avec_permissions():
    guilde, everyone, admin, bot = _guilde()
    client = SimpleNamespace(get_guild=lambda _: guilde)

    resultat = asyncio.run(salons_publics.installer(client))

    assert resultat["erreurs"] == {}
    assert resultat["crees"] == 16
    assert len(guilde.text_channels) == 16
    assert set(resultat["salons"]) == {
        "niveaux", "roles", "rules", "suggestions", "bienvenue",
        "lancements", "eclipses", "meteores", "cometes", "missions",
        "apod", "anecdotes", "recap", "alertes", "detections", "logs",
    }
    assert config.SALON_NIVEAUX == int(resultat["salons"]["niveaux"]["id"])
    assert config.SALON_ABONNEMENTS == int(resultat["salons"]["roles"]["id"])
    assert config.SALON_REGLES == int(resultat["salons"]["rules"]["id"])
    assert config.SALON_SUGGESTIONS == int(
        resultat["salons"]["suggestions"]["id"]
    )
    assert config.SALON_BIENVENUE == int(
        resultat["salons"]["bienvenue"]["id"]
    )
    assert config.SALONS_PUBLICS_IDS["lancements"] == resultat["salons"]["lancements"]["id"]

    appels = guilde.create_text_channel.await_args_list
    par_nom = {appel.kwargs["name"]: appel.kwargs for appel in appels}
    niveaux = par_nom["🏅-niveaux"]["overwrites"]
    assert niveaux[everyone].view_channel is True
    assert niveaux[everyone].send_messages is False
    assert niveaux[admin].send_messages is True
    assert niveaux[bot].send_messages is True

    logs = par_nom["🧾-logs"]["overwrites"]
    assert logs[everyone].view_channel is False
    assert logs[admin].view_channel is True
    assert logs[bot].view_channel is True


def test_reutilise_les_salons_existants_et_ne_cree_aucun_doublon():
    noms = {
        "niveaux": "🏅-niveaux",
        "roles": "🎭-roles",
        "rules": "📜-rules",
        "suggestions": "💡-suggestions-retours",
        "bienvenue": "🛬-landing-pad",
        "lancements": "🚀-lancements",
        "eclipses": "🌒-eclipses",
        "meteores": "🌠-météores",
        "cometes": "☄️-cometes",
        "missions": "🛰️-missions",
        "apod": "🖼️-apod",
        "anecdotes": "✨-anecdotes",
        "recap": "🗞️-recaps",
        "alertes": "🚨-alertes",
        "detections": "🪨-detections",
        "logs": "🧾-logs",
    }
    existants = [
        _Salon(index + 10, nom, index) for index, nom in enumerate(noms.values())
    ]
    guilde, _, _, _ = _guilde(existants)
    client = SimpleNamespace(get_guild=lambda _: guilde)

    premier = asyncio.run(salons_publics.installer(client))
    second = asyncio.run(salons_publics.installer(client))

    guilde.create_text_channel.assert_not_awaited()
    assert premier["crees"] == 0
    assert second["crees"] == 0
    assert len(guilde.text_channels) == 16
    assert config.SALON_NIVEAUX == 10
    assert config.SALON_REGLES == 12
    assert db.charger_state("salons_publics")["donnees_etat"]["salons"]["niveaux"]["id"] == "10"


def test_verrouille_sondages_et_vocal_apres_acceptation(monkeypatch):
    """17/11/2026 : les deux salons créés par l'utilisateur ne doivent
    apparaître qu'aux membres validés. Le verrou retire « Voir » à
    @everyone, le rend aux rôles d'acceptation, et bloque aussi la
    connexion au vocal."""
    everyone = _Role(name="@everyone")
    admin = _Role(name=ROLE_ADMIN)
    bot = _Role(name="Sentinelle", bot=True)
    membre = _Role(name=ROLE_MEMBRE)
    regles = _Role(name=ROLE_REGLES)
    sondages = _Salon(501, "sondages")
    vocal = _Salon(502, "Pour-parler")
    vocal.type = discord.ChannelType.voice
    sondages.overwrites = {
        everyone: discord.PermissionOverwrite(
            view_channel=True, send_messages=True, add_reactions=True
        )
    }
    vocal.overwrites = {
        everyone: discord.PermissionOverwrite(view_channel=True, connect=True)
    }
    guilde = SimpleNamespace(
        default_role=everyone,
        roles=[admin, bot, membre, regles],
        get_channel=lambda i: {501: sondages, 502: vocal}.get(int(i)),
    )
    client = SimpleNamespace(get_guild=lambda _: guilde)
    monkeypatch.setattr(config, "PUBLIC_GUILD_ID", 999)
    monkeypatch.setattr(config, "SALON_SONDAGES", 501)
    monkeypatch.setattr(config, "SALON_VOCAL", 502)

    resultat = asyncio.run(salons_publics.installer_acces_apres_regles(client))

    assert resultat["erreurs"] == {}
    assert resultat["salons"]["sondages"]["vocal"] is False
    assert resultat["salons"]["vocal"]["vocal"] is True
    surcharges_sondages = sondages.edit.await_args.kwargs["overwrites"]
    assert surcharges_sondages[everyone].view_channel is False
    assert surcharges_sondages[membre].view_channel is True
    assert surcharges_sondages[regles].view_channel is True
    assert surcharges_sondages[everyone].send_messages is True
    surcharges_vocal = vocal.edit.await_args.kwargs["overwrites"]
    assert surcharges_vocal[everyone].view_channel is False
    assert surcharges_vocal[everyone].connect is False
    assert surcharges_vocal[membre].view_channel is True
    assert surcharges_vocal[membre].connect is True
    assert surcharges_vocal[regles].connect is True
    sondages.edit.assert_awaited_once()
    vocal.edit.assert_awaited_once()


def test_id_configure_prioritaire_sur_le_nom(monkeypatch):
    choisi = _Salon(77, "un-nom-historique", 0)
    autre = _Salon(78, "🏅-niveaux", 1)
    guilde, _, _, _ = _guilde([choisi, autre])
    monkeypatch.setattr(config, "SALON_NIVEAUX", 77)
    client = SimpleNamespace(get_guild=lambda _: guilde)

    resultat = asyncio.run(salons_publics.installer(client))

    assert resultat["salons"]["niveaux"]["id"] == "77"
    assert resultat["salons"]["niveaux"]["source"] == "id"


def test_un_salon_impossible_est_signale_sans_bloquer_les_autres():
    guilde, _, _, _ = _guilde()

    async def _creer(**kwargs):
        if kwargs["name"] == "🏅-niveaux":
            raise discord.Forbidden(
                SimpleNamespace(status=403, reason="Forbidden"),
                "Missing Permissions",
            )
        salon = _Salon(2000 + len(guilde.text_channels), kwargs["name"])
        guilde.text_channels.append(salon)
        return salon

    guilde.create_text_channel = AsyncMock(side_effect=_creer)
    client = SimpleNamespace(get_guild=lambda _: guilde)

    resultat = asyncio.run(salons_publics.installer(client))

    assert resultat["erreurs"]["niveaux"].startswith("salon #niveaux NON créé")
    assert config.SALON_NIVEAUX == 0
    assert len(resultat["salons"]) == 15
    assert len(guilde.text_channels) == 15
    etat = db.charger_state("salons_publics")["donnees_etat"]
    assert "niveaux" in etat["erreurs"]