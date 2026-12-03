"""Protection APOD (P08 final) — livraison confirmée, incertaine ou échouée.

Aucun webhook réel, aucun réseau : `requests.post` est toujours remplacé.
Ces tests incarnent la demande du superviseur : un timeout, une erreur
réseau ambiguë, un 5xx ou un 200 illisible ne doivent JAMAIS être rejoués
immédiatement — même si le texte du payload a changé entre deux cycles —
tandis qu'un 4xx certain reste rejouable.
"""

import asyncio
import threading

import pytest

from sentinelle.core import discord_sender as ds
from sentinelle.modules.apod import apod_service as svc
from sentinelle.modules.apod import main as apod_main

URL = "https://discord.com/api/webhooks/12345/faux"
URL_B = "https://discord.com/api/webhooks/67890/autre"


@pytest.fixture(autouse=True)
def _gardes_propres(monkeypatch):
    ds._reinitialiser_garde_fous()
    monkeypatch.setattr(svc, "LIVRAISON_INCERTAINE", None, raising=False)
    yield
    ds._reinitialiser_garde_fous()


class _Reponse:
    def __init__(self, status_code: int, payload=None, contenu: bytes = b"{}"):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        self.content = contenu

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


def _payload(date_apod: str, titre: str = "Image du jour") -> dict:
    ref = date_apod.replace("-", "")
    return {
        "title": titre,
        "description": "résumé français",
        "footer": {"text": f"SENTINELLE SPATIALE · Réf. APD-{ref}-GEN"},
    }


def _installer(monkeypatch, reponses):
    """Remplace requests.post ; journalise chaque appel réel simulé."""
    appels = []

    def faux_post(url, json=None, timeout=None, **kwargs):
        appels.append({"url": url, "payload": json})
        index = min(len(appels) - 1, len(reponses) - 1)
        reponse = reponses[index]
        if isinstance(reponse, Exception):
            raise reponse
        return reponse

    monkeypatch.setattr(svc.requests, "post", faux_post)
    return appels


def test_un_timeout_est_incertain_et_une_correction_ne_rejoue_pas(monkeypatch):
    appels = _installer(monkeypatch, [svc.requests.exceptions.Timeout()])

    assert asyncio.run(svc.send_payload(_payload("2026-11-29", "v1"), URL)) == (
        False,
        None,
    )
    assert svc.LIVRAISON_INCERTAINE is True

    # Même date, texte corrigé : la clé métier ne change pas.
    assert asyncio.run(
        svc.send_payload(_payload("2026-11-29", "v2 corrigée"), URL)
    ) == (False, None)
    assert len(appels) == 1
    assert svc.LIVRAISON_INCERTAINE is True


def test_un_5xx_ambigu_bloque_le_rejeu_de_la_meme_date(monkeypatch):
    appels = _installer(monkeypatch, [_Reponse(503, contenu=b"erreur")])

    assert asyncio.run(svc.send_payload(_payload("2026-11-29", "v1"), URL)) == (
        False,
        None,
    )
    assert svc.LIVRAISON_INCERTAINE is True
    assert asyncio.run(
        svc.send_payload(_payload("2026-11-29", "v2 corrigée"), URL)
    ) == (False, None)
    assert len(appels) == 1


def test_une_reponse_200_illisible_est_incertaine(monkeypatch):
    appels = _installer(
        monkeypatch,
        [_Reponse(200, payload=ValueError("corps non JSON"), contenu=b"<html>")],
    )

    assert asyncio.run(svc.send_payload(_payload("2026-11-29"), URL)) == (
        False,
        None,
    )
    assert svc.LIVRAISON_INCERTAINE is True
    assert len(appels) == 1


def test_un_4xx_est_un_echec_certain_et_reste_rejouable(monkeypatch):
    appels = _installer(
        monkeypatch,
        [_Reponse(403, contenu=b"forbidden"), _Reponse(200, {"id": "55"})],
    )

    assert asyncio.run(svc.send_payload(_payload("2026-11-29"), URL)) == (
        False,
        None,
    )
    assert svc.LIVRAISON_INCERTAINE is False

    # Échec certain : la réservation est libérée, un nouvel essai est permis.
    assert asyncio.run(svc.send_payload(_payload("2026-11-29"), URL)) == (
        True,
        "55",
    )
    assert len(appels) == 2
    assert svc.LIVRAISON_INCERTAINE is False


def test_deux_dates_apod_ne_partagent_pas_l_incertitude(monkeypatch):
    appels = _installer(
        monkeypatch,
        [svc.requests.exceptions.Timeout(), _Reponse(200, {"id": "2"})],
    )

    assert asyncio.run(svc.send_payload(_payload("2026-11-28", "A"), URL)) == (
        False,
        None,
    )
    assert asyncio.run(svc.send_payload(_payload("2026-11-29", "B"), URL)) == (
        True,
        "2",
    )
    assert len(appels) == 2


def test_deux_destinations_ne_partagent_pas_l_incertitude(monkeypatch):
    appels = _installer(
        monkeypatch,
        [svc.requests.exceptions.Timeout(), _Reponse(200, {"id": "3"})],
    )

    assert asyncio.run(svc.send_payload(_payload("2026-11-29"), URL)) == (
        False,
        None,
    )
    assert asyncio.run(svc.send_payload(_payload("2026-11-29"), URL_B)) == (
        True,
        "3",
    )
    assert len(appels) == 2


def test_un_retry_after_long_est_abandonne_sans_sommeil(monkeypatch):
    appels = _installer(monkeypatch, [_Reponse(429, {"retry_after": 3600})])

    async def _sommeil_interdit(secondes):
        raise AssertionError("aucun sommeil long ne doit immobiliser le scheduler")

    monkeypatch.setattr(svc.asyncio, "sleep", _sommeil_interdit)

    assert asyncio.run(svc.send_payload(_payload("2026-11-29"), URL)) == (
        False,
        None,
    )
    assert len(appels) == 1
    assert svc.LIVRAISON_INCERTAINE is False
    # Refus temporaire certain : la date doit tout de même être retentée.
    assert svc.LIVRAISON_REPORTEE is True
    assert ds._attente_restante(URL) > 0


def test_un_retry_after_court_puis_un_succes(monkeypatch):
    appels = _installer(
        monkeypatch,
        [_Reponse(429, {"retry_after": 2}), _Reponse(200, {"id": "9"})],
    )
    sommeils = []

    async def _sommeil_court(secondes):
        sommeils.append(secondes)

    monkeypatch.setattr(svc.asyncio, "sleep", _sommeil_court)

    assert asyncio.run(svc.send_payload(_payload("2026-11-29"), URL)) == (
        True,
        "9",
    )
    assert sommeils == [2.0]
    assert len(appels) == 2
    assert svc.LIVRAISON_INCERTAINE is False


def test_un_rejeu_concurrent_est_refuse_sans_reseau(monkeypatch):
    debut = threading.Event()
    libere = threading.Event()
    appels = []

    def faux_post(url, json=None, timeout=None, **kwargs):
        appels.append(url)
        debut.set()
        assert libere.wait(10)
        return _Reponse(200, {"id": "1"})

    monkeypatch.setattr(svc.requests, "post", faux_post)
    payload = _payload("2026-11-29")
    resultat = {}

    def premier_envoi():
        resultat["valeur"] = asyncio.run(svc.send_payload(payload, URL))

    fil = threading.Thread(target=premier_envoi)
    fil.start()
    try:
        assert debut.wait(5)
        assert asyncio.run(svc.send_payload(payload, URL)) == (False, None)
        assert len(appels) == 1
    finally:
        libere.set()
        fil.join(10)
    assert not fil.is_alive()
    assert resultat["valeur"] == (True, "1")


def test_une_exception_inattendue_libere_la_reservation(monkeypatch):
    def faux_post(url, json=None, timeout=None, **kwargs):
        raise RuntimeError("panne inattendue")

    monkeypatch.setattr(svc.requests, "post", faux_post)

    with pytest.raises(RuntimeError):
        asyncio.run(svc.send_payload(_payload("2026-11-29"), URL))
    assert ds._ENVOIS_EN_COURS == {}
    assert len(ds._LIVRAISONS_INCERTAINES) == 1
    assert svc.LIVRAISON_INCERTAINE is True


def test_une_reponse_204_est_une_confirmation(monkeypatch):
    appels = _installer(monkeypatch, [_Reponse(204, contenu=b"")])

    assert asyncio.run(svc.send_payload(_payload("2026-11-29"), URL)) == (
        True,
        None,
    )
    assert len(appels) == 1
    assert svc.LIVRAISON_INCERTAINE is False


def test_l_identite_apod_vient_de_la_date_et_de_la_destination():
    assert svc._identite_apod(_payload("2026-11-29")) == "apod:20261129"
    assert svc._identite_apod(
        {"description": "https://apod.nasa.gov/apod/ap261129.html"}
    ) == "apod:2026-11-29"
    assert svc._identite_apod({"title": "sans date"}) is None

    empreinte = ds.empreinte_livraison(
        "apod", "apod:20261129", webhook_url=URL
    )
    assert empreinte != ds.empreinte_livraison(
        "apod", "apod:20261129", webhook_url=URL_B
    )
    assert empreinte != ds.empreinte_livraison(
        "apod", "apod:20261128", webhook_url=URL
    )


def _preparer_module(monkeypatch, causes, incertaine, reportee=False):
    monkeypatch.setattr(apod_main, "import_json_history", lambda: None)
    monkeypatch.setattr(apod_main, "already_sent_db", lambda date: False)
    monkeypatch.setattr(apod_main, "note_retard", lambda *a, **k: None)
    monkeypatch.setattr(apod_main.config, "get_webhook", lambda categorie: URL)

    async def faux_fetch(date=None):
        return {
            "date": "2026-11-29",
            "title": "Image",
            "explanation": "Explication",
            "media_type": "image",
            "url": "https://exemple.invalid/image.jpg",
            "hdurl": "https://exemple.invalid/image.jpg",
        }

    monkeypatch.setattr(apod_main, "fetch_apod", faux_fetch)

    async def faux_process(**kwargs):
        apod_main.apod_service.ENVOI_ECHOUE = True
        apod_main.apod_service.TRADUCTION_INDISPONIBLE = False
        apod_main.apod_service.LIVRAISON_INCERTAINE = incertaine
        apod_main.apod_service.LIVRAISON_REPORTEE = reportee
        return None

    monkeypatch.setattr(apod_main, "process_apod", faux_process)
    monkeypatch.setattr(
        apod_main, "_gerer_echec_api",
        lambda date, cause="injoignable": causes.append(cause),
    )

    from sentinelle.core import superviseur

    monkeypatch.setattr(superviseur, "noter_execution", lambda *a, **k: None)


def test_une_livraison_incertaine_arme_le_retry_borne(monkeypatch):
    causes = []
    _preparer_module(monkeypatch, causes, incertaine=True)

    assert asyncio.run(
        apod_main.run_apod_module(dry_run=False, date="2026-11-29")
    ) is False
    assert causes == ["livraison"]


def test_un_429_abandonne_arme_le_meme_retry_borne(monkeypatch):
    causes = []
    _preparer_module(monkeypatch, causes, incertaine=False, reportee=True)

    assert asyncio.run(
        apod_main.run_apod_module(dry_run=False, date="2026-11-29")
    ) is False
    assert causes == ["livraison"]


def test_un_echec_certain_n_arme_pas_le_retry_de_livraison(monkeypatch):
    causes = []
    _preparer_module(monkeypatch, causes, incertaine=False)

    assert asyncio.run(
        apod_main.run_apod_module(dry_run=False, date="2026-11-29")
    ) is False
    assert causes == []
