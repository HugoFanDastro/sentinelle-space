"""Message de sélection de saison dans #admin : boutons, choix, verrouillage.

Le message est unique et édité en place : publier deux fois ne doit pas
créer de doublon. Seul le rôle Admin peut choisir, et le clic met à jour
le MÊME message. Le verrouillage retire les boutons sans reposter.
"""

import asyncio
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

from sentinelle.core import database as db
from sentinelle.core import niveaux_public
from sentinelle.core import saisons
from sentinelle.core import saisons_public
from sentinelle.core import saisons_selection
from sentinelle.core import salons_staff
from sentinelle.core.config import config
from sentinelle.core.roles_publics import ROLE_ADMIN


def _active():
    fin = (date.today() + timedelta(days=5)).isoformat()
    return saisons.creer(
        "Saison active",
        date.today().isoformat(),
        fin,
        theme="La saison en cours",
        badge_nom="Badge actif",
        badge_emoji="🌌",
    )["saison"]


def _gemini():
    return [
        {
            "nom": "Les veilleurs",
            "theme": (
                "Une saison de veille et de coopération pour toute la "
                "station spatiale."
            ),
            "badge_nom": "Veilleur orbital",
            "badge_emoji": "🛰️",
            "multiplicateur": 1.0,
        },
        {
            "nom": "Poussière d'étoiles",
            "theme": (
                "Traverser un nuage de poussière cosmique en semant des "
                "étoiles et de l'entraide."
            ),
            "badge_nom": "Semeur d'étoiles",
            "badge_emoji": "✨",
            "multiplicateur": 1.25,
        },
        {
            "nom": "Au-delà de la ceinture",
            "theme": (
                "Cap sur la ceinture d'astéroïdes et les confins pour les "
                "explorateurs les plus déterminés."
            ),
            "badge_nom": "Explorateur des confins",
            "badge_emoji": "🪐",
            "multiplicateur": 1.5,
        },
    ]


class _Role:
    def __init__(self, name: str = ROLE_ADMIN):
        self.name = name
        self.mention = "<@&777>"


class _Message:
    def __init__(self, identifiant: int, *, content: str = "", author=None):
        self.id = identifiant
        self.content = content
        self.author = author
        self.embeds = []
        self.view = None
        self.salon = None
        self.edit = AsyncMock(side_effect=self._editer)

    async def _editer(self, **kwargs):
        if "content" in kwargs:
            self.content = kwargs["content"]
        if "view" in kwargs:
            self.view = kwargs["view"]
        return self


class _Salon:
    def __init__(self, *, auteur):
        self.id = 42
        self.name = "admin"
        self.auteur = auteur
        self.messages = []
        self.send = AsyncMock(side_effect=self._envoyer)
        self.fetch_message = AsyncMock(side_effect=self._charger)

    async def _envoyer(self, **kwargs):
        message = _Message(
            9000 + len(self.messages),
            content=kwargs.get("content", ""),
            author=self.auteur,
        )
        message.view = kwargs.get("view")
        message.salon = self
        self.messages.append(message)
        return message

    async def _charger(self, identifiant):
        for message in self.messages:
            if message.id == int(identifiant):
                return message
        raise AssertionError(f"message {identifiant} absent")

    async def history(self, limit=50):
        for message in list(self.messages)[:limit]:
            yield message


class _Client:
    def __init__(self, salon):
        self.user = SimpleNamespace(id=555)
        self.salon = salon
        self.role = _Role()
        self.guilde = SimpleNamespace(
            roles=[self.role],
            get_channel=lambda identifiant: (
                salon if int(identifiant) == salon.id else None
            ),
        )

    def get_guild(self, identifiant):
        return self.guilde if int(identifiant) == 999 else None


def _publier(monkeypatch):
    monkeypatch.setattr(config, "PUBLIC_GUILD_ID", 999)
    monkeypatch.setattr(salons_staff, "identifiant_salon", lambda nom: 42)
    _active()
    paquet = saisons_selection.preparer_selection(
        demander_json=lambda prompt: _gemini()
    )
    assert paquet["statut"] == "ouverte"

    bot = SimpleNamespace(id=555)
    salon = _Salon(auteur=bot)
    client = _Client(salon)
    resultat = asyncio.run(saisons_public.publier_selection(client, paquet))
    assert resultat["ok"] is True
    return paquet, salon, client


def _interaction(message, client, *, admin: bool = True):
    return SimpleNamespace(
        user=SimpleNamespace(
            id=123456789,
            display_name="Ada",
            name="Ada",
            roles=[_Role()] if admin else [],
            guild_permissions=SimpleNamespace(administrator=False),
        ),
        message=message,
        client=client,
        response=SimpleNamespace(defer=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock()),
    )


def test_menu_admin_publie_trois_boutons_et_reste_unique(monkeypatch):
    paquet, salon, client = _publier(monkeypatch)
    assert len(salon.messages) == 1
    message = salon.messages[0]
    assert "Saison suivante" in message.content
    assert "<@&777>" in message.content
    assert message.view is not None
    assert len(message.view.children) == 3
    assert {
        bouton.custom_id for bouton in message.view.children
    } == {
        "saison_choisir:candidat_1",
        "saison_choisir:candidat_2",
        "saison_choisir:candidat_3",
    }

    second = asyncio.run(
        saisons_public.publier_selection(client, paquet)
    )
    assert second["ok"] is True
    assert second["edite"] is True
    assert len(salon.messages) == 1


def test_choix_admin_edite_le_meme_message(monkeypatch):
    paquet, salon, client = _publier(monkeypatch)
    message = salon.messages[0]
    bouton = message.view.children[1]
    interaction = _interaction(message, client)

    asyncio.run(bouton.callback(interaction))

    assert len(salon.messages) == 1
    assert message.content.count("Saison suivante") == 1
    assert "Poussière d'étoiles" in message.content
    assert "choisie par **Ada**" in message.content
    assert message.view is not None
    assert message.view.children[1].style.name == "success"

    selection = saisons_selection.selection_pour(paquet["periode"])
    assert selection["candidat_id"] == "candidat_2"
    assert selection["source"] == saisons_selection.SOURCE_ADMIN
    assert selection["choisie_par"] == "Ada"
    interaction.followup.send.assert_awaited_once()
    assert "programmée" in interaction.followup.send.await_args.args[0]


def test_non_admin_ne_peut_pas_choisir(monkeypatch):
    paquet, salon, client = _publier(monkeypatch)
    message = salon.messages[0]
    bouton = message.view.children[0]
    interaction = _interaction(message, client, admin=False)

    asyncio.run(bouton.callback(interaction))

    selection = saisons_selection.selection_pour(paquet["periode"])
    assert selection["source"] == saisons_selection.SOURCE_ROTATION
    interaction.followup.send.assert_awaited_once()
    assert "réservée" in interaction.followup.send.await_args.args[0]
    assert message.edit.await_count == 0


def test_annonce_publique_utilise_le_webhook_des_niveaux(monkeypatch):
    payloads = []
    monkeypatch.setattr(
        niveaux_public,
        "_publier_niveaux",
        lambda payload: payloads.append(payload) or True,
    )
    saison = {
        "nom": "Poussière d'étoiles",
        "theme": "Une saison de régularité et d'entraide.",
        "date_debut": "2026-12-28",
        "date_fin": "2027-02-08",
        "multiplicateur": 1.25,
    }

    assert niveaux_public.annoncer_saison(saison) is True
    assert payloads[0]["username"] == "🛰️ Sentinelle · saisons"
    assert payloads[0]["embeds"][0]["title"] == (
        "🌌 Nouvelle saison : Poussière d'étoiles"
    )
    assert payloads[0]["allowed_mentions"] == {"parse": []}


def test_cycle_de_bascule_verrouille_ouvre_et_annonce(monkeypatch):
    """Le cycle 00:02 clôt, verrouille, ouvre la saison et annonce une fois."""
    monkeypatch.setattr(config, "PUBLIC_GUILD_ID", 999)
    monkeypatch.setattr(salons_staff, "identifiant_salon", lambda nom: 42)

    fin = (date.today() + timedelta(days=1)).isoformat()
    saisons.creer(
        "Saison qui se termine",
        date.today().isoformat(),
        fin,
        theme="Dernière ligne droite",
        badge_nom="Badge sortant",
        badge_emoji="🌌",
    )
    paquet = saisons_selection.preparer_selection(
        demander_json=lambda prompt: _gemini()
    )
    assert paquet["statut"] == "ouverte"
    saisons_selection.choisir(
        paquet["periode"], "candidat_2", "Ada"
    )

    bot = SimpleNamespace(id=555)
    salon = _Salon(auteur=bot)
    client = _Client(salon)
    asyncio.run(saisons_public.publier_selection(client, paquet))
    message = salon.messages[0]

    annonces = []
    monkeypatch.setattr(
        niveaux_public,
        "annoncer_saison",
        lambda saison: annonces.append(saison) or True,
    )
    bascule = datetime.combine(
        date.today() + timedelta(days=2),
        datetime.min.time(),
        tzinfo=ZoneInfo("Europe/Paris"),
    ).replace(hour=0, minute=2)

    resultat = asyncio.run(
        saisons_public.traiter_cycle(client, maintenant=bascule)
    )

    assert resultat["ok"] is True
    assert resultat["activation"]["creee"] is True
    assert saisons.saison_active()["nom"] == "Poussière d'étoiles"
    assert len(salon.messages) == 1
    assert message.view is None
    assert "Sélection verrouillée" in message.content
    assert "Poussière d'étoiles" in message.content
    assert len(annonces) == 1
    assert annonces[0]["nom"] == "Poussière d'étoiles"
    assert saisons_selection.selections_a_annoncer() == []


def test_verrouillage_retire_les_boutons_sans_reposter(monkeypatch):
    paquet, salon, client = _publier(monkeypatch)
    message = salon.messages[0]
    saisons_selection.choisir(
        paquet["periode"], "candidat_3", "Ada"
    )
    selection = saisons_selection.selection_pour(paquet["periode"])

    resultat = asyncio.run(
        saisons_public.finaliser_selection(client, selection)
    )

    assert resultat["ok"] is True
    assert len(salon.messages) == 1
    assert message.view is None
    assert "Sélection verrouillée" in message.content
    assert "Au-delà de la ceinture" in message.content
    assert "choix de **Ada**" in message.content
