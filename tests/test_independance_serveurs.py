"""Preuve d'indépendance des serveurs public et privé (16/11/2026).

Le digest public et le journal du `#logs` public sont des sorties du
serveur communautaire. Le battement de cœur et les erreurs système restent
sur le serveur privé. Ces tests verrouillent la résolution des webhooks et
des états : une erreur de configuration ne doit jamais faire glisser un
message public dans un salon privé (et inversement).

Aucun appel réseau : les envois sont mockés et la BDD est la base jetable
de `conftest.py`.
"""

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest

from sentinelle.core import database as db
from sentinelle.core import discord_log_handler
from sentinelle.core import discord_sender as ds
from sentinelle.core import logs_publics
from sentinelle.core import niveaux_public
from sentinelle.core import rattrapage_crons as rc
from sentinelle.core import superviseur
from sentinelle.core.config import config
from sentinelle.core.discord_sender import DiscordSender
from sentinelle.modules import diffusion_publique as dp
from sentinelle.modules.veille import veille_service

PRIVE_LOGS = "https://discord.com/api/webhooks/10/prive-logs"
PUBLIC_LOGS = "https://discord.com/api/webhooks/20/public-logs"
PRIVE_RECAP = "https://discord.com/api/webhooks/11/prive-recap"
PUBLIC_RECAP = "https://discord.com/api/webhooks/21/public-recap"
PUBLIC_NIVEAUX = "https://discord.com/api/webhooks/22/public-niveaux"
PRIVE_CIEL = "https://discord.com/api/webhooks/12/prive-ciel"


class _Reponse:
    def __init__(self, status_code: int):
        self.status_code = status_code


def _configurer_webhooks(monkeypatch, *,
                         prives: dict | None = None,
                         publics: dict | None = None,
                         niveaux: str | None = None) -> None:
    monkeypatch.setattr(config, "MODE_TEST", False)
    monkeypatch.setattr(config, "WEBHOOKS", prives or {"logs": PRIVE_LOGS})
    monkeypatch.setattr(
        config, "WEBHOOKS_PUBLIC", publics or {"logs": PUBLIC_LOGS}
    )
    monkeypatch.setattr(config, "WEBHOOK_PUBLIC_NIVEAUX", niveaux)


def _evenement_public(categorie: str = "eclipses", titre: str = "Éclipse") -> int:
    event_id = db.creer_event(
        categorie=categorie,
        titre=titre,
        description="desc",
        date_evenement=datetime.now(timezone.utc).isoformat(),
        statut="prevu",
        source="test",
        donnees_brutes={},
        external_id=f"independance-{categorie}-{titre}-{datetime.now().timestamp()}",
    )
    db.enregistrer_message_discord(
        event_id, "1j", f"msg-{event_id}-1j", f"public:{categorie}"
    )
    return event_id


# ── Résolution des webhooks ───────────────────────────────────────

def test_public_et_prive_resolvent_des_webhooks_distincts(monkeypatch):
    _configurer_webhooks(
        monkeypatch,
        prives={"logs": PRIVE_LOGS, "recap": PRIVE_RECAP},
        publics={"logs": PUBLIC_LOGS, "recap": PUBLIC_RECAP},
    )

    assert config.get_webhook("logs") == PRIVE_LOGS
    assert config.get_webhook_public("logs") == PUBLIC_LOGS
    assert config.get_webhook_public("recap") == PUBLIC_RECAP


def test_public_absent_ne_retombe_pas_sur_le_prive(monkeypatch):
    _configurer_webhooks(
        monkeypatch,
        prives={"logs": PRIVE_LOGS, "recap": PRIVE_RECAP},
        publics={"logs": None, "recap": None},
    )

    assert config.get_webhook_public("logs") is None
    assert config.get_webhook_public("recap") is None
    # Le privé reste résolu normalement : aucune exception de disponibilité
    # publique ne doit casser le battement privé.
    assert config.get_webhook("logs") == PRIVE_LOGS


def test_webhook_public_identique_au_prive_est_refuse(monkeypatch):
    """Une copie malencontreuse dans le .env ne doit pas créer de pont
    public → privé."""
    _configurer_webhooks(
        monkeypatch,
        prives={"logs": PRIVE_LOGS},
        publics={"logs": PRIVE_LOGS, "recap": PUBLIC_RECAP},
    )

    assert config.get_webhook_public("logs") is None
    assert config.get_webhook_public("recap") == PUBLIC_RECAP


def test_webhook_prive_identique_au_public_est_refuse(monkeypatch):
    """Le sens inverse est aussi fermé : un webhook privé ne peut pas
    pointer vers le serveur public."""
    _configurer_webhooks(
        monkeypatch,
        prives={"logs": PRIVE_LOGS, "recap": PUBLIC_RECAP},
        publics={"recap": PUBLIC_RECAP},
    )

    with pytest.raises(ValueError, match="pointe vers un webhook public"):
        config.get_webhook("recap")


def test_niveaux_public_refuse_un_webhook_prive(monkeypatch):
    _configurer_webhooks(
        monkeypatch,
        prives={"logs": PRIVE_LOGS},
        publics={},
        niveaux=PRIVE_LOGS,
    )

    assert niveaux_public.webhook() is None


def test_send_embed_public_sans_webhook_ne_consulte_jamais_le_prive(monkeypatch):
    _configurer_webhooks(
        monkeypatch,
        prives={"logs": PRIVE_LOGS},
        publics={"logs": None},
        niveaux=None,
    )
    monkeypatch.setattr(
        config,
        "get_webhook",
        lambda categorie: (_ for _ in ()).throw(
            AssertionError("un envoi public ne doit jamais lire WEBHOOKS privé")
        ),
    )
    sender = DiscordSender()

    assert asyncio.run(
        sender.send_embed("logs", {"title": "x"}, public=True)
    ) is None


def test_send_embed_public_refuse_un_override_prive(monkeypatch):
    _configurer_webhooks(
        monkeypatch,
        prives={"logs": PRIVE_LOGS},
        publics={"logs": PUBLIC_LOGS},
        niveaux=None,
    )
    sender = DiscordSender()

    assert asyncio.run(
        sender.send_embed(
            "logs",
            {"title": "x"},
            webhook_url_override=PRIVE_LOGS,
            public=True,
        )
    ) is None


def test_un_echec_public_ne_cree_pas_d_erreur_critique_privee(monkeypatch):
    """Régression de la capture du 15/11 : un 404 Unknown Webhook sur le
    digest public ne doit plus produire d'ERREUR CRITIQUE dans le #logs
    privé. L'alerte part dans le #logs public, ou nulle part si celui-ci
    n'est pas configuré.
    """
    _configurer_webhooks(
        monkeypatch,
        prives={"logs": PRIVE_LOGS, "ciel_du_jour": PRIVE_CIEL},
        publics={"logs": PUBLIC_LOGS},
        niveaux=None,
    )
    appels = []

    def _erreur(module, message, traceback_str="", public=False):
        appels.append((module, public, message))

    class _Reponse404:
        status = 404

        async def text(self):
            return '{"message": "Unknown Webhook", "code": 10015}'

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    class _Session404:
        def post(self, *args, **kwargs):
            return _Reponse404()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    monkeypatch.setattr(ds, "send_error_to_discord", _erreur)
    monkeypatch.setattr(ds.aiohttp, "ClientSession", lambda: _Session404())
    monkeypatch.setattr(ds, "_ERREURS_SIGNALLEES", set())

    sender = DiscordSender()
    assert asyncio.run(
        sender.send_embed(
            "ciel_du_jour",
            {"title": "digest"},
            webhook_url_override=PUBLIC_LOGS,
            public=True,
        )
    ) is None

    assert appels and appels[0][0] == "discord_sender"
    assert appels[0][1] is True
    assert "Unknown Webhook" in appels[0][2]


def test_erreur_publique_reste_dans_le_logs_public(monkeypatch):
    _configurer_webhooks(
        monkeypatch,
        prives={"logs": PRIVE_LOGS},
        publics={"logs": PUBLIC_LOGS},
        niveaux=None,
    )
    monkeypatch.setattr(
        config,
        "get_webhook",
        lambda categorie: (_ for _ in ()).throw(
            AssertionError("une erreur publique ne doit pas lire le privé")
        ),
    )
    appels = []
    monkeypatch.setattr(
        discord_log_handler.requests,
        "post",
        lambda url, json=None, timeout=None: appels.append(url) or _Reponse(204),
    )

    discord_log_handler.send_error_to_discord(
        "discord_sender", "Unknown Webhook", public=True
    )

    assert appels == [PUBLIC_LOGS]


def test_supervision_publique_reste_dans_le_logs_public(monkeypatch):
    _configurer_webhooks(
        monkeypatch,
        prives={"logs": PRIVE_LOGS},
        publics={"logs": PUBLIC_LOGS},
        niveaux=None,
    )
    monkeypatch.setattr(
        config,
        "get_webhook",
        lambda categorie: (_ for _ in ()).throw(
            AssertionError("la supervision publique ne doit pas lire le privé")
        ),
    )
    appels = []
    monkeypatch.setattr(
        "requests.post",
        lambda url, json=None, timeout=None: appels.append(url) or _Reponse(204),
    )

    superviseur._envoyer_log(
        "⚠️", "`diffusion_publique` : problème détecté", module="diffusion_publique"
    )

    assert appels == [PUBLIC_LOGS]


def test_supervision_privee_reste_dans_le_logs_prive(monkeypatch):
    _configurer_webhooks(
        monkeypatch,
        prives={"logs": PRIVE_LOGS},
        publics={"logs": PUBLIC_LOGS},
        niveaux=None,
    )
    monkeypatch.setattr(
        config,
        "get_webhook_public",
        lambda nom: (_ for _ in ()).throw(
            AssertionError("la supervision privée ne doit pas lire le public")
        ),
    )
    appels = []
    monkeypatch.setattr(
        "requests.post",
        lambda url, json=None, timeout=None: appels.append(url) or _Reponse(204),
    )

    superviseur._envoyer_log(
        "⚠️", "`veille` : problème détecté", module="veille"
    )

    assert appels == [PRIVE_LOGS]


# ── Digest public : webhook et état propres ───────────────────────

def test_digest_public_n_ecrit_que_sur_le_recap_public_et_son_etat(monkeypatch):
    _configurer_webhooks(
        monkeypatch,
        prives={"logs": PRIVE_LOGS, "ciel_du_jour": PRIVE_CIEL},
        publics={"recap": PUBLIC_RECAP},
        niveaux=None,
    )
    monkeypatch.setattr(
        config,
        "get_webhook",
        lambda categorie: (_ for _ in ()).throw(
            AssertionError("le digest public ne doit jamais lire le privé")
        ),
    )
    envoi = AsyncMock(return_value="424242")
    monkeypatch.setattr(dp.discord_sender, "send_embed", envoi)
    _evenement_public()

    assert dp.run_diffusion_publique() is True

    envoi.assert_awaited_once()
    assert envoi.await_args.kwargs["webhook_url_override"] == PUBLIC_RECAP
    assert envoi.await_args.kwargs["public"] is True
    assert db.charger_state(dp.ETAT_MODULE)["donnees_etat"]["semaine"] == dp.semaine_cle()
    assert db.charger_state(logs_publics.ETAT_MODULE) is None


# ── Journal public : webhook et état propres ─────────────────────

def test_journal_public_n_ecrit_que_sur_le_logs_public_et_son_etat(monkeypatch):
    _configurer_webhooks(
        monkeypatch,
        prives={"logs": PRIVE_LOGS, "recap": PRIVE_RECAP},
        publics={"logs": PUBLIC_LOGS, "recap": PUBLIC_RECAP},
        niveaux=None,
    )
    monkeypatch.setattr(
        config,
        "get_webhook",
        lambda categorie: (_ for _ in ()).throw(
            AssertionError("le journal public ne doit jamais lire le privé")
        ),
    )
    appels = []
    monkeypatch.setattr(
        logs_publics.requests,
        "post",
        lambda url, json=None, timeout=None: appels.append(url) or _Reponse(204),
    )

    assert logs_publics.run_journal_public() is True

    assert appels == [PUBLIC_LOGS]
    assert db.charger_state(logs_publics.ETAT_MODULE) is not None
    assert db.charger_state(dp.ETAT_MODULE) is None


# ── Battement privé : webhook privé uniquement ───────────────────

def test_battement_prive_n_utilise_que_le_logs_prive(monkeypatch):
    _configurer_webhooks(
        monkeypatch,
        prives={"logs": PRIVE_LOGS},
        publics={"logs": PUBLIC_LOGS, "recap": PUBLIC_RECAP},
        niveaux=None,
    )
    monkeypatch.setattr(
        veille_service,
        "collecter_etat_sante",
        lambda now: {"modules": [("actus", now, False, "ok")]},
    )
    monkeypatch.setattr(
        veille_service,
        "construire_embed_battement",
        lambda sante, now: {"title": "battement", "description": "test"},
    )
    appels = []
    monkeypatch.setattr(
        "requests.post",
        lambda url, json=None, timeout=None: appels.append(url) or _Reponse(204),
    )

    assert veille_service.run_veille() == 1
    assert appels == [PRIVE_LOGS]


# ── Rattrapage : le digest public n'a ni marqueur ni état partagé ─

def test_le_rattrapage_ne_peut_pas_marquer_le_digest_public(monkeypatch):
    assert "diffusion_publique" not in rc.CANDIDATS
    appels = []
    maintenant = datetime(2026, 11, 16, 12, 0, tzinfo=ZoneInfo("Europe/Paris"))

    nb = rc.rattraper_crons_manques(
        {"diffusion_publique": "0 20 * * 0"},
        {"diffusion_publique": lambda **kwargs: appels.append(kwargs) or True},
        maintenant=maintenant,
    )

    assert nb == 0
    assert appels == []
    assert db.charger_state(dp.ETAT_MODULE) is None
    assert db.charger_state("cron_lance:diffusion_publique") is None
    assert logs_publics.ETAT_MODULE != dp.ETAT_MODULE
