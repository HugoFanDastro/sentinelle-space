"""
Tests de la bienvenue dans #landing-pad (05/11/2026, déplacée le 06/11).

Aucun réseau : le salon est un faux objet dont `send` est inspecté.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from sentinelle.core import bienvenue as bv


def _member(salon=None, bot=False):
    guilde = SimpleNamespace(get_channel=lambda i: salon)
    return SimpleNamespace(
        id=42,
        mention="<@42>",
        bot=bot,
        guild=guilde,
    )


def test_message_court_avec_mention_et_lien_roles():
    """1 ligne, < 200 caractères : la demande était « discret, 1/2 ligne »."""
    membre = _member()

    texte = bv.construire_message(membre, 7)

    assert "<@42>" in texte
    assert "<#7>" in texte
    assert "\n" not in texte
    assert len(texte) < 200


def test_message_absent_si_le_salon_roles_n_est_pas_connu():
    assert bv.construire_message(_member(), 0) is None


def test_envoie_dans_le_salon_configure(monkeypatch):
    monkeypatch.setattr(bv.config, "SALON_BIENVENUE", 123, raising=False)
    monkeypatch.setattr(bv.config, "SALON_ABONNEMENTS", 7, raising=False)
    salon = SimpleNamespace(send=AsyncMock())

    assert asyncio.run(bv.souhaiter_bienvenue(_member(salon))) is True

    salon.send.assert_awaited_once()
    texte = salon.send.await_args.args[0]
    assert "<@42>" in texte and "<#7>" in texte


def test_jamais_de_bienvenue_pour_un_bot(monkeypatch):
    monkeypatch.setattr(bv.config, "SALON_BIENVENUE", 123, raising=False)
    monkeypatch.setattr(bv.config, "SALON_ABONNEMENTS", 7, raising=False)
    salon = SimpleNamespace(send=AsyncMock())

    assert asyncio.run(bv.souhaiter_bienvenue(_member(salon, bot=True))) is False
    salon.send.assert_not_awaited()


def test_silence_si_le_salon_est_absent(monkeypatch):
    monkeypatch.setattr(bv.config, "SALON_BIENVENUE", 123, raising=False)
    monkeypatch.setattr(bv.config, "SALON_ABONNEMENTS", 7, raising=False)

    assert asyncio.run(bv.souhaiter_bienvenue(_member(None))) is False


def test_le_message_cite_aussi_le_salon_des_regles():
    """Demande du 07/11 : citer `#rules` en plus de `#rôles`.

    Sans ce lien, on demande d'accepter des règles sans dire où les lire —
    le bouton du panneau les mentionne, mais un arrivant qui lit d'abord le
    message d'accueil n'a aucune raison de trouver `#rules` seul.
    """
    texte = bv.construire_message(_member(), 7, 9)

    assert "<#9>" in texte
    assert "<#7>" in texte
    assert "\n" not in texte
    assert len(texte) < 200


def test_sans_salon_regles_le_message_ne_produit_pas_de_lien_mort():
    """Un `.env` sans `DISCORD_SALON_REGLES` ne doit pas afficher `{regles}`."""
    texte = bv.construire_message(_member(), 7)

    assert "<#7>" in texte
    assert "{" not in texte and "}" not in texte


def test_silence_si_la_bienvenue_n_est_pas_configuree(monkeypatch):
    monkeypatch.setattr(bv.config, "SALON_BIENVENUE", 0, raising=False)
    monkeypatch.setattr(bv.config, "SALON_ABONNEMENTS", 7, raising=False)
    salon = SimpleNamespace(send=AsyncMock())

    assert asyncio.run(bv.souhaiter_bienvenue(_member(salon))) is False
    salon.send.assert_not_awaited()
