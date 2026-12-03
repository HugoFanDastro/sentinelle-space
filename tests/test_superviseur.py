"""
Sentinelle Spatiale · Tests SUPERVISEUR d'exécution (demande 30/09)

Couvre :
  - registre : noter_execution (ok/echec/plantage/dry_run), dernier_passage
  - échecs/retries : problème initial, un message par retry manqué, un au retour ok
  - parse des crons config.yaml → intervalles (tous les formats du projet)
  - obligations horaires : module à l'heure / en retard / alerte unique /
    apaisement / module jamais vu
  - wrapper executer_module : plantage noté, dry-run noté dry_run
"""

import re
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from sentinelle.core import superviseur as sup
from sentinelle.core import database as db


@pytest.fixture(autouse=True)
def _processus_deja_demarre(monkeypatch):
    """Les tests d'obligations décrivent un processus déjà en route.

    Sans ce plancher, le nouveau `GRACE_DEMARRAGE` masquerait les alertes
    des scénarios « module silencieux depuis 40 h » : le module de test
    vient d'être importé, donc le boot est « maintenant ». La grâce
    post-démarrage est testée explicitement plus bas.
    """
    monkeypatch.setattr(
        sup,
        "DEMARRAGE_PROCESSUS",
        datetime.now(timezone.utc) - timedelta(days=7),
    )


# ── Registre ─────────────────────────────────────────────────────

def test_noter_et_lire_dernier_passage():
    avant = datetime.now(timezone.utc) - timedelta(minutes=5)
    sup.noter_execution("apod", "ok", quand=avant)
    lu = sup.dernier_passage("apod")
    assert lu is not None and abs((lu - avant).total_seconds()) < 1


def test_dernier_passage_jamais_vu():
    assert sup.dernier_passage("inconnu") is None


def test_issue_invalide_ne_plante_pas():
    sup.noter_execution("apod", "valeur_bizarre")
    assert sup.dernier_passage("apod") is not None  # noté en ok par défaut


def test_plantage_module_inexistant_ne_blesse_pas():
    sup.noter_execution("fantome", "echec")
    etat = db.charger_state(sup.ETAT_MODULE)["donnees_etat"]
    assert etat["echecs_consecutifs"]["fantome"] == 1


# ── Échecs consécutifs ──────────────────────────────────────────

def test_echec_unique_pas_dalerte_discord():
    """1 échec = réseau capricieux possible : alerte seulement en log local."""
    with patch.object(sup, "_envoyer_log") as mock_log:
        sup.noter_execution("apod", "echec")
    mock_log.assert_not_called()


def test_plusieurs_echecs_dans_un_meme_cycle_comptent_une_fois():
    """Retour 09/11 22h00 : CelesTrak a renvoyé 500 sur le TLE Tiangong ;
    `fetch_tle` et `_revalider_event` ont noté 8 échecs dans LE MÊME cycle
    `transits`. Un cycle = un échec, pas un appel API. Un échec initial ne
    doit pas non plus parler dans #logs : c'est le retry qui le fera."""
    module = "test_cycle_multi_echecs"
    with patch.object(sup, "_envoyer_log") as mock_log, \
         patch.object(sup, "_proposer_retry_auto", return_value=None):
        sup.debut_cycle_module(module)
        try:
            for _ in range(8):
                sup.noter_execution(module, "echec")
            etat = db.charger_state(sup.ETAT_MODULE)["donnees_etat"]
            assert etat["echecs_consecutifs"][module] == 1
            assert mock_log.call_count == 0

            # Un VRAI deuxième cycle doit, lui, compter, sans message.
            sup.fin_cycle_module(module)
            sup.debut_cycle_module(module)
            sup.noter_execution(module, "echec")
            etat = db.charger_state(sup.ETAT_MODULE)["donnees_etat"]
            assert etat["echecs_consecutifs"][module] == 2
        finally:
            sup.fin_cycle_module(module)

    mock_log.assert_not_called()


def test_echec_initial_annonce_le_probleme_et_programme_le_retry():
    """Retour 12/11 (transits) : le retry a réussi à 18h05 et #logs a
    annoncé « retour à la normale » sans jamais signaler l'échec
    CelesTrak de 18h00. L'échec initial doit désormais parler."""
    patcher, fake = _avec_scheduler_actif()
    with patcher, patch.object(sup, "_envoyer_log") as mock_log:
        sup.noter_execution("cometes", "echec")
    assert len(fake.planifies) == 1
    assert mock_log.call_count == 1
    message = mock_log.call_args.args[1]
    assert "problème détecté" in message
    assert "retry" in message
    assert re.search(r"\d{1,2}h\d{2}", message)


@pytest.mark.parametrize("module", ("atmosphere", "aurores"))
def test_plantage_apres_echec_api_est_annonce(module):
    """Retour 16/11 : après une panne API, `alertes_echecs` était déjà
    vrai ; un plantage du même module était donc silencieux. Un crash
    doit toujours parler, même sans attendre le retour à la normale.
    """
    patcher, fake = _avec_scheduler_actif()
    with patcher, patch.object(sup, "_envoyer_log") as mock_log:
        sup.noter_execution(module, "echec")
        sup.noter_execution(module, "plantage")
        sup.noter_execution(module, "plantage")

    messages = [appel.args[1] for appel in mock_log.call_args_list]
    assert len(messages) == 2
    assert "problème détecté" in messages[0]
    assert "PLANTAGE" in messages[1]
    assert fake.planifies == []


def test_echec_puis_ok_apaise():
    with patch.object(sup, "_envoyer_log") as mock_log:
        sup.noter_execution("apod", "echec")
        sup.noter_execution("apod", "echec")   # alerte
        mock_log.reset_mock()
        sup.noter_execution("apod", "ok")      # retour à la normale
    assert mock_log.call_count == 1
    assert "retour à la normale" in mock_log.call_args.args[1]


def test_succes_apres_un_seul_echec_annonce():
    """Retour utilisateur 05/10 : le succès qui rétablit après UN seul
    échec doit être annoncé — avant, le seuil de 2 laissait muet le
    retry auto réussi (geocroiseurs, 05/10 20h05 : « tentative 1/4 »
    puis succès silencieux, jamais de ✅ dans #logs)."""
    with patch.object(sup, "_envoyer_log") as mock_log:
        sup.noter_execution("geocroiseurs", "echec")
        sup.noter_execution("geocroiseurs", "ok")
    assert mock_log.call_count == 1
    assert "retour à la normale" in mock_log.call_args.args[1]


def test_retry_auto_reussi_annonce_comme_tel():
    """Un succès ARRIVANT DU retry auto porte la mention « retry
    automatique réussi » (retour utilisateur 05/10, pour TOUS les
    modules) — le job de retry pose le drapeau, noter_execution le lit."""
    sup._RETRIES_EN_COURS.add("transits")
    try:
        with patch.object(sup, "_envoyer_log") as mock_log:
            sup.noter_execution("transits", "echec")
            sup.noter_execution("transits", "ok")
    finally:
        sup._RETRIES_EN_COURS.discard("transits")
    assert mock_log.call_count == 1
    assert "retry réussi" in mock_log.call_args.args[1]


def test_succes_sans_echec_preALABLE_silencieux():
    """Un cycle ok sans échec préalable ne poste RIEN (pas de spam)."""
    with patch.object(sup, "_envoyer_log") as mock_log:
        sup.noter_execution("anecdotes", "ok")
    mock_log.assert_not_called()


def test_dry_run_ne_compte_pas_comme_succes():
    """Un dry-run n'efface pas un compteur d'échecs (il n'a rien testé)."""
    with patch.object(sup, "_envoyer_log"):
        sup.noter_execution("apod", "echec")
        sup.noter_execution("apod", "echec")
    etat = db.charger_state(sup.ETAT_MODULE)["donnees_etat"]
    n_avant = etat["echecs_consecutifs"]["apod"]
    sup.noter_execution("apod", "dry_run")
    etat = db.charger_state(sup.ETAT_MODULE)["donnees_etat"]
    assert etat["echecs_consecutifs"]["apod"] == n_avant


# ── Parse des crons (formats réels du config.yaml) ──────────────

def test_cron_toutes_les_10_minutes():
    assert sup.intervalle_cron_minutes("*/10 * * * *") == 10


def test_cron_toutes_les_2_heures():
    assert sup.intervalle_cron_minutes("0 */2 * * *") == 120


def test_cron_heures_fixes():
    assert sup.intervalle_cron_minutes("0 3,15 * * *") == 720    # 3h → 15h
    assert sup.intervalle_cron_minutes("0 6,18 * * *") == 720


def test_cron_fenetre_discontigue():
    """8h + 21h : le plus petit écart est 21h → 8h lendemain = 11 h."""
    assert sup.intervalle_cron_minutes("0 8,21 * * *") == 660


def test_cron_horaire_et_quotidien():
    assert sup.intervalle_cron_minutes("0 * * * *") == 60
    assert sup.intervalle_cron_minutes("0 0 * * *") == 1440
    assert sup.intervalle_cron_minutes("0 21 * * *") == 1440


def test_cron_journal_finde_semaine_un_seul_jour_plage_ma_grand_interval():
    """FIX 15/10 : le champ jour-de-semaine du cron était ignoré par le
    superviseur. Le cron du programme_soir est « 0 19 * * 5,6 » — 19h, les
    VENDREDIS + SAMEDIS uniquement (choix 11/10 : « on ne sort que le
    week »). L'ancien parse le traitait comme un quotidien 1×/jour →
    limite 1,5 j, donc du dimanche au jeudi le superviseur criait au
    retard (fausse « EN RETARD » passée 3 j dans le battement du
    15/10 avant la correction). Test d'incarnation : le module est
    censé rester silencieux jusqu'à 6 jours entre semaines : la limite
    devient ≥ 6 j × 1,5 marge = 9 j.
    """
    # ven→sam = 1 jour ; sam→ven (semaine suivante) = 6 jours → ecart_max
    assert (sup.intervalle_cron_minutes("0 19 * * 5,6") or 0) >= 6 * 1440


def test_cron_dow_un_seul_jour_par_semaine():
    """Un module à un seul jour/semaine peut ne tirer qu'une fois tous
    les 7 jours → l'obligation horaire ne doit pas le flagger plus tôt."""
    assert (sup.intervalle_cron_minutes("0 8 * * 1") or 0) >= 7 * 1440


def test_cron_dow_plage_horair_business():
    """Champ dow sous forme de plage '1-5' (lun→ven) : sam→lun = 2 jours
    de silence légitime → intervalle ≥ 2 × 1440."""
    assert (sup.intervalle_cron_minutes("0 9 * * 1-5") or 0) >= 2 * 1440


def test_cron_invalide():
    assert sup.intervalle_cron_minutes("nimporte quoi") is None
    assert sup.intervalle_cron_minutes("") is None


# ── Obligations horaires ────────────────────────────────────────

SCHED = {
    "apod": {"frequency": "0 21 * * *", "enabled": True},
    "lancements": {"frequency": "*/10 * * * *", "enabled": True},
    "vieux_module": {"frequency": "0 */2 * * *", "enabled": False},  # désactivé
}


def test_obligation_a_lheure_pas_dalerte():
    now = datetime.now(timezone.utc)
    sup.noter_execution("apod", "ok", quand=now - timedelta(hours=2))
    sup.noter_execution("lancements", "ok", quand=now - timedelta(minutes=5))
    retards = sup.verifier_obligations(SCHED, maintenant=now)
    assert retards == []


def test_obligation_en_retard_alerte_une_fois():
    now = datetime.now(timezone.utc)
    sup.noter_execution("apod", "ok", quand=now - timedelta(hours=40))  # > 21h×1,5
    with patch.object(sup, "_envoyer_log") as mock_log:
        retards = sup.verifier_obligations(SCHED, maintenant=now)
        assert retards == ["apod"]
        assert mock_log.call_count == 1
        # Deuxième battement : PAS de re-spam
        retards2 = sup.verifier_obligations(SCHED, maintenant=now + timedelta(minutes=15))
        assert retards2 == ["apod"]
        assert mock_log.call_count == 1


def test_obligation_apaisee_au_retour():
    now = datetime.now(timezone.utc)
    sup.noter_execution("apod", "ok", quand=now - timedelta(hours=40))
    with patch.object(sup, "_envoyer_log") as mock_log:
        sup.verifier_obligations(SCHED, maintenant=now)
        # le module repasse à l'heure
        sup.noter_execution("apod", "ok", quand=now + timedelta(minutes=1))
        mock_log.reset_mock()
        sup.verifier_obligations(SCHED, maintenant=now + timedelta(minutes=2))
    assert mock_log.call_count == 1
    assert "de nouveau dans les temps" in mock_log.call_args.args[1]


def test_module_jamais_vu_pas_dalerte_immediate():
    """Démarrage : un module jamais vu n'est pas aussitôt crié coupable."""
    now = datetime.now(timezone.utc)
    with patch.object(sup, "_envoyer_log") as mock_log:
        assert sup.verifier_obligations(SCHED, maintenant=now) == []
        mock_log.assert_not_called()


def test_module_desactive_ignore():
    now = datetime.now(timezone.utc)
    # vieux_module désactivé : même sans passage, aucun retard
    assert sup.verifier_obligations(SCHED, maintenant=now) == []


# ── Wrapper executer_module ─────────────────────────────────────

def test_wrapper_plantage_note_plantage():
    from sentinelle import main as main_mod

    def _explose(date=None, dry_run=False):
        raise RuntimeError("API morte")

    with (
        patch.dict(main_mod.MODULES, {"testmod": _explose}),
        patch("sentinelle.core.superviseur.noter_execution") as mock_note,
    ):
        assert main_mod.executer_module("testmod") is False
    mock_note.assert_called_once_with("testmod", "plantage")


def test_wrapper_ok_note_ok_meme_sans_envoi():
    from sentinelle import main as main_mod

    def _calme(date=None, dry_run=False):
        return False  # ciel calme = cycle normal réussi

    with (
        patch.dict(main_mod.MODULES, {"testmod": _calme}),
        patch("sentinelle.core.superviseur.noter_execution") as mock_note,
    ):
        assert main_mod.executer_module("testmod") is False
    mock_note.assert_called_once_with("testmod", "ok")


def test_wrapper_dry_run_note_dry_run():
    from sentinelle import main as main_mod

    def _mod(date=None, dry_run=False):
        return True

    with (
        patch.dict(main_mod.MODULES, {"testmod": _mod}),
        patch("sentinelle.core.superviseur.noter_execution") as mock_note,
    ):
        main_mod.executer_module("testmod", dry_run=True)
    mock_note.assert_called_once_with("testmod", "dry_run")


# ── Retry automatique (demande 30/09 : en PLUS de l'alerte) ─────

class _FakeScheduler:
    """Mini scheduler factice : running, get_job, schedule_one_time_task."""

    def __init__(self):
        from types import SimpleNamespace

        self.scheduler = SimpleNamespace(running=True)
        self.jobs: dict = {}
        self.planifies: list = []

    def get_job(self, job_id):
        return self.jobs.get(job_id)

    def schedule_one_time_task(self, module_name, task_func, run_at, task_id=None):
        self.jobs[task_id] = {"func": task_func, "at": run_at}
        self.planifies.append((module_name, task_id, run_at))
        return task_id


def _avec_scheduler_actif():
    """Patche la référence du scheduler actif avec le fake.

    Fix 01/10 : le superviseur lit désormais sentinelle.core.scheduler
    (visible en mode `python -m`, contrairement à sentinelle.main qui est
    une copie distincte du module __main__).
    Retourne (patcher, fake) : le fake doit être utilisé DANS le contexte."""
    from sentinelle.core import scheduler as scheduler_mod

    fake = _FakeScheduler()
    return patch.object(scheduler_mod, "SCHEDULER_ACTIF", fake), fake


def test_echec_declenche_retry_auto():
    patcher, fake = _avec_scheduler_actif()
    with patcher, patch.object(sup, "_envoyer_log") as mock_log:
        sup.noter_execution("cometes", "echec")
    assert len(fake.planifies) == 1
    assert fake.planifies[0][1] == "retry_auto_cometes"
    etat = db.charger_state(sup.ETAT_MODULE)["donnees_etat"]
    assert etat["retries_auto"]["cometes"] == 1
    assert mock_log.call_count == 1
    assert "problème détecté" in mock_log.call_args.args[1]
    assert "5 min × 4" in mock_log.call_args.args[1]


def test_atmosphere_anti_spam_par_signature():
    """#logs : une alerte par signature, pas une par tick de 5 minutes.

    Retour 18/11 : le journal a accumulé 223 tracebacks atmosphere, dont
    plusieurs 502 répétés. La même signature doit être silencieuse après
    la première alerte ; une signature différente (timeout) doit encore
    parler. Un retour `ok` réarme l'incident suivant.
    """
    patcher, _fake = _avec_scheduler_actif()
    with patcher, patch.object(sup, "_envoyer_log") as mock_log:
        sup.noter_execution("atmosphere", "echec", signature="Scout HTTP 502")
        sup.noter_execution("atmosphere", "echec", signature="Scout HTTP 502")
        assert mock_log.call_count == 1
        assert "Scout HTTP 502" in mock_log.call_args.args[1]

        sup.noter_execution("atmosphere", "echec", signature="Fireball timeout")
        assert mock_log.call_count == 2
        assert "Fireball timeout" in mock_log.call_args.args[1]

        sup.noter_execution("atmosphere", "ok")
        assert mock_log.call_count == 3
        assert "retour à la normale" in mock_log.call_args.args[1]

        sup.noter_execution("atmosphere", "echec", signature="Scout HTTP 502")
        assert mock_log.call_count == 4
    assert _fake.planifies == []


@pytest.mark.parametrize("module", ("atmosphere", "aurores"))
def test_cron_deja_aussi_rapide_que_le_retry_ne_double_pas_les_cycles(module):
    """Retour 16/11 : `atmosphere` (cron */5) recevait un retry auto à
    5 min : deux cycles concurrents, donc #logs en rafale pendant la panne
    JPL. Le cron naturel doit suffire ; on garde une alerte initiale et
    une seule reprise, sans « retry manqué » toutes les cinq minutes.
    """
    patcher, fake = _avec_scheduler_actif()
    with patcher, patch.object(sup, "_envoyer_log") as mock_log:
        sup.noter_execution(module, "echec")
        sup.noter_execution(module, "echec")
        sup.noter_execution(module, "ok")

    assert fake.planifies == []
    messages = [appel.args[1] for appel in mock_log.call_args_list]
    assert len(messages) == 2
    assert "problème détecté" in messages[0]
    assert "pas de retry auto" in messages[0]
    assert "retour à la normale" in messages[1]


def test_carte_supervision_lancements_affiche_15_min_2():
    """Demande 13/11 : la carte SUPERVISION affiche 15 min × 2 pour
    `lancements`, sans la présenter comme une « exception » ni rappeler
    le défaut 5 min × 4 (retour utilisateur du 13/11).

    Couvre l'échec initial ET le retry manqué : les deux cartes #logs
    portent la politique, pas seulement le compteur « tentative 1/2 ».
    """
    patcher, fake = _avec_scheduler_actif()
    with patcher, patch.object(sup, "_envoyer_log") as mock_log:
        sup.noter_execution("lancements", "echec")
        fake.jobs.pop("retry_auto_lancements")
        sup._RETRIES_EN_COURS.add("lancements")
        try:
            sup.noter_execution("lancements", "echec")
        finally:
            sup._RETRIES_EN_COURS.discard("lancements")

    messages = [c.args[1] for c in mock_log.call_args_list]
    assert len(messages) == 2
    assert all("15 min × 2" in m for m in messages)
    assert all("5 min × 4" not in m for m in messages)
    assert all("exception" not in m.lower() for m in messages)
    assert all("au lieu de" not in m.lower() for m in messages)
    assert "problème détecté" in messages[0]
    assert "retry manqué" in messages[1]


def test_retry_manque_envoie_un_message_concis_avec_heure():
    """Un retry manqué produit UN message : heure de la prochaine tentative.

    Retour 10/11 : l'ancien message « requête manquée — retry programmé
    dans 5 min (tentative 1/4) ; en cas de nouvel échec… » était trop
    verbeux, et le deuxième échec ajoutait encore une alerte séparée.
    """
    patcher, fake = _avec_scheduler_actif()
    with patcher, patch.object(sup, "_envoyer_log") as mock_log:
        sup._RETRIES_EN_COURS.add("cometes")
        try:
            sup.noter_execution("cometes", "echec")
        finally:
            sup._RETRIES_EN_COURS.discard("cometes")

    assert len(fake.planifies) == 1
    assert mock_log.call_count == 1
    message = mock_log.call_args.args[1]
    assert "retry manqué" in message
    assert "prochaine tentative à" in message
    assert re.search(r"\d{1,2}h\d{2}", message)


def test_retry_epuise_envoie_un_message_final_sans_alerte_supplementaire():
    """À la borne, le dernier retry manqué le dit une fois, sans ajouter
    l'ancienne alerte « 2 échecs consécutifs »."""
    from sentinelle.core.budget_api import retry_du_module

    _delai, maxi = retry_du_module("cometes")
    patcher, fake = _avec_scheduler_actif()
    with patcher, patch.object(sup, "_envoyer_log") as mock_log:
        sup.noter_execution("cometes", "echec")       # initial : problème annoncé
        fake.jobs.pop("retry_auto_cometes")
        sup._RETRIES_EN_COURS.add("cometes")
        try:
            for _ in range(maxi - 1):
                sup.noter_execution("cometes", "echec")
                fake.jobs.pop("retry_auto_cometes")
            sup.noter_execution("cometes", "echec")   # dernier retry
        finally:
            sup._RETRIES_EN_COURS.discard("cometes")

    assert mock_log.call_count == maxi + 1
    assert "problème détecté" in mock_log.call_args_list[0].args[1]
    assert "plus de tentative" in mock_log.call_args.args[1]
    assert not any("échecs consécutifs" in c.args[1] for c in mock_log.call_args_list)


def test_retry_auto_execute_le_module_supervise():
    """Le job replanifié passe par executer_module (donc noté lui-même)."""
    from sentinelle import main as main_mod

    appels = []

    def _mod(date=None, dry_run=False):
        appels.append(1)
        return True

    patcher, fake = _avec_scheduler_actif()
    with patcher:
        sup.noter_execution("cometes", "echec")
        with patch.dict(main_mod.MODULES, {"cometes": _mod}):
            fake.jobs["retry_auto_cometes"]["func"]()
    assert appels == [1]


def test_retry_auto_max_2_puis_le_cron_reprend():
    """Échec → retry 1 → exécuté, re-échec → retry 2 → exécuté, re-échec
    → plus de retry auto (le cron naturel reprend, on ne martèle pas).

    La BORNE n'est plus écrite en dur : elle vient de
    `core.budget_api` (5 min × 4 depuis le 03/10, 15 min × 2 avant) —
    sinon ce test cassait à chaque changement de politique, et le
    simulacre de « borné » masquait le nouveau comportement."""
    from sentinelle.core.budget_api import retry_du_module

    _delai, maxi = retry_du_module("cometes")
    patcher, fake = _avec_scheduler_actif()
    with patcher, patch.object(sup, "_envoyer_log"):
        for _ in range(maxi):
            sup.noter_execution("cometes", "echec")                # retry planifié
            fake.jobs.pop("retry_auto_cometes")                     # (exécuté)
        sup.noter_execution("cometes", "echec")                    # borne atteinte
    assert len(fake.planifies) == maxi
    etat = db.charger_state(sup.ETAT_MODULE)["donnees_etat"]
    assert etat["retries_auto"]["cometes"] == maxi


def test_retry_auto_pas_de_doublon_en_attente():
    """Deux échecs rapprochés : un seul job en attente (le premier)."""
    patcher, fake = _avec_scheduler_actif()
    with patcher, patch.object(sup, "_envoyer_log"):
        sup.noter_execution("cometes", "echec")
        sup.noter_execution("cometes", "echec")
    ids = [p[1] for p in fake.planifies]
    assert ids.count("retry_auto_cometes") == 1


def test_ok_remise_a_zero_du_compteur_retries():
    """La borne de retries auto ne bloque QUE l'incident en cours : un
    `ok` purge le compteur, un nouvel incident peut de nouveau être rejoué."""
    patcher, fake = _avec_scheduler_actif()
    with patcher, patch.object(sup, "_envoyer_log"):
        sup.noter_execution("cometes", "echec")                    # retry 1
        fake.jobs.pop("retry_auto_cometes")                        # (exécuté, échec)
        sup.noter_execution("cometes", "echec")                    # retry 2 (borne)
        fake.jobs.pop("retry_auto_cometes")                        # (exécuté, échec)
        sup.noter_execution("cometes", "echec")                    # refusé (borne)
        sup.noter_execution("cometes", "ok")                      # ça remarche → purgé
        sup.noter_execution("cometes", "echec")                    # nouvel incident
    assert len(fake.planifies) == 3                             # retry nouveau possible


def test_plantage_ne_declenche_pas_de_retry_auto():
    """Un crash de code ne guérit pas en 15 min : pas de retry auto."""
    patcher, fake = _avec_scheduler_actif()
    with patcher, patch.object(sup, "_envoyer_log"):
        sup.noter_execution("cometes", "plantage")
    assert fake.planifies == []


def test_retry_auto_sans_scheduler_actif_silencieux():
    """--once / tests : pas de scheduler → pas de retry, pas de crash."""
    from sentinelle.core import scheduler as scheduler_mod

    with patch.object(scheduler_mod, "SCHEDULER_ACTIF", None):
        assert sup.noter_execution("apod", "echec") is None


# ── Fix 01/10 : la note du module prime sur le « ok » du wrapper ──

def test_module_qui_se_note_echec_nest_pas_ecrase_par_ok():
    """Un module qui note lui-même son échec API garde cette note : l'ancien
    écrasement par « ok » remettait echecs_consecutifs à 0 et purgeait
    retries_auto à CHAQUE cycle (flood « tentative 1/2 » du 01/10)."""
    from sentinelle import main as main_mod

    def _echec_api(date=None, dry_run=False):
        sup.noter_execution("testmod", "echec")
        return False

    with patch.dict(main_mod.MODULES, {"testmod": _echec_api}):
        main_mod.executer_module("testmod")

    etat = db.charger_state(sup.ETAT_MODULE)["donnees_etat"]
    assert etat["executions"]["testmod"]["issue"] == "echec"
    assert etat["echecs_consecutifs"]["testmod"] == 1


def test_plantage_ne_declenche_pas_de_retry_auto():
    """Un crash de code ne guérit pas en 15 min : pas de retry auto."""
    patcher, fake = _avec_scheduler_actif()
    with patcher, patch.object(sup, "_envoyer_log"):
        sup.noter_execution("cometes", "plantage")
    assert fake.planifies == []


def test_retry_auto_sans_scheduler_actif_silencieux():
    """--once / tests : pas de scheduler → pas de retry, pas de crash."""
    from sentinelle.core import scheduler as scheduler_mod

    with patch.object(scheduler_mod, "SCHEDULER_ACTIF", None):
        assert sup.noter_execution("apod", "echec") is None


# ── Fix 01/10 : la note du module prime sur le « ok » du wrapper ──

def test_module_qui_se_note_echec_nest_pas_ecrase_par_ok():
    """Un module qui note lui-même son échec API garde cette note : l'ancien
    écrasement par « ok » remettait echecs_consecutifs à 0 et purgeait
    retries_auto à CHAQUE cycle (flood « tentative 1/2 » du 01/10)."""
    from sentinelle import main as main_mod

    def _echec_api(date=None, dry_run=False):
        sup.noter_execution("testmod", "echec")
        return False

    with patch.dict(main_mod.MODULES, {"testmod": _echec_api}):
        main_mod.executer_module("testmod")

    etat = db.charger_state(sup.ETAT_MODULE)["donnees_etat"]
    assert etat["executions"]["testmod"]["issue"] == "echec"
    assert etat["echecs_consecutifs"]["testmod"] == 1


def test_chaine_retry_bornee_meme_avec_module_qui_se_note():
    """Reproduction du flood du 01/10 : chaque retry exécuté via
    executer_module réinvoquait le module (note « echec ») puis le wrapper
    notait « ok » → compteur purgé → « tentative 1/N » à l'infini.
    Avec le fix : la chaîne se poursuit jusqu'à la borne, puis le cron
    naturel reprend. Borne lue dans `core.budget_api` (4 depuis 03/10)."""
    from sentinelle import main as main_mod
    from sentinelle.core.budget_api import retry_du_module

    _delai, maxi = retry_du_module("cometes")

    def _echec_api(date=None, dry_run=False):
        sup.noter_execution("cometes", "echec")
        return False

    patcher, fake = _avec_scheduler_actif()
    with (
        patcher,
        patch.object(sup, "_envoyer_log"),
        patch.dict(main_mod.MODULES, {"cometes": _echec_api}),
    ):
        main_mod.executer_module("cometes")             # échec → retry 1 planifié
        assert len(fake.planifies) == 1
        for _ in range(maxi - 1):
            fake.jobs.pop("retry_auto_cometes")["func"]()   # retry exécuté → re-échec → suivant
        main_mod.executer_module("cometes")             # encore un échec : plus de retry

    assert len(fake.planifies) == maxi
    etat = db.charger_state(sup.ETAT_MODULE)["donnees_etat"]
    assert etat["retries_auto"]["cometes"] == maxi


def test_dry_run_dun_echec_api_ne_compte_pas():
    """Un dry-run qui échoue (API down) ne compte ni échec ni retry : rien
    n'aurait été envoyé. Avant le fix, il notait « echec » puis « ok »."""
    from sentinelle import main as main_mod

    def _echec_api(date=None, dry_run=False):
        sup.noter_execution("apod", "echec")
        return False

    patcher, fake = _avec_scheduler_actif()
    with (
        patcher,
        patch.object(sup, "_envoyer_log"),
        patch.dict(main_mod.MODULES, {"apod": _echec_api}),
    ):
        main_mod.executer_module("apod", dry_run=True)

    etat = db.charger_state(sup.ETAT_MODULE)["donnees_etat"]
    assert etat["executions"]["apod"]["issue"] == "dry_run"
    assert not etat["echecs_consecutifs"].get("apod")
    assert not etat["retries_auto"].get("apod")
    assert fake.planifies == []


def test_echecs_consecutifs_ne_spamment_pas():
    """Sans scheduler (tests, --once), les échecs ne produisent aucun
    message : le bruit #logs est réservé aux vrais retries manqués."""
    with patch.object(sup, "_envoyer_log") as mock_log:
        sup.noter_execution("apod", "echec")
        sup.noter_execution("apod", "echec")
        sup.noter_execution("apod", "echec")
        sup.noter_execution("apod", "echec")
    mock_log.assert_not_called()


def test_un_cycle_en_cours_n_est_pas_un_silence():
    """Retour 11/11 23:20 : `lancements` a été déclaré silencieux depuis
    29 min alors que son cycle de 22:00 travaillait encore (rapports
    Firefly + Gemini 503). Un cycle OUVERT vaut activité : pas d'alerte."""
    module = "lancements"
    now = datetime.now(timezone.utc)
    sched = {module: {"frequency": "*/10 * * * *", "enabled": True}}
    sup.noter_execution(module, "ok", quand=now - timedelta(minutes=29))
    sup.debut_cycle_module(module)
    try:
        with patch.object(sup, "_envoyer_log") as mock_log:
            assert sup.verifier_obligations(sched, maintenant=now) == []
        mock_log.assert_not_called()
    finally:
        sup.fin_cycle_module(module)


def test_un_cycle_bloque_au_dela_de_3x_alerte_quand_meme():
    """La borne existe : un cycle ouvert depuis plus de 3 × la limite n'est
    plus une activité normale, sinon un vrai blocage resterait muet."""
    module = "lancements"
    now = datetime.now(timezone.utc)
    sched = {module: {"frequency": "*/10 * * * *", "enabled": True}}
    sup.noter_execution(module, "ok", quand=now - timedelta(minutes=60))
    sup._DEBUTS_CYCLES[module] = now - timedelta(minutes=46)
    try:
        with patch.object(sup, "_envoyer_log") as mock_log:
            assert sup.verifier_obligations(sched, maintenant=now) == [module]
        assert mock_log.call_count == 1
    finally:
        sup._DEBUTS_CYCLES.pop(module, None)


def test_un_redemarrage_ne_cree_pas_de_fausse_alerte():
    """07/11 : quatre deploys en dix minutes. Le tick 10:30 UTC de
    `geocroiseurs` est tombé pendant le boot, et la supervision a crié
    « aucune exécution depuis 47 min » alors qu'aucun tick n'avait pu
    tourner entre-temps. Le chronomètre doit repartir du démarrage."""
    now = datetime.now(timezone.utc)
    sched = {"geocroiseurs": {"frequency": "*/30 * * * *", "enabled": True}}
    sup.noter_execution("geocroiseurs", "ok", quand=now - timedelta(minutes=47))

    # Boot il y a 17 min : le retard de 47 min est expliqué par l'arrêt.
    with patch.object(sup, "DEMARRAGE_PROCESSUS", now - timedelta(minutes=17)), \
         patch.object(sup, "_envoyer_log") as mock_log:
        assert sup.verifier_obligations(sched, maintenant=now) == []
        mock_log.assert_not_called()

    # Boot il y a 60 min : le module a eu le temps de tourner, silence réel.
    with patch.object(sup, "DEMARRAGE_PROCESSUS", now - timedelta(minutes=60)), \
         patch.object(sup, "_envoyer_log") as mock_log:
        assert sup.verifier_obligations(sched, maintenant=now) == ["geocroiseurs"]
        assert mock_log.call_count == 1


def test_grace_de_30_min_apres_un_boot_tardif():
    """15/11 11:59 : `geocroiseurs` n'avait plus tourné depuis 1 h 29
    (dernier passage 10:30 Paris), mais le service avait redémarré à
    11:44 — le tick de 11:30 était tombé pendant le boot. Le boot était
    bien APRÈS le dernier passage de plus de la limite (45 min), donc
    l'ancien plancher ne s'appliquait pas. Une grâce de 30 min après le
    boot doit laisser passer le premier tick, puis l'alerte reprend si
    le module reste silencieux."""
    now = datetime.now(timezone.utc)
    boot = now - timedelta(minutes=15)
    sched = {"geocroiseurs": {"frequency": "*/30 * * * *", "enabled": True}}
    sup.noter_execution("geocroiseurs", "ok", quand=boot - timedelta(minutes=74))

    with patch.object(sup, "DEMARRAGE_PROCESSUS", boot), \
         patch.object(sup, "_envoyer_log") as mock_log:
        # 11:59 : boot il y a 15 min, la grâce court encore.
        assert sup.verifier_obligations(sched, maintenant=now) == []
        mock_log.assert_not_called()

        # 12:15 : 31 min après le boot, la grâce est finie et rien n'a
        # tourné → le silence est réel, l'alerte part une fois.
        plus_tard = boot + timedelta(minutes=31)
        assert sup.verifier_obligations(sched, maintenant=plus_tard) == ["geocroiseurs"]
        assert mock_log.call_count == 1
