"""Tests de la raison d'échec officielle lue sur X.

Retour réel 15/11 : le message Vulcan VC6L / Amazon Leo est parti
« Failure » sans champ Détails, LL2 renvoyant `failreason=""`. Le chemin
X est optionnel (X_BEARER_TOKEN absent = repli LL2) et ne doit JAMAIS
inventer une cause : le texte affiché est celui du post officiel.
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest

from sentinelle.core import database as db


def _reponse(payload, status=200):
    resp = MagicMock()
    resp.status_code = status
    resp.json.return_value = payload
    resp.raise_for_status.return_value = None
    return resp


def _detail_vulcan(net: str, failreason: str = "") -> dict:
    return {
        "id": "ll2-vulcan-x",
        "name": "Vulcan VC6L | Amazon Leo (LV-01)",
        "net": net,
        "status": {"abbrev": "Failure", "name": "Launch Failure"},
        "failreason": failreason,
        "launch_service_provider": {"name": "United Launch Alliance"},
        "rocket": {"configuration": {"full_name": "Vulcan VC6L"}},
        "mission": {"name": "Amazon Leo (LV-01)", "type": "Communications"},
        "pad": {"name": "SLC-41", "location": {"name": "Cape Canaveral, FL, USA"}},
    }


def _tweet_vulcan(created: str) -> dict:
    return {
        "id": "2122000000000000001",
        "author_id": "42",
        "created_at": created,
        "text": (
            "Vulcan VC6L | Amazon Leo update:\n"
            "The mission failed during first-stage ascent due to a nozzle anomaly. "
            "More: https://t.co/abc"
        ),
        "entities": {
            "urls": [
                {
                    "url": "https://t.co/abc",
                    "expanded_url": "https://www.ulalaunch.com/missions/leo-1",
                }
            ]
        },
    }


def _payload_x(tweet: dict, handle: str = "ulalaunch") -> dict:
    return {
        "data": [tweet],
        "includes": {"users": [{"id": tweet["author_id"], "username": handle}]},
    }


def _preparer_resultat(monkeypatch, failreason: str = ""):
    """Poste le résultat initial et retourne (event_id, net, detail, envois)."""
    from sentinelle.modules.lancements import launch_service as ls

    envois = []

    def _envoyer(cat, payload, event_id, palier):
        envois.append((palier, payload))
        db.enregistrer_message_discord(event_id, palier, "msg-resultat", cat)
        return True

    monkeypatch.setattr(ls, "_envoyer_embed", _envoyer)
    net = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    detail = _detail_vulcan(net, failreason)
    event_id = db.creer_event(
        categorie="lancements",
        titre=detail["name"],
        sous_categorie="ula",
        description="{}",
        date_evenement=net,
        statut="a_venir",
        donnees_brutes={"external_id": detail["id"], "net": net},
        source="ll2",
        external_id=detail["id"],
    )
    monkeypatch.setattr(ls.requests, "get", lambda *a, **k: _reponse(detail))
    assert ls._traiter_resultats(dry_run=False) == 1
    return event_id, net, detail, envois


def _edition_capturee(monkeypatch):
    from sentinelle.modules.lancements import launch_service as ls

    editions = []

    async def _edit(cat, msg_id, payload, **kwargs):
        # `diagnostic` (G02-B3) est accepté sans être interprété ici.
        editions.append((msg_id, payload))
        return True

    monkeypatch.setattr(ls.discord_sender, "edit_embed", _edit)
    return editions


def test_raison_x_edite_le_resultat_existant_sans_repost(monkeypatch):
    from sentinelle.modules.lancements import launch_service as ls

    event_id, net, detail, envois = _preparer_resultat(monkeypatch)
    editions = _edition_capturee(monkeypatch)
    monkeypatch.setenv("X_BEARER_TOKEN", "jeton-de-test")

    appels = []
    tweet = _tweet_vulcan((datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat())

    def _get(url, *args, **kwargs):
        appels.append((str(url), kwargs.get("headers", {})))
        assert "api.x.com" in str(url)
        return _reponse(_payload_x(tweet))

    monkeypatch.setattr(ls.x_source.requests, "get", _get)

    assert ls._enrichir_details_echecs(False, [detail]) == 1
    assert len(envois) == 1                       # aucun nouvel envoi
    assert editions[0][0] == "msg-resultat"       # édition en place
    champs = editions[0][1].get("fields", [])
    valeur = next(f["value"] for f in champs if "Détails" in f["name"])
    assert "Raison officielle (X)" in valeur
    assert "failed during first-stage ascent" in valeur
    assert "due to a nozzle anomaly" in valeur
    assert "https://x.com/ulalaunch/status/2122000000000000001" in valeur
    assert "https://www.ulalaunch.com/missions/leo-1" in valeur
    assert "\n" in valeur                          # multiligne conservé
    assert appels[0][1]["Authorization"] == "Bearer jeton-de-test"

    # Deuxième cycle : raison mémorisée, aucun nouvel appel X ni PATCH.
    assert ls._enrichir_details_echecs(False, [detail]) == 0
    assert len(editions) == 1
    assert len(appels) == 1
    assert db.get_event(event_id)["statut"] == "termine"


def test_sans_jeton_x_repli_ll2_sans_appel_x(monkeypatch):
    from sentinelle.modules.lancements import launch_service as ls

    event_id, _net, detail, envois = _preparer_resultat(monkeypatch)
    editions = _edition_capturee(monkeypatch)
    monkeypatch.delenv("X_BEARER_TOKEN", raising=False)

    def _get(url, *args, **kwargs):
        if "api.x.com" in str(url):
            raise AssertionError("aucun appel X sans jeton")
        raise AssertionError("LL2 ne doit pas être appelé par l'enrichissement")

    monkeypatch.setattr(ls.x_source.requests, "get", _get)
    tardif = dict(detail)
    tardif["failreason"] = "Perte du premier étage pendant la montée"

    assert ls._enrichir_details_echecs(False, [tardif]) == 1
    assert len(envois) == 1
    assert len(editions) == 1
    valeur = next(
        f["value"] for f in editions[0][1]["fields"] if "Détails" in f["name"]
    )
    assert "Perte du premier étage" in valeur
    assert "Raison officielle (X)" not in valeur
    assert db.get_event(event_id)["id"] == event_id


def test_x_indisponible_repli_ll2(monkeypatch):
    """Post supprimé / API X indisponible : on ne fabrique rien, LL2 décide."""
    from sentinelle.modules.lancements import launch_service as ls

    _event_id, _net, detail, envois = _preparer_resultat(monkeypatch)
    editions = _edition_capturee(monkeypatch)
    monkeypatch.setenv("X_BEARER_TOKEN", "jeton-de-test")

    def _get(url, *args, **kwargs):
        assert "api.x.com" in str(url)
        return _reponse({"errors": [{"title": "Not Found Error"}]}, status=404)

    monkeypatch.setattr(ls.x_source.requests, "get", _get)
    tardif = dict(detail)
    tardif["failreason"] = "Anomalie du moteur pendant l'ascension"

    assert ls._enrichir_details_echecs(False, [tardif]) == 1
    assert len(envois) == 1
    valeur = next(
        f["value"] for f in editions[0][1]["fields"] if "Détails" in f["name"]
    )
    assert "Anomalie du moteur" in valeur
    assert "Raison officielle (X)" not in valeur


def test_x_sans_cause_explicite_ne_remplit_pas_details(monkeypatch):
    """Un post officiel qui ne dit que « anomalie en cours d'analyse » ne
    doit pas être présenté comme une cause ; Détails reste inchangé."""
    from sentinelle.modules.lancements import launch_service as ls

    _event_id, _net, detail, envois = _preparer_resultat(monkeypatch)
    editions = _edition_capturee(monkeypatch)
    monkeypatch.setenv("X_BEARER_TOKEN", "jeton-de-test")
    tweet = {
        "id": "2122000000000000002",
        "author_id": "42",
        "created_at": (datetime.now(timezone.utc) - timedelta(minutes=20)).isoformat(),
        "text": "Vulcan VC6L | Amazon Leo: we are aware of an anomaly and are investigating.",
    }

    def _get(url, *args, **kwargs):
        return _reponse(_payload_x(tweet))

    monkeypatch.setattr(ls.x_source.requests, "get", _get)

    assert ls._enrichir_details_echecs(False, [detail]) == 0
    assert len(envois) == 1
    assert editions == []


def test_x_retrouve_un_resultat_sorti_de_la_liste_ll2(monkeypatch):
    """Après 24 h, le tir n'est plus dans `/upcoming` : la fiche normalisée
    stockée au moment du résultat doit suffire pour interroger X et éditer
    le message existant. C'est le cas du Vulcan si le jeton arrive plus tard."""
    from sentinelle.modules.lancements import launch_service as ls

    now = datetime.now(timezone.utc)
    net = (now - timedelta(hours=30)).isoformat()
    stocke = ls.normaliser(_detail_vulcan(net))
    assert stocke["status"] == "Failure"

    event_id = db.creer_event(
        categorie="lancements",
        titre=stocke["mission_name"],
        sous_categorie="ula",
        description="{}",
        date_evenement=net,
        statut="termine",
        donnees_brutes=stocke,
        source="ll2",
        external_id=stocke["external_id"],
    )
    db.enregistrer_message_discord(event_id, "resultat", "msg-stocke", "lancements")
    editions = _edition_capturee(monkeypatch)
    monkeypatch.setenv("X_BEARER_TOKEN", "jeton-de-test")

    tweet = _tweet_vulcan((now - timedelta(minutes=20)).isoformat())

    def _get(url, *args, **kwargs):
        assert "api.x.com" in str(url)
        return _reponse(_payload_x(tweet))

    monkeypatch.setattr(ls.x_source.requests, "get", _get)

    assert ls._enrichir_details_echecs(False, []) == 1
    assert editions[0][0] == "msg-stocke"
    valeur = next(
        f["value"] for f in editions[0][1]["fields"] if "Détails" in f["name"]
    )
    assert "Raison officielle (X)" in valeur
    assert "nozzle anomaly" in valeur
    assert "https://x.com/ulalaunch/status/2122000000000000001" in valeur



def test_parse_multiligne_et_lien_developpe():
    from sentinelle.modules.lancements import x_source

    tweet = _tweet_vulcan("2026-11-15T19:00:00Z")
    texte = x_source._formater_raison(tweet, "ulalaunch")
    assert texte.startswith("Raison officielle (X) : ")
    assert "\n" in texte
    assert "https://www.ulalaunch.com/missions/leo-1" in texte
    assert "https://t.co/abc" not in texte
    assert len(texte) <= 1000


def test_compte_officiel_et_tokens_mission():
    from sentinelle.modules.lancements import x_source

    assert x_source.compte_officiel("United Launch Alliance") == "ulalaunch"
    assert x_source.compte_officiel("SpaceX") == "SpaceX"
    assert x_source.compte_officiel("Rocket Lab") == "RocketLab"
    assert x_source.compte_officiel("Opérateur inconnu") is None
    tokens = x_source._tokens_mission(_detail_vulcan("2026-11-15T17:40:30Z"))
    assert "vulcan" in tokens and "amazon" in tokens and "lv01" in tokens


@pytest.mark.parametrize("texte", [
    "Vulcan VC6L: the launch failed due to a nozzle anomaly.",
    "Vulcan VC6L: anomaly during first-stage ascent.",
])
def test_detection_raison_officielle(texte):
    from sentinelle.modules.lancements import x_source

    data = _detail_vulcan("2026-11-15T17:40:30Z")
    tweet = {
        "id": "2122000000000000003",
        "created_at": "2026-11-15T19:30:00Z",
        "text": texte,
    }
    assert x_source._choisir_raison([tweet], data) is not None
