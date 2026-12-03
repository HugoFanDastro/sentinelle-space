"""
Sentinelle Spatiale · Tests de NON-RÉGRESSION — audit global du 01/10

Chaque test figure un bug réellement décelé par l'audit du 01/10 :
  - ÉCLIPSES   : détection topocentrique (parallaxe + axe d'ombre en ITRF) —
                 l'ancien test géocentrique ratait la TOTALE du 22/07/2028
                 (Sydney), puis la rotation GAST fausse (t.gast de Skyfield
                 est en HEURES, lu comme des radians → erreur ~109° de
                 longitude du point d'axe) reclassait PARTIELLE les 4
                 éclipses centrales 2027-2028.
  - LANCEMENTS : seuls les statuts FINAUX LL2 produisent un résultat
                 (« in flight »/« hold »/« tbd » ne sont PAS des échecs) ;
                 > 7 jours → clôture SANS requête LL2.
  - SCHEDULER  : get_job consulte le jobstore réel (un one-shot exécuté
                 n'est plus « en attente » → chaîne retry 1/2 → 2/2) ;
                 misfire_grace_time=300 (plus de saut silencieux) ;
                 réveils one-shot à l'échéance exacte des paliers.
  - SUPERVISEUR: verrou d'état (concurrence multi-modules) + proposition
                 de retry RETOURNÉE (l'envoi #logs hors du verrou).
  - RETRY      : note de retard = retard RÉEL (l'ancien code gonflait la
                 note de RETRY_DELAI_MIN = 30 min d'office).
"""

import json
import threading
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

from sentinelle.core import database as db
from sentinelle.core import superviseur as sup

from tests.test_superviseur import _avec_scheduler_actif


# ════════════════════════════════════════════════════════════════
# ÉCLIPSES — nature topocentrique (NASA : références 2027-2029)
# ════════════════════════════════════════════════════════════════

@pytest.fixture(scope="module")
def solaires_2027_2030():
    """Une SEULE détection 2027 → 2030 pour toute la classe (scan coûteux)."""
    from sentinelle.modules.eclipses.eclipse_service import (
        detecter_eclipses_solaires,
    )

    return detecter_eclipses_solaires(
        nb_annees=0,
        depuis=datetime(2027, 1, 1, tzinfo=timezone.utc),
        jusqua=datetime(2030, 1, 1, tzinfo=timezone.utc),
    )


def test_eclipse_totale_2028_sydney(solaires_2027_2030):
    """La TOTALE du 22/07/2028 (Sydney) : l'ancien test géocentrique seul
    la ratait (séparation 0,61° > seuil géocentrique 0,54°) — la parallaxe
    topocentrique est indispensable ; et la rotation GAST fausse la
    reclassait PARTIELLE (point d'axe ~109° trop à l'ouest)."""
    match = next(
        e for e in solaires_2027_2030
        if e["pic_utc"].strftime("%Y-%m-%d") == "2028-07-22"
    )
    assert match["type_eclipse"] == "SOLAIRE TOTALE"
    assert match["sous_categorie"] == "soleil"


def test_eclipses_annulaires_2027_2028(solaires_2027_2030):
    """Les deux ANNULAIRES centrales (06/02/2027, 26/01/2028) : la nature
    est mesurée TOPOCENTRIQUEMENT à l'axe d'ombre — la version intermédiaire
    (rotation GAST fausse) les disait PARTIELLE."""
    natures = {
        e["pic_utc"].strftime("%Y-%m-%d"): e["type_eclipse"]
        for e in solaires_2027_2030
    }
    assert natures["2027-02-06"] == "SOLAIRE ANNULAIRE"
    assert natures["2028-01-26"] == "SOLAIRE ANNULAIRE"


def test_eclipses_partielles_2029(solaires_2027_2030):
    """2029 : exactement 4 éclipses solaires, toutes PARTIELLES (NASA) —
    aucune ne doit être sur-classée centrale (l'axe d'ombre rate la Terre)."""
    natures = sorted(
        (e["pic_utc"].strftime("%Y-%m-%d"), e["type_eclipse"])
        for e in solaires_2027_2030
        if e["pic_utc"].year == 2029
    )
    assert natures == [
        ("2029-01-14", "SOLAIRE PARTIELLE"),
        ("2029-06-12", "SOLAIRE PARTIELLE"),
        ("2029-07-11", "SOLAIRE PARTIELLE"),
        ("2029-12-05", "SOLAIRE PARTIELLE"),
    ]


# ════════════════════════════════════════════════════════════════
# LANCEMENTS — résultats : seuls les statuts FINAUX
# ════════════════════════════════════════════════════════════════

def _event_passe(il_y_a: timedelta) -> int:
    """Event lancement passé (statut a_venir), prêt pour _traiter_resultats."""
    passe = (datetime.now(timezone.utc) - il_y_a).isoformat()
    return db.creer_event(
        categorie="lancements",
        titre="Falcon 9 | DAVINCI — 01/10/2026",
        sous_categorie="spacex",
        description="{}",
        date_evenement=passe,
        statut="a_venir",
        donnees_brutes={"external_id": "ll2-abc-123", "net": passe},
        source="ll2",
        external_id="ll2-abc-123",
    )


def _reponse_ll2(payload: dict) -> MagicMock:
    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = payload
    resp.raise_for_status.return_value = None
    return resp


@pytest.mark.parametrize("statut", ["In Flight", "Hold", "TBD"])
def test_statut_non_final_ne_poste_pas_echec(monkeypatch, statut):
    """Fix 01/10 (critique) : « in flight » / « hold » / « tbd » ne sont PAS
    des échecs — l'ancien code postait « ❌ ÉCHEC DU LANCEMENT » PENDANT le
    vol (le tir réussissait 10 min plus tard) et l'event était marqué
    « termine » à jamais."""
    from sentinelle.modules.lancements import launch_service as ls

    event_id = _event_passe(timedelta(hours=1))
    appels = []

    def _get(url, *a, **k):
        appels.append(url)
        return _reponse_ll2({"status": {"abbrev": statut, "name": statut}})

    monkeypatch.setattr(ls.requests, "get", _get)

    assert ls._traiter_resultats(dry_run=False) == 0
    assert len(appels) == 1                        # LL2 interrogé (on retentera)
    assert db.get_event(event_id)["statut"] == "a_venir"   # PAS « termine »


def test_evenement_plus_7j_marque_termine_sans_requete(monkeypatch):
    """Fix 01/10 : un lancement passé de PLUS de 7 jours jamais finalisé par
    LL2 est classé « termine » SANS requête — sinon chaque cycle
    l'interrogerait à l'infini (quota LL2 gaspillé)."""
    from sentinelle.modules.lancements import launch_service as ls

    event_id = _event_passe(timedelta(days=8))

    def _interdit(url, *a, **k):
        raise AssertionError("LL2 ne doit pas être interrogé au-delà de 7 jours")

    monkeypatch.setattr(ls.requests, "get", _interdit)

    assert ls._traiter_resultats(dry_run=False) == 0
    assert db.get_event(event_id)["statut"] == "termine"


def test_resultat_echec_partiel_annonce_et_cloture(monkeypatch):
    """« Partial Failure » : annoncé comme échec (détails « Échec PARTIEL —
    … »), pas ignoré, et l'event passe à « termine »."""
    from sentinelle.modules.lancements import launch_service as ls

    envois = []
    monkeypatch.setattr(
        ls, "_envoyer_embed",
        lambda cat, payload, event_id, palier: envois.append((palier, payload)) or True,
    )
    passe = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    event_id = _event_passe(timedelta(hours=1))
    ll2_detail = {
        "id": "ll2-abc-123",
        "name": "Falcon 9 | DAVINCI",
        "net": passe,
        "status": {"abbrev": "Partial Failure", "name": "Partial Failure"},
        "failreason": "Onboard computer failure",
        "launch_service_provider": {"name": "SpaceX"},
        "rocket": {"configuration": {"full_name": "Falcon 9 Block 5"}},
        "mission": {"name": "DAVINCI", "type": "Planetary Science"},
        "pad": {"name": "LC-39A", "location": {"name": "Cape Canaveral, FL, USA"}},
    }
    monkeypatch.setattr(ls.requests, "get", lambda *a, **k: _reponse_ll2(ll2_detail))

    assert ls._traiter_resultats(dry_run=False) == 1
    assert envois[-1][0] == "resultat"
    assert "ÉCHEC" in envois[-1][1]["title"].upper()
    tout = envois[-1][1]["description"] + " ".join(
        f["value"] for f in envois[-1][1].get("fields", [])
    )
    assert "PARTIEL" in tout.upper()
    assert db.get_event(event_id)["statut"] == "termine"


def test_raison_echec_tardive_edite_le_resultat_sans_repost(monkeypatch):
    """Retour réel 15/11 : le message Vulcan VC6L / Amazon Leo est parti
    « Failure » sans raison. Quand LL2 publie le `failreason` plus tard,
    l'event est déjà « termine » : il faut ÉDITER le résultat existant, pas
    reposter ni inventer une cause."""
    from sentinelle.modules.lancements import launch_service as ls

    envois, editions = [], []

    def _envoyer(cat, payload, event_id, palier):
        envois.append((palier, payload))
        db.enregistrer_message_discord(event_id, palier, "msg-resultat", cat)
        return True

    async def _edit(cat, msg_id, payload, **kwargs):
        # `diagnostic` (G02-B3) accepté sans être interprété ici.
        editions.append((msg_id, payload))
        return True

    monkeypatch.setattr(ls, "_envoyer_embed", _envoyer)
    monkeypatch.setattr(ls.discord_sender, "edit_embed", _edit)

    event_id = _event_passe(timedelta(hours=1))
    passe = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    detail = {
        "id": "ll2-abc-123",
        "name": "Vulcan VC6L | Amazon Leo (LV-01)",
        "net": passe,
        "status": {"abbrev": "Failure", "name": "Failure"},
        "failreason": "",
        "launch_service_provider": {"name": "United Launch Alliance"},
        "rocket": {"configuration": {"full_name": "Vulcan VC6L"}},
        "mission": {"name": "Amazon Leo (LV-01)", "type": "Communications"},
        "pad": {"name": "SLC-41", "location": {"name": "Cape Canaveral, FL, USA"}},
    }
    monkeypatch.setattr(ls.requests, "get", lambda *a, **k: _reponse_ll2(detail))

    assert ls._traiter_resultats(dry_run=False) == 1
    assert envois[-1][0] == "resultat"
    champs = envois[-1][1].get("fields", [])
    assert not any("Détails" in f.get("name", "") for f in champs)

    # La raison officielle arrive APRÈS le résultat (LL2 relaie X).
    detail_tardif = dict(detail)
    detail_tardif["failreason"] = "Anomalie du premier étage pendant la montée"
    assert ls._enrichir_details_echecs(False, [detail_tardif]) == 1
    assert len(envois) == 1                              # aucun nouvel envoi
    assert editions[0][0] == "msg-resultat"
    edit_champs = editions[0][1].get("fields", [])
    details = next(
        f["value"] for f in edit_champs if "Détails" in f.get("name", "")
    )
    assert "Anomalie du premier étage" in details

    # Deuxième cycle : la raison est mémorisée, aucun PATCH répété.
    assert ls._enrichir_details_echecs(False, [detail_tardif]) == 0
    assert len(editions) == 1
    assert db.get_event(event_id)["statut"] == "termine"


# ════════════════════════════════════════════════════════════════
# SCHEDULER — get_job (jobstore réel) + misfire + réveils
# ════════════════════════════════════════════════════════════════

def test_get_job_one_shot_execute_est_vide():
    """Fix 01/10 : un one-shot EXÉCUTÉ disparaît du jobstore APScheduler —
    get_job doit renvoyer None (l'ancien code le gardait « en attente »
    dans le registre maison → chaîne retry bloquée à 1/2)."""
    from sentinelle.core.scheduler import AlertScheduler

    sched = AlertScheduler()
    sched.start()
    try:
        job_id = sched.schedule_one_time_task(
            module_name="test",
            task_func=lambda: None,
            run_at=datetime.now(timezone.utc) + timedelta(seconds=1),
            task_id="reveil_test_execute",
        )
        assert sched.get_job(job_id) is not None       # en attente
        time.sleep(2.5)                                 # exécution
        assert sched.get_job(job_id) is None            # plus « en attente »
    finally:
        sched.stop()


def test_one_shot_en_retard_est_quand_meme_execute():
    """Fix 01/10 : misfire_grace_time=300 — un one-shot dont l'échéance est
    déjà dépassée de quelques secondes (pool occupé, redémarrage…) ne doit
    pas être SILENCIEUSEMENT sauté (défaut APScheduler = 1 s)."""
    from sentinelle.core.scheduler import AlertScheduler

    sched = AlertScheduler()
    sched.start()
    try:
        appele = []
        sched.schedule_one_time_task(
            module_name="test",
            task_func=lambda: appele.append(1),
            run_at=datetime.now(timezone.utc) - timedelta(seconds=6),
            task_id="reveil_test_retard",
        )
        time.sleep(2.5)
        assert appele == [1]
    finally:
        sched.stop()


def test_reveil_palier_programme_a_lecheance_exacte():
    """Fix 01/10 : programmer_reveils_categorie planifie un one-shot PILE à
    l'échéance du palier (− marge 8 s) — le cron */3 laissait un « T-15min »
    d'éclipse partir jusqu'à 3 h après le maximum."""
    from sentinelle.core.scheduler import programmer_reveils_categorie

    echeance = datetime.now(timezone.utc) + timedelta(days=3)
    event_id = db.creer_event(
        categorie="eclipses",
        titre="ÉCLIPSE TOTALE — test",
        sous_categorie="soleil",
        description="{}",
        date_evenement=(echeance + timedelta(days=7)).isoformat(),
        statut="a_venir",
        donnees_brutes={},
        source="calcul",
        external_id="calcul-solaire-test-reveil",
    )
    db.creer_paliers_multiples(event_id, [("7j", echeance.isoformat())])

    patcher, fake = _avec_scheduler_actif()
    with patcher:
        nb = programmer_reveils_categorie("eclipses", "eclipses")
    assert nb == 1
    module, job_id, run_at = fake.planifies[0]
    assert module == "eclipses"
    assert job_id == f"reveil_eclipses_eclipses{event_id}_7j"
    # à l'échéance exacte (+ marge 8 s : le one-shot part une fois
    # l'échéance BDD ATTEINTE), PAS au prochain tick cron
    assert 0 <= (run_at - echeance).total_seconds() <= 8.5


def test_reveil_hors_fenetre_14j_ignore():
    """Un palier à 20 jours est hors de la fenêtre des réveils (14 j) :
    le poll cron suffit, aucun one-shot ne traîne des semaines."""
    from sentinelle.core.scheduler import programmer_reveils_categorie

    loin = datetime.now(timezone.utc) + timedelta(days=20)
    event_id = db.creer_event(
        categorie="eclipses",
        titre="ÉCLIPSE TOTALE — loin",
        sous_categorie="soleil",
        description="{}",
        date_evenement=(loin + timedelta(days=7)).isoformat(),
        statut="a_venir",
        donnees_brutes={},
        source="calcul",
        external_id="calcul-solaire-test-loin",
    )
    db.creer_paliers_multiples(event_id, [("7j", loin.isoformat())])

    patcher, fake = _avec_scheduler_actif()
    with patcher:
        nb = programmer_reveils_categorie("eclipses", "eclipses")
    assert nb == 0
    assert fake.planifies == []


def test_restaurer_reveils_boot_replanifie_un_palier_futur():
    """Retour 12/11 : le redémarrage de 18h25 a perdu le réveil J-1 du
    transit ISS 745 (dû à 18h32) ; le cron de 20h l'a envoyé 1h28 en
    retard. Le boot doit restaurer les réveils des paliers futurs."""
    from sentinelle.core.scheduler import restaurer_reveils_boot

    echeance = datetime.now(timezone.utc) + timedelta(days=1)
    event_id = db.creer_event(
        categorie="transits",
        titre="Transit ISS — test restauration boot",
        sous_categorie="station",
        description="{}",
        date_evenement=(echeance + timedelta(hours=1)).isoformat(),
        statut="a_venir",
        donnees_brutes={},
        source="test",
        external_id="transit-test-reveil-boot",
    )
    db.creer_paliers_multiples(event_id, [("1j", echeance.isoformat())])

    patcher, fake = _avec_scheduler_actif()
    with patcher:
        nb = restaurer_reveils_boot()
    assert nb == 1
    module, job_id, run_at = fake.planifies[0]
    assert module == "transits"
    assert job_id == f"reveil_transits_transits{event_id}_1j"
    assert 0 <= (run_at - echeance).total_seconds() <= 8.5


# ════════════════════════════════════════════════════════════════
# SUPERVISEUR — verrou d'état + proposition de retry RETOURNÉE
# ════════════════════════════════════════════════════════════════

def test_proposer_retry_auto_retourne_tuple_sans_poster():
    """Fix 01/10 : la proposition de retry est RETOURNÉE ((emoji, message,
    couleur) | None) et postée HORS du verrou d'état par l'appelant —
    l'ancienne version postait sur le réseau PENDANT le verrou. Retour
    12/11 : l'échec initial porte désormais le message « problème
    détecté » (⚠️) au lieu d'être silencieux."""
    patcher, _fake = _avec_scheduler_actif()
    etat: dict = {}
    with patcher, patch.object(sup, "_envoyer_log") as mock_log:
        proposition = sup._proposer_retry_auto("cometes", etat)
    assert isinstance(proposition, tuple) and len(proposition) == 3
    assert proposition[0] == "⚠️"
    assert "problème détecté" in proposition[1]
    assert "retry automatique" in proposition[1]
    assert mock_log.call_args_list == []            # AUCUN envoi sous verrou
    assert etat["retries_auto"]["cometes"] == 1        # tentative 1/2 comptée


def test_proposer_retry_auto_none_si_borne_atteinte():
    patcher, _fake = _avec_scheduler_actif()
    etat = {"retries_auto": {"apod": sup.RETRY_AUTO_MAX}}
    with patcher, patch.object(sup, "_envoyer_log"):
        assert sup._proposer_retry_auto("apod", etat) is None


def test_noter_execution_concurrent_sans_perte():
    """Fix 01/10 : verrou d'état — 4 modules notés EN CONCURRENCE ne se
    marchent plus dessus (l'ancien read-modify-write non protégé perdait
    des mises à jour quand deux modules échouaient au même tick)."""
    patcher, fake = _avec_scheduler_actif()
    modules = [f"mod{i}" for i in range(4)]
    with patcher, patch.object(sup, "_envoyer_log"):
        fils = [
            threading.Thread(target=sup.noter_execution, args=(m, "echec"))
            for m in modules
        ]
        for f in fils:
            f.start()
        for f in fils:
            f.join()
    etat = db.charger_state(sup.ETAT_MODULE)["donnees_etat"]
    for m in modules:
        assert etat["executions"][m]["issue"] == "echec"
        assert etat["echecs_consecutifs"][m] == 1
    # modules inconnus de MODULES : pas de retry auto planifié
    assert fake.planifies == []


# ════════════════════════════════════════════════════════════════
# RETRY_MANAGER — note de retard = retard RÉEL
# ════════════════════════════════════════════════════════════════

def test_note_retard_mesure_le_vrai_retard():
    """Fix 01/10 : la note reflète le retard RÉEL depuis l'heure annoncée —
    l'ancien code ajoutait RETRY_DELAI_MIN (30 min) d'office : annoncé pour
    14h00, livré 14h10 → « 40 min de retard » au lieu de 10."""
    from zoneinfo import ZoneInfo

    from sentinelle.core import retry_manager as rm

    prevu = datetime.now(ZoneInfo("Europe/Paris")) - timedelta(minutes=10)
    rm._marquer_retard("apod-0101", prevu.isoformat(), "wh-test", 1)
    note = rm.note_retard("apod-0101")
    assert note is not None
    assert "10 min" in note, note
    assert "40 min" not in note
    # l'avis est nettoyé après lecture (pas de note en boucle)
    assert not rm.retard_annonce("apod-0101")


def test_note_retard_a_l_heure_avis_nettoye():
    """Livraison AVANT l'heure annoncée → aucune note, avis nettoyé."""
    from zoneinfo import ZoneInfo

    from sentinelle.core import retry_manager as rm

    prevu = datetime.now(ZoneInfo("Europe/Paris")) + timedelta(minutes=5)
    rm._marquer_retard("apod-0102", prevu.isoformat(), "wh-test", 1)
    assert rm.note_retard("apod-0102") is None
    assert not rm.retard_annonce("apod-0102")
