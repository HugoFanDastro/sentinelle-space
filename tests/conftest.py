"""
Sentinelle Spatiale · Garde-fous GLOBAUX des tests

Leçon du 29/09 : un mock manquant dans un test a envoyé de VRAIS messages
de test sur Discord ("JUICE bulletin", "MAJ tardive"…) ET un test a écrasé
l'état anti-doublon de la vraie base (risque de doublons réels au cron
suivant). Règles absolues :
  1. UN TEST NE DOIT JAMAIS toucher le réseau Discord.
  2. UN TEST NE DOIT JAMAIS lire/écrire la vraie sentinelle.db.

Défense en profondeur (autouse, appliquée à TOUS les tests) :
  - send_embed / edit_embed / delete_embed → RuntimeError explicite si non
    mockés volontairement (stubs ASYNC : le code prod fait asyncio.run).
  - DB_PATH redirigé vers une base jetable par test (+ migrations).
  - webhook logs du journal silencieux neutralisé.
"""

import os

# Drapeau posé pendant les tests (diagnostic post-mortem éventuel).
os.environ.setdefault("SENTINELLE_TEST_MODE", "1")

import pytest

from sentinelle.core import database as db_module
from sentinelle.core import discord_sender as ds_module


def _stub_bloquant(nom: str):
    """Stub ASYNC qui refuse l'envoi réel (closure figée par fabrique)."""

    async def _bloque(*args, **kwargs):
        raise RuntimeError(
            f"ENVOI DISCORD RÉEL BLOQUÉ dans un test ({nom}). "
            "Mocke discord_sender dans ce test (patch.object)."
        )

    return _bloque


@pytest.fixture(autouse=True)
def _garde_fous_livraison_propres():
    """Les garde-fous mémoire du sender ne fuient pas entre deux tests."""
    ds_module._reinitialiser_garde_fous()
    yield
    ds_module._reinitialiser_garde_fous()


@pytest.fixture(autouse=True)
def _pas_de_discord_reel(monkeypatch):
    """Interdit TOUT envoi Discord réel pendant les tests.

    Si un test veut simuler un envoi, il remplace la méthode
    (patch.object(...)) — l'original étant une coroutine, patch génère
    automatiquement un AsyncMock et asyncio.run fonctionne.
    """
    for nom in ("send_embed", "edit_embed", "delete_embed", "send_embed_with_file"):
        monkeypatch.setattr(
            ds_module.discord_sender, nom, _stub_bloquant(nom), raising=False
        )
    yield


@pytest.fixture(autouse=True)
def _pas_de_webhook_requests_reel(monkeypatch):
    """Bloque TOUT requests.post vers un webhook Discord.

    Défense en profondeur, leçon du 01/10 : `_envoyer_log` (superviseur) et
    `annoncer_retard` (retry_manager) postent en requests.post DIRECT, sans
    passer par discord_sender → chaque run de pytest envoyait un VRAI
    message « SUPERVISION retry » dans #logs (le « flood » de la nuit du
    30/09 au 01/10 et de midi — un message par run de tests, toujours
    « tentative 1/2 » puisque chaque run repart d'une BDD jetable neuve).
    Les tests qui veulent simuler un envoi mockent requests.post eux-mêmes
    (leur patch, posé après celui-ci, prend le dessus)."""
    import requests as requests_module

    _post_original = requests_module.post

    def _post_bloque_webhook(url, *args, **kwargs):
        url_str = str(url)
        if "discord.com/api/webhooks" in url_str or "discordapp.com/api/webhooks" in url_str:
            raise RuntimeError(
                f"POST WEBHOOK DISCORD RÉEL BLOQUÉ dans un test ({url_str[:80]}…). "
                "Mocke requests.post ou _envoyer_log dans ce test."
            )
        return _post_original(url, *args, **kwargs)

    monkeypatch.setattr(requests_module, "post", _post_bloque_webhook, raising=False)
    yield


@pytest.fixture(autouse=True)
def _pas_de_ll2_reel(monkeypatch):
    """Bloque les requêtes RÉELLES vers Launch Library 2.

    Défense en profondeur, leçon du 02/10 : le cycle `lancements`
    appelle DEUX fetchs — l'horizon d'alerte (`fetch_lancements`) et
    l'inventaire paginé (`fetch_inventaire`, 471 entrées). Un test qui
    mocke le premier et oublie le second frappait le vrai LL2, créait
    471 événements dans la base jetable et déclenchait de vrais paliers
    — l'échec devient donc un faux positif silencieux.
    Les tests concernedés mockent les DEUX fonctions.
    """
    import requests as requests_module

    _get_original = requests_module.get

    def _get_bloque_ll2(url, *args, **kwargs):
        url_str = str(url)
        if "thespacedevs.com" in url_str:
            raise RuntimeError(
                f"REQUÊTE LL2 RÉELLE BLOQUÉE dans un test ({url_str[:90]}…). "
                "Mocke fetch_lancements ET fetch_inventaire dans ce test."
            )
        return _get_original(url, *args, **kwargs)

    monkeypatch.setattr(requests_module, "get", _get_bloque_ll2, raising=False)
    yield


@pytest.fixture(autouse=True)
def _pas_de_goes_protons_reel(monkeypatch):
    """Ne jamais taper le flux protons GOES depuis un test de cycle.

    `run_aurores` fait désormais un fetch de plus ; les tests qui ne le
    mockent pas explicitement doivent voir une fenêtre vide, pas le réseau.
    Les tests dédiés remplacent `_requete_flux_json_robuste` après cette
    fixture et gardent donc le contrôle de la réponse.
    """
    from sentinelle.modules.aurores import aurores_service as aurores_module

    original = aurores_module._requete_flux_json_robuste

    def _get_sans_protons(url, *args, **kwargs):
        if url == aurores_module.PROTONS_URL:
            return []
        return original(url, *args, **kwargs)

    monkeypatch.setattr(
        aurores_module, "_requete_flux_json_robuste", _get_sans_protons, raising=False
    )
    yield


@pytest.fixture(autouse=True)
def _pas_de_x_reel(monkeypatch):
    """Bloque toute requête X/Twitter réelle depuis les tests.

    La source X est optionnelle et n'est activée qu'avec
    X_BEARER_TOKEN ; un test qui oublie son mock ne doit jamais
toucher l'API payante ni consommer le quota de production.
    """
    import requests as requests_module

    _get_original = requests_module.get

    def _get_bloque_x(url, *args, **kwargs):
        url_str = str(url)
        if "api.x.com" in url_str or "api.twitter.com" in url_str:
            raise RuntimeError(
                f"REQUÊTE X RÉELLE BLOQUÉE dans un test ({url_str[:90]}…). "
                "Mocke x_source.requests.get dans ce test."
            )
        return _get_original(url, *args, **kwargs)

    monkeypatch.setattr(requests_module, "get", _get_bloque_x, raising=False)
    yield


@pytest.fixture(autouse=True)
def _bdd_jetable(monkeypatch, tmp_path):
    """Chaque test a sa PROPRE base SQLite (jamais la vraie sentinelle.db).

    Cas d'école du 29/09 : un test a écrasé source_state['cosmos_gw'] de la
    prod → les événements réels auraient été re-annoncés au cron suivant.
    """
    monkeypatch.setattr(db_module, "DB_PATH", tmp_path / "test_sentinelle.db")
    db_module.appliquer_migrations()
    yield


@pytest.fixture(autouse=True)
def _pas_de_tuiles_osm_reelles(monkeypatch):
    """Bloque le téléchargement des tuiles OpenStreetMap (cartes de
    transit, 07/10) : la carte se dessine avec un fond factice dans les
    tests qui en ont besoin (ils re-mokent _recuperer_tuiles eux-mêmes) —
    et les tests de cycle partent SANS carte (repli testé)."""
    from sentinelle.core import carte_transit

    monkeypatch.setattr(
        carte_transit, "_recuperer_tuiles", lambda *a, **k: None, raising=False
    )
    yield


@pytest.fixture(autouse=True)
def _pas_de_webhook_logs(monkeypatch):
    """Le journal silencieux ne doit rien poster non plus."""
    from sentinelle.core import journal_silencieux

    monkeypatch.setattr(journal_silencieux, "_webhook_logs_disponible",
                        lambda: None, raising=False)
    yield


@pytest.fixture(autouse=True)
def _pas_de_tns_reel(monkeypatch):
    """TNS (clé optionnelle du .env) : clé forcée à None (fetch_tns sort
    immédiatement) ET requests.post neutralisé pour l'API TNS (défense en
    profondeur : un test qui oublie son mock ne frappe jamais wis-tns.org).
    Les tests UNITAIRES de fetch_tns re-mokent requests.post eux-mêmes."""
    from sentinelle.modules.cosmos_violent import cosmos_service

    monkeypatch.setattr(cosmos_service.config, "TNS_API_KEY", None, raising=False)

    _post_original = cosmos_service.requests.post

    def _post_bloque_tns(url, *args, **kwargs):
        if "wis-tns.org" in str(url):
            raise RuntimeError("REQUÊTE TNS RÉELLE BLOQUÉE dans un test.")
        return _post_original(url, *args, **kwargs)

    monkeypatch.setattr(cosmos_service.requests, "post",
                        _post_bloque_tns, raising=False)
    yield


@pytest.fixture(autouse=True)
def _pas_de_spacetrack_reel(monkeypatch):
    """Aucun test ne doit ouvrir une session Space-Track réelle.

    Space-Track utilise `requests.Session` (cookie), pas les helpers
    module-level : on neutralise donc `Session.get` et `Session.post`
    pour l'hôte space-track.org uniquement. Les identifiants sont aussi
    vidés par défaut ; un test qui teste le client les repose lui-même.
    """
    import requests as requests_module

    from sentinelle.core.config import config as config_module

    monkeypatch.setattr(config_module, "SPACETRACK_IDENTITY", None, raising=False)
    monkeypatch.setattr(config_module, "SPACETRACK_PASSWORD", None, raising=False)

    _get_original = requests_module.Session.get
    _post_original = requests_module.Session.post

    def _get_bloque(self, url, *args, **kwargs):
        if "space-track.org" in str(url):
            raise RuntimeError(
                f"REQUÊTE SPACE-TRACK RÉELLE BLOQUÉE dans un test ({str(url)[:90]}…). "
                "Mocke creer_session/fetch_tips."
            )
        return _get_original(self, url, *args, **kwargs)

    def _post_bloque(self, url, *args, **kwargs):
        if "space-track.org" in str(url):
            raise RuntimeError(
                f"REQUÊTE SPACE-TRACK RÉELLE BLOQUÉE dans un test ({str(url)[:90]}…). "
                "Mocke creer_session."
            )
        return _post_original(self, url, *args, **kwargs)

    monkeypatch.setattr(requests_module.Session, "get", _get_bloque, raising=False)
    monkeypatch.setattr(requests_module.Session, "post", _post_bloque, raising=False)
    yield
