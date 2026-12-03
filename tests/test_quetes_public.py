"""Panneau public des quêtes : génération, édition en place, reprise."""

import asyncio
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import discord
import pytest

from sentinelle.core import commandes as cmd
from sentinelle.core import database as db
from sentinelle.core import niveaux_public
from sentinelle.core import quetes
from sentinelle.core import quetes_public
from sentinelle.core.config import config
from sentinelle.core.roles_publics import ROLE_ADMIN


JOUR = "2026-11-15"
MESSAGE_ID = 1000000000000000005


class _Message:
    def __init__(self, identifiant: int, embeds=None):
        self.id = identifiant
        self.embeds = list(embeds or [])
        self.edit = AsyncMock(side_effect=self._editer)

    async def _editer(self, **kwargs):
        self.embeds = [kwargs["embed"]]
        return self


class _Salon:
    def __init__(self, messages=None, identifiant: int = 42):
        self.id = identifiant
        self.name = "niveaux"
        self.messages = list(messages or [])
        self.fetch_message = AsyncMock(side_effect=self._charger)
        self.send = AsyncMock(side_effect=self._envoyer)

    async def _charger(self, identifiant):
        for message in self.messages:
            if message.id == int(identifiant):
                return message
        raise discord.NotFound(
            SimpleNamespace(status=404, reason="Not Found"), "Unknown Message"
        )

    async def _envoyer(self, *, embed):
        message = _Message(9000 + len(self.messages), [embed])
        self.messages.append(message)
        return message

    async def history(self, limit=50):
        for message in self.messages[:limit]:
            yield message


class _Client:
    def __init__(self, salon):
        self._salon = salon
        self._guilde = SimpleNamespace(
            get_channel=lambda identifiant: (
                self._salon if int(identifiant) == self._salon.id else None
            )
        )

    def get_guild(self, identifiant):
        return self._guilde if int(identifiant) == 999 else None


@pytest.fixture(autouse=True)
def _config_publique(monkeypatch):
    monkeypatch.setattr(config, "PUBLIC_GUILD_ID", 999)
    monkeypatch.setattr(config, "SALON_NIVEAUX", 42)


def test_embed_public_suit_la_generation_de_quetes_et_la_rotation():
    etat = quetes.etat_quetes("0", jour=JOUR)
    embed = quetes.embed_panneau_public(etat)

    assert embed.title == quetes_public.TITRE_PANNEAU
    assert "Semaine 1" in embed.description
    assert "Novembre 2026" in embed.description
    assert "2026-W46" not in embed.description
    noms = {champ.name: champ.value for champ in embed.fields}
    assert len(noms) == 2
    for element in etat["quetes"]:
        quete = element["quete"]
        prefixe = "🗓️ Hebdo" if element["portee"] == "hebdo" else "📆 Mensuel"
        nom = f"{prefixe} · {quete['titre']}"
        assert nom in noms
        objectif = str(element["objectif"])
        assert quete["description"].replace(
            objectif, f"**{objectif}**", 1
        ) in noms[nom]
        assert f"🎁 **{quete['xp']} XP + {quete['eclats']} ✨**" in noms[nom]
        assert "hors plafond" in noms[nom]
        assert "Objectif :" not in noms[nom]

    suivant = quetes.embed_panneau_public(
        quetes.etat_quetes("0", jour="2026-11-16")
    )
    assert [champ.name for champ in embed.fields] != [
        champ.name for champ in suivant.fields
    ]
    assert "Semaine 1" in embed.description
    assert "Semaine 2" in suivant.description


def test_panneau_public_affiche_la_quete_choisie_au_basculement():
    """Le panneau ne doit pas recalculer la rotation quand un choix existe."""
    paris = ZoneInfo("Europe/Paris")
    avant = datetime(2026, 11, 14, 12, 0, tzinfo=paris)
    bascule = datetime(2026, 11, 16, 0, 5, tzinfo=paris)
    quetes.choisir(
        "hebdo", "hebdo_xp_120", choisie_par="Ada", maintenant=avant
    )
    quetes.verrouiller_echeances(maintenant=bascule)
    salon = _Salon([])
    client = _Client(salon)

    resultat = asyncio.run(
        quetes_public.rafraichir(client, jour="2026-11-16")
    )

    assert resultat["ok"] is True
    assert resultat["cree"] is True
    embed = salon.messages[0].embeds[0]
    assert any("Cap vers l'orbite" in champ.name for champ in embed.fields)
    assert "Sélection validée par l'équipe" in embed.footer.text
    assert "Esprit d'équipage" not in str(embed.to_dict())


def test_rafraichir_adopte_le_message_existant_puis_reste_idempotent():
    ancien = discord.Embed(
        title=quetes_public.TITRE_PANNEAU,
        description="Version figée semaine 46 / novembre 2026",
    )
    message = _Message(MESSAGE_ID, [ancien])
    salon = _Salon([message])
    client = _Client(salon)

    premier = asyncio.run(quetes_public.rafraichir(client, jour=JOUR))

    assert premier["ok"] is True
    assert premier["message_id"] == str(MESSAGE_ID)
    assert premier["cree"] is False
    assert premier["edite"] is True
    assert premier["source"] == "historique"
    message.edit.assert_awaited_once()
    salon.send.assert_not_awaited()
    etat_state = db.charger_state(quetes_public.ETAT_PANNEAU)["donnees_etat"]
    assert etat_state["message_id"] == str(MESSAGE_ID)
    assert etat_state["salon_id"] == "42"

    second = asyncio.run(quetes_public.rafraichir(client, jour=JOUR))

    assert second["ok"] is True
    assert second["message_id"] == str(MESSAGE_ID)
    assert second["cree"] is False
    assert second["edite"] is False
    assert second["source"] == "state"
    assert message.edit.await_count == 1
    salon.send.assert_not_awaited()
    assert len(salon.messages) == 1


def test_message_supprime_est_recree_proprement_avec_state():
    db.sauvegarder_state(
        module=quetes_public.ETAT_PANNEAU,
        donnees_etat={"message_id": "111", "salon_id": "42"},
    )
    salon = _Salon([])
    client = _Client(salon)

    resultat = asyncio.run(quetes_public.rafraichir(client, jour=JOUR))

    assert resultat["ok"] is True
    assert resultat["cree"] is True
    assert resultat["source"] == "cree"
    assert resultat["message_id"] != "111"
    salon.send.assert_awaited_once()
    etat_state = db.charger_state(quetes_public.ETAT_PANNEAU)["donnees_etat"]
    assert etat_state["message_id"] == resultat["message_id"]
    assert len(salon.messages) == 1


def test_message_supprime_pendant_edition_est_republic_proprement():
    ancien = discord.Embed(title=quetes_public.TITRE_PANNEAU, description="ancien")
    message = _Message(MESSAGE_ID, [ancien])
    message.edit = AsyncMock(
        side_effect=discord.NotFound(
            SimpleNamespace(status=404, reason="Not Found"), "Unknown Message"
        )
    )
    salon = _Salon([message])
    client = _Client(salon)

    resultat = asyncio.run(quetes_public.rafraichir(client, jour=JOUR))

    assert resultat["ok"] is True
    assert resultat["cree"] is True
    assert resultat["source"] == "recree"
    assert resultat["message_id"] != str(MESSAGE_ID)
    salon.send.assert_awaited_once()
    assert len(salon.messages) == 2


def test_annonce_publique_droppee_une_fois_avec_bonus_extreme(monkeypatch):
    """La nouvelle quête part dans #niveaux, sans mention, une seule fois."""
    envois = []
    monkeypatch.setattr(
        niveaux_public,
        "_publier_niveaux",
        lambda payload: envois.append(payload) or True,
    )
    lundi = datetime(2026, 11, 23, 0, 5, tzinfo=ZoneInfo("Europe/Paris"))

    premier = asyncio.run(
        quetes_public.annoncer_nouvelles_quetes(maintenant=lundi)
    )

    assert premier == {"ok": True, "publiees": 1}
    assert len(envois) == 1
    payload = envois[0]
    assert "Nouvelle quête hebdomadaire — Semaine 3" in payload["content"]
    assert "Bonus extrême de la semaine" in payload["content"]
    assert "Quart de veille prolongé" in payload["content"]
    assert payload["allowed_mentions"] == {"parse": []}
    assert payload["username"] == "🛰️ Sentinelle · quêtes"

    second = asyncio.run(
        quetes_public.annoncer_nouvelles_quetes(maintenant=lundi)
    )
    assert second["publiees"] == 0
    assert len(envois) == 1


def test_annonce_publique_refusee_est_retentee(monkeypatch):
    """Un webhook refusé ne marque pas la période : le lendemain réessaie."""
    reponses = [False, True]
    envois = []

    def _publier(payload):
        envois.append(payload)
        return reponses.pop(0)

    monkeypatch.setattr(niveaux_public, "_publier_niveaux", _publier)
    lundi = datetime(2026, 11, 23, 0, 5, tzinfo=ZoneInfo("Europe/Paris"))
    mardi = datetime(2026, 11, 24, 0, 5, tzinfo=ZoneInfo("Europe/Paris"))

    premier = asyncio.run(
        quetes_public.annoncer_nouvelles_quetes(maintenant=lundi)
    )
    assert premier["publiees"] == 0

    second = asyncio.run(
        quetes_public.annoncer_nouvelles_quetes(maintenant=mardi)
    )
    assert second["publiees"] == 1
    assert len(envois) == 2


def test_installer_rafraichit_au_boot_puis_planifie(monkeypatch):
    appels = []
    boucles = []
    generations = []

    async def _rafraichir(client, *, jour=None):
        appels.append((client, jour))
        return {"ok": True, "message_id": str(MESSAGE_ID)}

    def _demarrer(client):
        boucles.append(client)
        return True

    monkeypatch.setattr(quetes_public, "rafraichir", _rafraichir)
    monkeypatch.setattr(quetes_public, "demarrer_boucle", _demarrer)
    monkeypatch.setattr(
        quetes,
        "generer_catalogues_si_besoin",
        lambda **kwargs: generations.append(kwargs) or {},
    )
    monkeypatch.setattr(quetes, "preparer_rappels", lambda **kwargs: [])
    monkeypatch.setattr(quetes, "verrouiller_echeances", lambda **kwargs: [])
    monkeypatch.setattr(
        quetes_public,
        "annoncer_nouvelles_quetes",
        AsyncMock(return_value={"ok": True, "publiees": 0}),
    )

    resultat = asyncio.run(quetes_public.installer("client-test"))

    assert resultat["ok"] is True
    assert [appel[0] for appel in appels] == ["client-test"]
    assert boucles == ["client-test"]
    assert generations


def test_demarrer_boucle_ne_cree_pas_deux_boucles(monkeypatch):
    async def _scenario():
        monkeypatch.setattr(quetes_public, "_boucle", None)
        try:
            assert quetes_public.demarrer_boucle("client-test") is True
            assert quetes_public.demarrer_boucle("client-test") is False
            assert quetes_public._boucle.is_running()
        finally:
            boucle = quetes_public._boucle
            if boucle is not None:
                boucle.cancel()
            quetes_public._boucle = None

    asyncio.run(_scenario())


def test_commande_staff_rafraichit_et_repond_avec_l_id(monkeypatch):
    async def _rafraichir(client):
        assert client == "client-discord"
        return {
            "ok": True,
            "message_id": str(MESSAGE_ID),
            "cree": False,
            "edite": True,
            "semaine": "2026-W46",
            "mois": "2026-11",
            "source": "state",
        }

    interaction = SimpleNamespace(
        user=SimpleNamespace(
            id=987654321,
            roles=[SimpleNamespace(name=ROLE_ADMIN)],
            guild_permissions=SimpleNamespace(administrator=False),
        ),
        client="client-discord",
        response=SimpleNamespace(send_message=AsyncMock()),
    )
    monkeypatch.setattr(cmd.quetes_public, "rafraichir", _rafraichir)

    asyncio.run(cmd.cmd_quetes_staff_rafraichir(interaction))

    interaction.response.send_message.assert_awaited_once()
    message = interaction.response.send_message.await_args.args[0]
    assert str(MESSAGE_ID) in message
    assert "mis à jour en place" in message
    assert "Semaine 1" in message
    assert "Novembre 2026" in message
    assert "2026-W46" not in message
    assert "2026-11" not in message


def test_commande_quetes_affiche_la_meme_periode_lisible_et_la_meme_progression(
    monkeypatch,
):
    """`/quetes` doit suivre le panneau public sans changer les compteurs."""
    etat = {
        "jour": JOUR,
        "semaine": "2026-W46",
        "mois": "2026-11",
        "quetes": [
            {
                "portee": "hebdo",
                "periode": "2026-W46",
                "progression": 12,
                "objectif": 20,
                "complete": False,
                "recompensee": False,
                "quete": {
                    "id": "hebdo-vocal-20",
                    "titre": "Veille de nuit",
                    "description": "Gagne 20 XP en vocal cette semaine.",
                    "objectif": 20,
                    "xp": 20,
                    "eclats": 10,
                    "metric": "vocal",
                },
            },
            {
                "portee": "mensuel",
                "periode": "2026-11",
                "progression": 10,
                "objectif": 10,
                "complete": True,
                "recompensee": False,
                "quete": {
                    "id": "mensuel-daily-10",
                    "titre": "Série cosmique",
                    "description": "Réclame ton daily 10 jours ce mois-ci.",
                    "objectif": 10,
                    "xp": 60,
                    "eclats": 30,
                    "metric": "daily",
                },
            },
        ],
    }
    monkeypatch.setattr(cmd, "_environnement_interaction", lambda interaction: "test")
    monkeypatch.setattr(cmd, "_verifier_evenement_membre", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        cmd.quetes, "verifier_et_recompenser", lambda *args, **kwargs: []
    )
    monkeypatch.setattr(cmd.quetes, "etat_quetes", lambda *args, **kwargs: etat)
    cmd.reinitialiser_throttle()

    interaction = SimpleNamespace(
        user=SimpleNamespace(id=555, display_name="Ada"),
        channel_id=0,
        guild=None,
        client="client-discord",
        response=SimpleNamespace(send_message=AsyncMock()),
    )

    asyncio.run(cmd.cmd_quetes(interaction))

    embed = interaction.response.send_message.await_args.kwargs["embed"]
    assert "Semaine 1" in embed.description
    assert "Novembre 2026" in embed.description
    assert "2026-W46" not in embed.description
    assert "2026-11" not in embed.description
    champs = {champ.name: champ.value for champ in embed.fields}
    assert len(champs) == 2

    hebdo = champs["🗓️ Hebdo · Veille de nuit"]
    assert "Gagne **20** XP en vocal cette semaine." in hebdo
    assert "**12**/20" in hebdo
    assert "🎁 **20 XP + 10 ✨** · ⏳ En cours" in hebdo

    mensuel = champs["📆 Mensuel · Série cosmique"]
    assert "Réclame ton daily **10** jours ce mois-ci." in mensuel
    assert "**10**/10" in mensuel
    assert "🎁 **60 XP + 30 ✨** · 🎁 Récompense versée" in mensuel
    assert "2026-W46" not in str(embed.to_dict())
    assert "2026-11" not in str(embed.to_dict())