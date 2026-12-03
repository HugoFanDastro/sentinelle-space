"""
Sentinelle Spatiale · Retry auto APOD (demande 01/10)

« On attend pas demain 21h » : quand l'API NASA est en panne (HTTP 500
continu le 01/10 depuis 15h10), l'APOD doit se retenter TOUT SEUL toutes
les 30 min avec la DATE épinglée, alerter #logs au 1ᵉʳ échec (avec le
code HTTP), et abandonner proprement après 12 tentatives.
"""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from sentinelle.modules.apod import main as apod_main
from sentinelle.modules.apod import apod_service as svc


@pytest.fixture(autouse=True)
def _cle_gemini_fictive(monkeypatch):
    """Le test ne dépend ni de la clé Gemini ni du .env du poste."""
    monkeypatch.setenv("GEMINI_API_KEY", "cle-gemini-fictive-tests")
    from sentinelle.core.config import config

    monkeypatch.setitem(
        config.WEBHOOKS, "apod", "https://discord.com/api/webhooks/000/apod-fictif"
    )
    monkeypatch.setitem(
        config.WEBHOOKS, "logs", "https://discord.com/api/webhooks/000/logs-fictif"
    )


def _fetch_ko():
    async def _fake(date=None):
        return None          # échec API (RequestException)

    return _fake


def _patch_fetch_ko():
    """Patch le nom UTILISÉ par run_apod_module (apod_main.fetch_apod,
    importé via from-import) — pas apod_service.fetch_apod sinon les
    tests tapent la vraie API NASA (lente + résultat dépendant du réseau,
    cf. flakiness du premier run). Grave aussi l'erreur 500 simulée."""
    svc.DERNIERE_ERREUR_API = (
        "500 Server Error: Internal Server Error for url: "
        "https://api.nasa.gov/planetary/apod (simulé)"
    )
    return patch.object(apod_main, "fetch_apod", _fetch_ko())


def _post_logs(appels):
    """Patch requests.post pour capter TOUS les posts #logs (les miens ET
    ceux du superviseur — on filtrera par gravité)."""

    def _fake_post(url, json=None, timeout=10):
        appels.append((url, json))
        class _Resp:
            status_code = 204
        return _Resp()

    return _fake_post


def _mes_alertes(appels):
    """Mes alertes (log_embed gravité 🔴 PANNE API / 🟠 API DÉGRADÉE /
    🛑 ABANDON), pas celles du superviseur (« échecs consécutifs »)."""
    trouves = []
    for _url, payload in appels:
        brut = json.dumps(payload, ensure_ascii=False)
        if "PANNE API" in brut or "ABANDON" in brut or "DÉGRADÉE" in brut:
            trouves.append(brut)
    return trouves


def _scheduler_factice(jobs=None):
    """Faux scheduler actif qui capture les one-shots planifiés.

    Sous-classe AlertScheduler (planifier_retry vérifie le isinstance).
    """
    from sentinelle.core import scheduler as sched_mod

    captures = jobs if jobs is not None else []

    class _Inner:
        running = True

    class _Fake(sched_mod.AlertScheduler):
        def __init__(self):
            pass

        scheduler = _Inner()

        @staticmethod
        def get_job(job_id):
            return None      # jamais « déjà en attente » (sauf test dédié)

        @staticmethod
        def schedule_one_time_task(module_name, task_func, run_at, task_id):
            captures.append({"module": module_name, "func": task_func,
                             "run_at": run_at, "id": task_id})

    return _Fake(), captures


def _etat_retry_propre():
    """Vide l'état retry:apod-<aujourd'hui> entre deux scénarios."""
    from sentinelle.core import database as db
    from sentinelle.core.retry_manager import _nettoyer_retard

    today = datetime.now(timezone.utc).date().isoformat()
    _nettoyer_retard(f"apod-{today.replace('-', '')}")
    conn = db.get_connection()
    conn.execute(
        "DELETE FROM source_state WHERE module LIKE 'retry:apod-%'"
    )
    conn.commit()
    conn.close()


def test_premier_echec_alerte_logs_et_retry_planifie(monkeypatch):
    """1ᵉʳ échec API : alerte #logs AVEC le code HTTP + retry planifié à
    +30 min avec la date épinglée (la clé de tout : pas d'image perdue)."""
    _etat_retry_propre()
    appels = []
    sched, captures = _scheduler_factice()
    monkeypatch.setattr(
        "sentinelle.core.scheduler.SCHEDULER_ACTIF", sched
    )
    monkeypatch.setattr("requests.post", _post_logs(appels))

    with _patch_fetch_ko():
        assert asyncio.run(apod_main.run_apod_module(dry_run=False)) is False

    alertes = _mes_alertes(appels)
    assert len(alertes) == 1, appels
    assert "injoignable" in alertes[0]
    assert "500" in alertes[0]             # le code HTTP est mentionné
    assert "automatiquement" in alertes[0]

    assert len(captures) == 1
    assert captures[0]["id"].startswith("retry_apod-")


def test_retry_epingle_la_date_du_jour(monkeypatch):
    """Le job de retry rappelle run_apod avec la DATE du jour épinglée —
    même s'il s'exécute après minuit (l'API renverrait sinon le lendemain)."""
    _etat_retry_propre()
    appels = []
    sched, captures = _scheduler_factice()
    monkeypatch.setattr("sentinelle.core.scheduler.SCHEDULER_ACTIF", sched)
    monkeypatch.setattr("requests.post", _post_logs(appels))

    import sentinelle.main as main_entry

    appels_module = []
    monkeypatch.setitem(
        main_entry.MODULES, "apod",
        lambda date=None, dry_run=False: appels_module.append((date, dry_run)),
    )

    with _patch_fetch_ko():
        asyncio.run(apod_main.run_apod_module(dry_run=False))

    task_func = captures[0]["func"]
    task_func()
    today = datetime.now(timezone.utc).date().isoformat()
    assert appels_module == [(today, False)]


def test_deuxieme_echec_sans_nouvelle_alerte_logs(monkeypatch):
    """Pendant une panne, PAS de spam : l'alerte #logs part au 1ᵉʳ échec,
    les suivants re-planifient en silence."""
    _etat_retry_propre()
    appels = []
    sched, captures = _scheduler_factice()
    monkeypatch.setattr("sentinelle.core.scheduler.SCHEDULER_ACTIF", sched)
    monkeypatch.setattr("requests.post", _post_logs(appels))

    with _patch_fetch_ko():
        asyncio.run(apod_main.run_apod_module(dry_run=False))
        asyncio.run(apod_main.run_apod_module(dry_run=False))
        asyncio.run(apod_main.run_apod_module(dry_run=False))

    assert len(_mes_alertes(appels)) == 1         # une seule alerte
    assert len(captures) == 3                     # mais 3 retries planifiés


def test_abandon_apres_cap_avec_alerte_finale(monkeypatch):
    """12 tentatives (6 h) → abandon alerté, PLUS AUCUN retry planifié."""
    _etat_retry_propre()
    appels = []
    sched, captures = _scheduler_factice()
    monkeypatch.setattr("sentinelle.core.scheduler.SCHEDULER_ACTIF", sched)
    monkeypatch.setattr("requests.post", _post_logs(appels))

    today = datetime.now(timezone.utc).date().isoformat()
    retry_id = f"apod-{today.replace('-', '')}"
    from sentinelle.core import retry_manager as rm

    for _ in range(apod_main.RETRY_APOD_MAX):
        rm.compteur_increment(retry_id, datetime.now(timezone.utc).isoformat())

    with _patch_fetch_ko():
        asyncio.run(apod_main.run_apod_module(dry_run=False))

    assert len(captures) == 0                     # plus rien n'est planifié
    alertes = _mes_alertes(appels)
    assert len(alertes) == 1
    assert "abandon" in alertes[0]
    assert today in alertes[0]


def test_abandon_figre_la_chaine_plus_rien_apres(monkeypatch):
    """Retour 02/10 (flood ABANDON ×5) : après le cap, la chaîne est
    FERMÉE (flag `abandon`, plus de `prevu`) — reprendre_retries_en_attente
    ne la re-planifie plus et tout nouvel échec (rattrapage, redéploiement)
    est silencieux. L'ancien abandon laissait l'état intact : chaque
    redémarrage ré-armait la chaîne et re-postait l'alerte (boots 07h54 →
    10h11 UTC + les 2 redéploiements du matin)."""
    _etat_retry_propre()
    appels = []
    sched, captures = _scheduler_factice()
    monkeypatch.setattr("sentinelle.core.scheduler.SCHEDULER_ACTIF", sched)
    monkeypatch.setattr("requests.post", _post_logs(appels))

    from sentinelle.core import retry_manager as rm

    today = datetime.now(timezone.utc).date().isoformat()
    retry_id = f"apod-{today.replace('-', '')}"
    for _ in range(apod_main.RETRY_APOD_MAX):
        rm.compteur_increment(retry_id, datetime.now(timezone.utc).isoformat())

    with _patch_fetch_ko():
        asyncio.run(apod_main.run_apod_module(dry_run=False))   # abandon

    info = rm.retard_annonce(retry_id)
    assert info.get("abandon") is True
    assert not info.get("prevu")            # plus rien à reprendre
    assert rm.reprendre_retries_en_attente() == 0   # pas de re-arme au boot

    # Nouvel échec (replay rattrapage, redéploiement) : SILENCE total
    appels.clear()
    captures.clear()
    with _patch_fetch_ko():
        asyncio.run(apod_main.run_apod_module(dry_run=False))
    assert _mes_alertes(appels) == []
    assert captures == []


def test_pas_de_retry_en_dry_run(monkeypatch):
    """Dry-run : ni alerte, ni planification (5.2.1)."""
    _etat_retry_propre()
    appels = []
    sched, captures = _scheduler_factice()
    monkeypatch.setattr("sentinelle.core.scheduler.SCHEDULER_ACTIF", sched)
    monkeypatch.setattr("requests.post", _post_logs(appels))

    with _patch_fetch_ko():
        assert asyncio.run(apod_main.run_apod_module(dry_run=True)) is False

    assert appels == [] and captures == []


def test_payload_degrade_declenche_chaine_retry(monkeypatch):
    """API NASA qui répond HTTP 200 avec la page générique « NASA SCIENCE »
    (incident 30/09 ET 01/10 22h51) : MÊME chaîne de retry que la panne —
    « on attend pas demain 21h ». 1ᵉʳ échec → alerte 🟠 API DÉGRADÉE +
    retry planifié 30 min, date épinglée."""
    _etat_retry_propre()
    appels = []
    sched, captures = _scheduler_factice()
    monkeypatch.setattr("sentinelle.core.scheduler.SCHEDULER_ACTIF", sched)
    monkeypatch.setattr("requests.post", _post_logs(appels))
    svc.DERNIERE_ERREUR_API = None   # HTTP 200 → pas d'exception requests

    async def _fake_degrade(date=None):
        return {}                     # page générique détectée par fetch_apod

    with patch.object(apod_main, "fetch_apod", _fake_degrade):
        assert asyncio.run(apod_main.run_apod_module(dry_run=False)) is False

    alertes = _mes_alertes(appels)
    assert len(alertes) == 1, appels
    assert "DÉGRADÉE" in alertes[0]
    assert "NASA SCIENCE" in alertes[0]

    assert len(captures) == 1
    assert captures[0]["id"].startswith("retry_apod-")

    # 2ᵉ échec dégradé : silencieux, mais la chaîne continue
    with patch.object(apod_main, "fetch_apod", _fake_degrade):
        asyncio.run(apod_main.run_apod_module(dry_run=False))
    assert len(_mes_alertes(appels)) == 1
    assert len(captures) == 2


def test_reprise_apres_redemarrage(monkeypatch):
    """Un échec survenu pendant un arrêt du service est REPRIS au
    démarrage suivant (l'incident du 01/10 19h45 ne se reproduira pas)."""
    _etat_retry_propre()
    from sentinelle.core import retry_manager as rm

    prevu = datetime.now(timezone.utc) + timedelta(minutes=5)
    rm.compteur_increment("apod-20261001", prevu.isoformat())

    sched, captures = _scheduler_factice()
    monkeypatch.setattr("sentinelle.core.scheduler.SCHEDULER_ACTIF", sched)

    # Fix 01/10 (T+6) : la reprise RÉ-ÉPINGLE la date (kwargs réappliqués)
    # — un retry repris après minuit ne doit pas fetcher le jour J+1.
    import sentinelle.main as main_entry

    appels_module = []
    monkeypatch.setitem(
        main_entry.MODULES, "apod",
        lambda date=None, dry_run=False: appels_module.append((date, dry_run)),
    )

    assert rm.reprendre_retries_en_attente() == 1
    assert captures[0]["id"] == "retry_apod-20261001"

    captures[0]["func"]()
    assert appels_module == [("2026-10-01", False)]

    # Rien à reprendre → 0
    _etat_retry_propre()
    assert rm.reprendre_retries_en_attente() == 0


def test_retry_genere_ne_sapplique_pas_a_apod():
    """Le retry générique du superviseur (15 min × 2, sans date) exclut
    l'APOD : une seule chaîne, celle qui épingle la date."""
    from sentinelle.core import superviseur

    assert superviseur._proposer_retry_auto("apod", {"retries_auto": {}}) is None


# ── Rattrapage de backlog (demande 02/10) ──────────────────────

def _apod_valide(date: str) -> dict:
    return {
        "date": date,
        "title": f"APOD {date}",
        "explanation": "Texte d'explication.",
        "media_type": "image",
        "url": f"https://apod.nasa.gov/apod/image/{date}.jpg",
        "hdurl": f"https://apod.nasa.gov/apod/image/{date}.jpg",
    }


def _jour(n: int) -> str:
    """Date UTC il y a n jours (YYYY-MM-DD) — le référentiel des APOD.

    Les dates d'APOD viennent de la NASA (date américaine) et le module
    raisonne en UTC pour « aujourd'hui » ; le décompte en jours de la note
    de retard, lui, est en Europe/Paris. Ces deux référentiels divergent
    de 2 h par jour (00h00-02h00 Paris) : c'est pourquoi les tests ne
    doivent PAS figer « 1 jour » / « 2 jours », mais le CALCULER via
    `_jours_de_retard_attendus()` (constaté le 03/10 à 00h25).
    """
    return (datetime.now(timezone.utc) - timedelta(days=n)).date().isoformat()


def _jours_de_retard_attendus(n: int) -> int:
    """Nombre de jours que la note doit annoncer, selon la règle de prod."""
    from zoneinfo import ZoneInfo

    d = datetime.strptime(_jour(n), "%Y-%m-%d").date()
    return (datetime.now(ZoneInfo("Europe/Paris")).date() - d).days


def _id(d: str) -> str:
    return f"apod-{d.replace('-', '')}"


def _patch_cycle_reussi(monkeypatch, dates_demandees, payloads):
    """Fetch + process factices, sans réseau ni download média."""
    from sentinelle.modules.apod import archivage

    async def fake_fetch(date=None):
        dates_demandees.append(date)
        return _apod_valide(date or datetime.now(timezone.utc).date().isoformat())

    async def fake_process(date=None, webhook_url="", dry_run=False, ref_id=None, note=None):
        payload = {"title": "APOD", "description": f"Résumé du {date}."}
        # Fix 02/10 : la note de retard est insérée DANS process_apod,
        # AVANT l'envoi — le faux reproduit ce comportement pour que le
        # test reste cohérent avec la production.
        if note:
            payload["note_de_retard"] = note
            payload["description"] += "\n\n" + note
        payloads.append(payload)
        return payload

    monkeypatch.setattr(apod_main, "fetch_apod", fake_fetch)
    monkeypatch.setattr(apod_main, "process_apod", fake_process)
    monkeypatch.setattr(apod_main, "import_json_history", lambda: 0)
    monkeypatch.setattr(archivage, "archiver_media", lambda data: None)
    monkeypatch.setattr(
        apod_main.config, "get_webhook", lambda cat: "https://hook.test/apod"
    )


def test_note_retard_chaine_abandonnee_en_jours():
    """02/10 : une date abandonnée puis livrée tardivement affiche
    « ⏳ Livré avec N jours de retard » (l'ancien chemin levait un
    KeyError sur `prevu` absent d'un abandon → AUCUNE note : le lecteur
    ne savait pas pourquoi l'image arrivait avec 2 jours de retard)."""
    _etat_retry_propre()
    from sentinelle.core import retry_manager as rm

    d = _jour(2)
    rm.marquer_abandon(_id(d), 12)
    note = rm.note_retard(_id(d), date_cible=d)
    n = _jours_de_retard_attendus(2)
    assert note and f"{n} jour{'s' if n > 1 else ''} de retard" in note
    assert "indisponible le" in note
    assert rm.retry_ids_abandonnes() == []      # état nettoyé après livraison

    # sans date fournie, aucune note (rien à comparer) — mais état nettoyé
    rm.marquer_abandon(_id(d), 12)
    assert rm.note_retard(_id(d)) is None


def test_backlog_apod_rattrape_avec_note_de_retard(monkeypatch):
    """Demande 02/10 : dès qu'un APOD repart, les dates abandonnées
    pendant la panne sont livrées avec leur note de retard. Sans ça,
    l'image d'une chaîne abandonnée était perdue à jamais (plus aucun
    retry ne la réveille — c'est le prix du correctif anti-flood)."""
    _etat_retry_propre()
    from sentinelle.core import retry_manager as rm

    rm.marquer_abandon(_id(_jour(1)), 12)       # veille manquée
    dates_demandees, payloads = [], []
    _patch_cycle_reussi(monkeypatch, dates_demandees, payloads)

    assert asyncio.run(apod_main.run_apod_module(dry_run=False)) is True

    # le jour d'abord, PUIS la date manquée (ordre des files)
    # Retour 25/10 : le cycle initial n'appelle PLUS fetch(None) — il
    # épingle lui-même le jour UTC (sinon publication tardive de la
    # NASA = skip silencieux sur la veille).
    assert dates_demandees == [_jour(0), _jour(1)]
    n = _jours_de_retard_attendus(1)
    assert any(f"{n} jour{'s' if n > 1 else ''} de retard" in p["description"]
               for p in payloads)
    # la date livrée quitte le backlog
    assert rm.retry_ids_abandonnes() == []


def test_backlog_ignore_chaines_vivantes_et_dates_livrees():
    """Une chaîne VIVANTE (retry en cours) et une date déjà livrée ne
    sont pas du backlog : le retry s'en charge / l'anti-doublon refuse."""
    _etat_retry_propre()
    from sentinelle.core import retry_manager as rm
    from sentinelle.modules.apod.anti_doublon import mark_as_sent_db

    rm.compteur_increment(_id(_jour(2)), datetime.now(timezone.utc).isoformat())
    rm.marquer_abandon(_id(_jour(3)), 12)
    mark_as_sent_db(_jour(3), "https://x/y.jpg")      # déjà livrée
    rm.marquer_abandon(_id(_jour(5)), 12)             # SEULE candidate
    rm.marquer_abandon(_id(_jour(0)), 12)             # jour courant : exclue

    assert apod_main._dates_manquantes() == [_jour(5)]


def test_backlog_borne_a_trois_par_cycle(monkeypatch):
    """RATTRAPAGE_MAX_PAR_CYCLE : jamais plus de 3 requêtes d'un coup
    (bornes API) — le reste du backlog attend le cycle suivant."""
    _etat_retry_propre()
    from sentinelle.core import retry_manager as rm

    for n in (1, 2, 3, 4, 5):
        rm.marquer_abandon(_id(_jour(n)), 12)
    dates_demandees, payloads = [], []
    _patch_cycle_reussi(monkeypatch, dates_demandees, payloads)

    assert asyncio.run(apod_main.run_apod_module(dry_run=False)) is True
    assert len(dates_demandees) == 1 + apod_main.RATTRAPAGE_MAX_PAR_CYCLE
    # les 3 PLUS ANCIENNES d'abord
    assert dates_demandees[1:] == [_jour(5), _jour(4), _jour(3)]


def test_backlog_dry_run_ne_livre_ni_ne_marque(monkeypatch):
    """Le drain respecte le dry-run : payload construit, rien d'envoyé,
    rien de marqué (5.2.1) — la date reste au backlog."""
    _etat_retry_propre()
    from sentinelle.core import retry_manager as rm
    from sentinelle.modules.apod.anti_doublon import already_sent_db

    rm.marquer_abandon(_id(_jour(1)), 12)
    dates_demandees, payloads = [], []
    _patch_cycle_reussi(monkeypatch, dates_demandees, payloads)

    assert asyncio.run(apod_main.run_apod_module(dry_run=True)) is True
    assert dates_demandees == [_jour(0), _jour(1)]    # jour épinglé + manquée
    assert already_sent_db(_jour(1)) is False          # mais PAS marquée
    assert _id(_jour(1)) in rm.retry_ids_abandonnes()  # toujours au backlog


def test_backlog_echec_restant_silencieux(monkeypatch):
    """Si la date manquée est TOUJOURS dégradée (API pas réparée pour
    elle), le retry la rend silencieuse : pas de nouvelle alerte, la
    date reste au backlog pour le prochain cycle."""
    _etat_retry_propre()
    from sentinelle.core import retry_manager as rm

    d = _jour(1)
    rm.marquer_abandon(_id(d), 12)
    appels = []
    monkeypatch.setattr("requests.post", _post_logs(appels))
    dates_demandees, payloads = [], []
    _patch_cycle_reussi(monkeypatch, dates_demandees, payloads)

    async def fetch_mixte(date=None):
        dates_demandees.append(date)
        if date == d:
            return {}                          # encore le placeholder NASA
        return _apod_valide(date or _jour(0))

    monkeypatch.setattr(apod_main, "fetch_apod", fetch_mixte)

    assert asyncio.run(apod_main.run_apod_module(dry_run=False)) is True
    assert dates_demandees == [_jour(0), d]
    assert _mes_alertes(appels) == []                       # zéro spam
    assert _id(d) in rm.retry_ids_abandonnes()              # toujours en attente


# ════════════════════════════════════════════════════════════════
# NOTE DE RETARD — elle doit être DANS le payload ENVOYÉ
# (bug réel du 02/10/2026)
# ════════════════════════════════════════════════════════════════


def test_note_de_retard_est_dans_le_payload_reellement_envoye():
    """Régression 02/10 : la note « ⏳ Livré avec 1 jour de retard » était
    calculée par main.py APRÈS process_apod() — qui poste l'embed lui-même.
    Résultat : la note partait dans un dict DÉJÀ envoyé, Discord ne la
    voyait JAMAIS, et le rattrapage de backlog (APOD du 01/10 livré le
    02/10) partait sans explication.

    On intercepte le payload au moment exact du POST : il doit contenir le
    champ « ⏳ Retard ».
    """
    from sentinelle.core import retry_manager as rm
    from sentinelle.modules.apod.translation_service import APODTranslationService

    date_apod = "2026-10-01"
    retry_id = f"apod-{date_apod.replace('-', '')}"

    # état « chaîne abandonnée » → c'est ce qui produit la note en JOURS
    rm.marquer_abandon(retry_id, 12)
    assert rm.retard_annonce(retry_id).get("abandon") is True

    apod = {
        "date": date_apod,
        "title": "Harvest Moon with Erupting Mount Etna",
        "explanation": "Photographié en Sicile près de Nicosie…",
        "media_type": "image",
        "url": "https://assets.science.nasa.gov/x/harvest.jpg",
        "hdurl": "https://assets.science.nasa.gov/x/harvest.jpg",
    }
    envoyes = []

    async def faux_send(payload, webhook_url):
        envoyes.append(payload)          # ce que Discord reçoit VRAIMENT
        return True, "999888777666"

    # Fix 03/11 : depuis la migration WP (02/10), l'API legacy repliée
    # renvoie la page générique « NASA Science » pour TOUTES les dates
    # (§ charte) — le fetch INTERNE de process_apod (résolu depuis le
    # globals de apod_service, nom consommateur réel) allait frapper le
    # réseau réel et dégrader le cycle. On pince les DEUX noms avec une
    # vraie coroutine (l'appel est awaité).
    async def faux_fetch(date=None):
        return apod

    with (
        patch.object(apod_main, "fetch_apod", new=faux_fetch),
        patch.object(svc, "fetch_apod", new=faux_fetch),
        patch.object(svc, "send_payload", faux_send),
        patch.object(
            APODTranslationService, "translate_and_summarize",
            return_value={"summary_fr": "Pleine lune au-dessus de l'Etna."},
        ),
        patch.object(
            apod_main.config, "get_webhook",
            return_value="https://discord.test/webhook/x",
        ),
    ):
        assert asyncio.run(apod_main.run_apod_module(dry_run=False, date=date_apod))

    assert len(envoyes) == 1, "aucun embed envoyé"
    fields = [f.get("name") for f in envoyes[0].get("fields", [])]
    assert "⏳ Retard" in fields, f"note ABSENTE du payload envoyé : {fields}"
    note = next(f for f in envoyes[0]["fields"] if f.get("name") == "⏳ Retard")
    assert "retard" in note["value"]
    assert "01/10" in note["value"]          # « l'API était indisponible le 01/10 »
    # et l'état n'est nettoyé qu'APRÈS l'envoi réussi
    assert not rm.retard_annonce(retry_id)


def test_note_de_retard_rejouee_si_discord_refuse():
    """Envoi refusé → l'état de la note est CONSERVÉ : le cycle suivant
    peut rejouer le message (sinon le lecteur n'apprendrait jamais que
    l'image a eu du retard)."""
    from sentinelle.core import retry_manager as rm
    from sentinelle.modules.apod.translation_service import APODTranslationService

    date_apod = "2026-10-02"
    retry_id = f"apod-{date_apod.replace('-', '')}"
    rm.marquer_abandon(retry_id, 12)

    apod = {
        "date": date_apod,
        "title": "The Complete Sharpless Catalog",
        "explanation": "…",
        "media_type": "image",
        "url": "https://assets.science.nasa.gov/x/sharpless.png",
        "hdurl": "https://assets.science.nasa.gov/x/sharpless.png",
    }

    async def send_refuse(payload, webhook_url):
        return False, None

    with (
        patch.object(apod_main, "fetch_apod", return_value=apod),
        patch.object(svc, "send_payload", send_refuse),
        patch.object(
            APODTranslationService, "translate_and_summarize",
            return_value={"summary_fr": "Catalogue de Shapley."},
        ),
        patch.object(
            apod_main.config, "get_webhook",
            return_value="https://discord.test/webhook/x",
        ),
    ):
        assert not asyncio.run(apod_main.run_apod_module(dry_run=False, date=date_apod))

    # l'état survit → la note sera rejouée au prochain envoi réussi
    assert rm.retard_annonce(retry_id), "état perdu alors que Discord a refusé"


# ════════════════════════════════════════════════════════════════
# « FRANÇAIS OU RIEN » (retour 25/11/2026)
# ════════════════════════════════════════════════════════════════

def _apod_valide_jour(date: str) -> dict:
    return {
        "date": date,
        "title": "SPHEREx Seeing Through Dust",
        "explanation": "Why is the sky dark at night? …",
        "media_type": "image",
        "url": "https://assets.science.nasa.gov/x/spherex.jpg",
        "hdurl": "https://assets.science.nasa.gov/x/spherex.jpg",
        "permalink": (
            "https://science.nasa.gov/image-article/apod-2026-november-25/"
        ),
    }


def _fetch_du_jour(date: str):
    async def _fake(d=None):
        return _apod_valide_jour(
            d or datetime.now(timezone.utc).date().isoformat()
        )

    return _fake


def _traduction_degradee(cause: str = "429"):
    """Le 429 réel du 25/11 (ou le 503 du 26/11) : dict dégradé."""
    from sentinelle.modules.apod.translation_service import (
        APODTranslationService,
    )

    return patch.object(
        APODTranslationService,
        "translate_and_summarize",
        return_value={
            "degraded": True,
            "cause": cause,
            "title_fr": "",
            "description_fr": "",
            "summary_fr": "",
        },
    )


def test_traduction_429_aucune_carte_en_anglais_et_chaine_armee(monkeypatch):
    """Retour 25/11/2026 : l'APOD du matin est partie avec le titre VO et
    zéro résumé — une carte en anglais. Cause mesurée : à 07h30 Paris,
    les 6 modèles Gemini ont répondu 429 RESOURCE_EXHAUSTED et le code
    livrait quand même (« livraison dégradée » décidée le 25/10).

    Nouveau contrat : « c'est français ou rien ». Sur 429, process_apod
    ne construit AUCUN payload et n'envoie RIEN ; main.py arme la chaîne
    de retry avec la date épinglée. La date n'est pas marquée comme
    envoyée, donc l'image pourra partir plus tard, en français.
    """
    _etat_retry_propre()
    today = datetime.now(timezone.utc).date().isoformat()
    envoyes, appels = [], []
    sched, captures = _scheduler_factice()
    monkeypatch.setattr("sentinelle.core.scheduler.SCHEDULER_ACTIF", sched)
    monkeypatch.setattr("requests.post", _post_logs(appels))
    monkeypatch.setattr(apod_main, "fetch_apod", _fetch_du_jour(today))

    async def faux_send(payload, webhook_url):
        envoyes.append(payload)
        return True, "999"

    with (
        patch.object(svc, "fetch_apod", _fetch_du_jour(today)),
        patch.object(svc, "send_payload", faux_send),
        _traduction_degradee(),
        patch.object(
            apod_main.config, "get_webhook",
            lambda cat: "https://hook.test/logs",
        ),
    ):
        assert asyncio.run(apod_main.run_apod_module(dry_run=False)) is False

    # FRANÇAIS OU RIEN : aucun embed dégradé n'est parti
    assert envoyes == []
    from sentinelle.modules.apod.anti_doublon import already_sent_db

    assert already_sent_db(today) is False

    # La chaîne est armée avec la date épinglée, à +45 min (quota Gemini :
    # une panne de traduction ne se répare pas en 15 min).
    assert len(captures) == 1, captures
    assert captures[0]["id"] == f"retry_apod-{today.replace('-', '')}"
    delta = captures[0]["run_at"] - datetime.now(timezone.utc)
    assert timedelta(minutes=40) <= delta <= timedelta(minutes=46), delta

    # Une seule alerte #logs, qui dit POURQUOI la carte ne part pas.
    alertes = [json.dumps(p, ensure_ascii=False) for _u, p in appels]
    assert any("TRADUCTION INDISPONIBLE" in a for a in alertes), appels
    assert any("français" in a for a in alertes), appels

    from sentinelle.core import retry_manager as rm

    info = rm.retard_annonce(f"apod-{today.replace('-', '')}")
    assert info["tentatives"] == 1
    assert not info.get("abandon")


def test_traduction_429_replanifie_sans_nouvelle_alerte(monkeypatch):
    """Deux 429 d'affilée : la chaîne continue, mais #logs ne reçoit
    qu'UNE alerte (même règle que la panne API : pas de spam)."""
    _etat_retry_propre()
    today = datetime.now(timezone.utc).date().isoformat()
    appels = []
    sched, captures = _scheduler_factice()
    monkeypatch.setattr("sentinelle.core.scheduler.SCHEDULER_ACTIF", sched)
    monkeypatch.setattr("requests.post", _post_logs(appels))
    monkeypatch.setattr(apod_main, "fetch_apod", _fetch_du_jour(today))

    async def faux_send(payload, webhook_url):
        raise AssertionError("aucun envoi sans texte français")

    with (
        patch.object(svc, "fetch_apod", _fetch_du_jour(today)),
        patch.object(svc, "send_payload", faux_send),
        _traduction_degradee(),
        patch.object(
            apod_main.config, "get_webhook",
            lambda cat: "https://hook.test/logs",
        ),
    ):
        asyncio.run(apod_main.run_apod_module(dry_run=False))
        asyncio.run(apod_main.run_apod_module(dry_run=False))

    alertes = [json.dumps(p, ensure_ascii=False) for _u, p in appels]
    assert sum("TRADUCTION INDISPONIBLE" in a for a in alertes) == 1
    assert len(captures) == 2


def test_traduction_503_suit_la_meme_chaine_bornee_que_429(monkeypatch):
    """Retour 26/11/2026 : un 503 « high demand » suivait l'ancienne chaîne
    générique (10 min, avis #logs à CHAQUE essai, sans plafond).

    429 et 503 sont la même indisponibilité Gemini : une SEULE alerte, la
    date épinglée, et la chaîne bornée 45 min × 27 — jamais la boucle à
    10 min d'annoncer_retard.
    """
    _etat_retry_propre()
    today = datetime.now(timezone.utc).date().isoformat()
    appels = []
    sched, captures = _scheduler_factice()
    monkeypatch.setattr("sentinelle.core.scheduler.SCHEDULER_ACTIF", sched)
    monkeypatch.setattr("requests.post", _post_logs(appels))
    monkeypatch.setattr(apod_main, "fetch_apod", _fetch_du_jour(today))

    async def faux_send(payload, webhook_url):
        raise AssertionError("aucun envoi sans texte français")

    with (
        patch.object(svc, "fetch_apod", _fetch_du_jour(today)),
        patch.object(svc, "send_payload", faux_send),
        _traduction_degradee("503"),
        patch.object(
            apod_main.config, "get_webhook",
            lambda cat: "https://hook.test/logs",
        ),
    ):
        assert asyncio.run(apod_main.run_apod_module(dry_run=False)) is False
        assert asyncio.run(apod_main.run_apod_module(dry_run=False)) is False

    # Deux échecs, deux replanifications à +45 min — jamais +10 min.
    assert len(captures) == 2, captures
    assert captures[0]["id"] == f"retry_apod-{today.replace('-', '')}"
    deltas = [c["run_at"] - datetime.now(timezone.utc) for c in captures]
    assert all(
        timedelta(minutes=40) <= delta <= timedelta(minutes=46)
        for delta in deltas
    ), deltas

    # Une seule alerte, et elle nomme la vraie cause.
    alertes = [json.dumps(p, ensure_ascii=False) for _u, p in appels]
    assert sum("TRADUCTION INDISPONIBLE" in a for a in alertes) == 1
    assert any("surcharge 503" in a for a in alertes), alertes

    from sentinelle.core import retry_manager as rm

    info = rm.retard_annonce(f"apod-{today.replace('-', '')}")
    assert info["tentatives"] == 2
    assert not info.get("abandon")


def test_le_retry_livre_l_image_en_francais_avec_sa_note(monkeypatch):
    """La promesse complète : parti en 429 à 07h30, l'APOD revient au
    retry — EN FRANÇAIS — avec sa note « ⏳ Livré avec X min de retard ».

    On place `prevu` dans le passé pour simuler le retry réellement dû
    (45 min plus tard), puis Gemini répond normalement.
    """
    _etat_retry_propre()
    today = datetime.now(timezone.utc).date().isoformat()
    retry_id = f"apod-{today.replace('-', '')}"
    envoyes, appels = [], []
    sched, captures = _scheduler_factice()
    monkeypatch.setattr("sentinelle.core.scheduler.SCHEDULER_ACTIF", sched)
    monkeypatch.setattr("requests.post", _post_logs(appels))
    monkeypatch.setattr(apod_main, "fetch_apod", _fetch_du_jour(today))

    async def faux_send(payload, webhook_url):
        envoyes.append(payload)
        return True, "999888777666"

    with (
        patch.object(svc, "fetch_apod", _fetch_du_jour(today)),
        patch.object(svc, "send_payload", faux_send),
        _traduction_degradee(),
        patch.object(
            apod_main.config, "get_webhook",
            lambda cat: "https://hook.test/logs",
        ),
    ):
        assert asyncio.run(apod_main.run_apod_module(dry_run=False)) is False

    # Le retry est dû : on recule son échéance de 5 min (sans toucher au
    # compteur de tentatives).
    from sentinelle.core import database as db
    from sentinelle.core import retry_manager as rm

    info = rm.retard_annonce(retry_id)
    info["prevu"] = (
        datetime.now(timezone.utc) - timedelta(minutes=5)
    ).isoformat()
    db.sauvegarder_state(
        module=f"retry:{retry_id}",
        dernier_id_traite=str(info["tentatives"]),
        donnees_etat=info,
    )

    from sentinelle.modules.apod import archivage
    from sentinelle.modules.apod.translation_service import (
        APODTranslationService,
    )

    monkeypatch.setattr(archivage, "archiver_media", lambda data: None)

    with (
        patch.object(svc, "fetch_apod", _fetch_du_jour(today)),
        patch.object(svc, "send_payload", faux_send),
        patch.object(
            APODTranslationService,
            "translate_and_summarize",
            return_value={
                "summary_fr": (
                    "SPHEREx cartographie la poussière cosmique en "
                    "infrarouge."
                )
            },
        ),
        patch.object(
            apod_main.config, "get_webhook",
            lambda cat: "https://hook.test/apod",
        ),
    ):
        assert asyncio.run(apod_main.run_apod_module(dry_run=False)) is True

    assert len(envoyes) == 1
    embed = envoyes[0]
    assert "SPHEREx cartographie la poussière cosmique" in embed["description"]
    noms = [f.get("name") for f in embed.get("fields", [])]
    assert "⏳ Retard" in noms, noms
    note = next(f for f in embed["fields"] if f["name"] == "⏳ Retard")
    assert "min de retard" in note["value"]

    from sentinelle.modules.apod.anti_doublon import already_sent_db

    assert already_sent_db(today) is True
    assert not rm.retard_annonce(retry_id)      # chaîne fermée après succès
