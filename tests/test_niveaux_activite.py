"""Tests de l'XP gagnée par messages et interactions (14/11/2026).

Aucun réseau, aucun contenu de message : seuls l'auteur, le serveur et le
salon sont regardés.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from sentinelle.core import niveaux
from sentinelle.core import niveaux_activite as activite
from sentinelle.core import niveaux_public
from sentinelle.core import roles_publics
from sentinelle.core.config import config


@pytest.fixture(autouse=True)
def _monde_public(monkeypatch):
    monkeypatch.setattr(config, "PUBLIC_GUILD_ID", 999)
    monkeypatch.setattr(config, "SALON_NIVEAUX", 555)
    activite.reinitialiser_cooldowns()
    yield
    activite.reinitialiser_cooldowns()


def _membre(user_id=7, bot=False):
    return SimpleNamespace(
        id=user_id,
        display_name="Ada",
        name="Ada",
        bot=bot,
        mention=f"<@{user_id}>",
        roles=[],
        edit=AsyncMock(),
    )


def _message(user_id=7, bot=False, guilde_id=999, salon_id=42, webhook=None):
    return SimpleNamespace(
        author=_membre(user_id, bot=bot),
        guild=SimpleNamespace(id=guilde_id),
        channel=SimpleNamespace(id=salon_id),
        webhook_id=webhook,
    )


def test_message_public_donne_deux_xp():
    etat = asyncio.run(activite.recompenser_message(_message()))

    assert etat is not None
    assert etat["gagne"] == niveaux.XP_MESSAGE == 2
    assert niveaux.stats_membre("7")["xp"] == 2


def test_message_est_anti_spam_et_recompense_apres_le_delai():
    assert asyncio.run(activite.recompenser_message(_message())) is not None
    assert asyncio.run(activite.recompenser_message(_message())) is None
    assert niveaux.stats_membre("7")["xp"] == 2


def test_bot_webhook_prive_et_salon_niveaux_sont_ignores():
    assert asyncio.run(activite.recompenser_message(_message(bot=True))) is None
    assert asyncio.run(
        activite.recompenser_message(_message(webhook="wh"))
    ) is None
    assert asyncio.run(
        activite.recompenser_message(_message(guilde_id=111))
    ) is None
    assert asyncio.run(
        activite.recompenser_message(_message(salon_id=555))
    ) is None
    assert niveaux.stats_membre("7")["xp"] == 0


def test_interaction_publique_donne_cinq_xp_avec_cooldown():
    interaction = SimpleNamespace(user=_membre(8), guild=SimpleNamespace(id=999))

    etat = asyncio.run(activite.recompenser_interaction(interaction))
    assert etat is not None
    assert etat["gagne"] == niveaux.XP_INTERACTION == 5

    encore = asyncio.run(activite.recompenser_interaction(interaction))
    assert encore is None
    assert niveaux.stats_membre("8")["xp"] == 5


def test_interaction_sur_le_prive_est_ignoree():
    interaction = SimpleNamespace(user=_membre(9), guild=SimpleNamespace(id=111))

    assert asyncio.run(activite.recompenser_interaction(interaction)) is None
    assert niveaux.stats_membre("9")["xp"] == 0


def test_passage_de_palier_annonce_et_attribue_le_role(monkeypatch):
    niveaux.ajouter_xp(31, "Ada", 98)
    annonces = []
    monkeypatch.setattr(
        niveaux_public,
        "annoncer_niveau_statut",
        lambda *args, **kwargs: annonces.append((args, kwargs))
        or (niveaux_public.ENVOI_ENVOYEE, None),
    )
    monkeypatch.setattr(
        roles_publics, "attribuer_role_niveau", AsyncMock(return_value=(None, True))
    )

    etat = asyncio.run(activite.recompenser_message(_message(user_id=31)))

    assert etat["niveau"] == 2
    assert etat["gagne"] == 2
    assert annonces == [
        ((31, "Ada", 2, "Phobos"),
         {"role": None, "role_change": True})
    ]
    roles_publics.attribuer_role_niveau.assert_awaited_once()


def test_premier_niveau_attribue_et_annonce_le_role(monkeypatch):
    """Le niveau 1 est le niveau de départ : son rôle doit être annoncé."""
    annonces = []
    monkeypatch.setattr(
        niveaux_public,
        "annoncer_niveau_statut",
        lambda *args, **kwargs: annonces.append((args, kwargs))
        or (niveaux_public.ENVOI_ENVOYEE, None),
    )
    monkeypatch.setattr(
        roles_publics,
        "attribuer_role_niveau",
        AsyncMock(return_value=("🌙 LUNES", True)),
    )

    etat = asyncio.run(activite.recompenser_message(_message(user_id=41)))

    assert etat["niveau"] == 1
    assert annonces == [
        ((41, "Ada", 1, "Lune"),
         {"role": "🌙 LUNES", "role_change": True})
    ]
    roles_publics.attribuer_role_niveau.assert_awaited_once()


def test_montee_dans_la_meme_categorie_annonce_le_role_conserve(monkeypatch):
    """Niveau 1 → 2 : ZACH garde 🌙 LUNES. Le message doit parler d'un rôle
    conservé, pas d'une nouvelle attribution (retour 16/11)."""
    membre = _membre(61)
    membre.roles = [SimpleNamespace(name="🌙 LUNES")]
    annonces = []
    monkeypatch.setattr(
        niveaux_public,
        "annoncer_niveau_statut",
        lambda *args, **kwargs: annonces.append((args, kwargs))
        or (niveaux_public.ENVOI_ENVOYEE, None),
    )
    monkeypatch.setattr(
        roles_publics,
        "attribuer_role_niveau",
        AsyncMock(return_value=("🌙 LUNES", True)),
    )

    etat = {"niveau": 2, "niveau_avant": 1, "titre": "Phobos"}
    asyncio.run(
        activite._annoncer_palier(membre, SimpleNamespace(id=999), etat)
    )

    assert annonces == [
        ((61, "Ada", 2, "Phobos"),
         {"role": "🌙 LUNES", "role_change": False})
    ]
    roles_publics.attribuer_role_niveau.assert_awaited_once()


def test_palier_hors_du_serveur_public_n_annonce_rien(monkeypatch):
    """Retour 25/11 : deux félicitations pour un seul palier.

    Le quiz joué sur le serveur privé (où « ☄️ COMÈTES » n'existe pas) a
    envoyé une première félicitation SANS rôle ; l'attribution réelle sur
    le serveur public a ensuite ré-annoncé le même niveau. Une activité
    hors serveur public ne doit ni attribuer de rôle ni parler.
    """
    membre = _membre(71)
    annonces = []
    monkeypatch.setattr(
        niveaux_public,
        "annoncer_niveau_statut",
        lambda *args, **kwargs: annonces.append(args)
        or (niveaux_public.ENVOI_ENVOYEE, None),
    )
    monkeypatch.setattr(
        roles_publics,
        "attribuer_role_niveau",
        AsyncMock(return_value=("☄️ COMÈTES", True)),
    )

    etat = {"niveau": 5, "niveau_avant": 4, "titre": "Tchouri"}
    asyncio.run(
        activite._annoncer_palier(membre, SimpleNamespace(id=111), etat)
    )

    assert annonces == []
    roles_publics.attribuer_role_niveau.assert_not_awaited()


def test_role_deja_present_n_annonce_pas(monkeypatch):
    membre = _membre(51)
    membre.roles = [
        SimpleNamespace(name="🌙 LUNES")
    ]
    annonces = []
    monkeypatch.setattr(
        niveaux_public,
        "annoncer_niveau_statut",
        lambda *args, **kwargs: annonces.append(args)
        or (niveaux_public.ENVOI_ENVOYEE, None),
    )
    monkeypatch.setattr(
        roles_publics, "attribuer_role_niveau", AsyncMock(return_value=(None, True))
    )

    etat = {"niveau": 1, "niveau_avant": 1, "titre": "Lune"}
    asyncio.run(
        activite._annoncer_palier(membre, SimpleNamespace(id=999), etat)
    )

    assert annonces == []
    roles_publics.attribuer_role_niveau.assert_not_awaited()
