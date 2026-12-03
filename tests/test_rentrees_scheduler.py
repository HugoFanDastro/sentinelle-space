"""Planification du suivi TIP sous 12 h et présence dans l'audit budget."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from sentinelle.core import budget_api
from sentinelle.core.config import config
from sentinelle.modules.rentrees import rentrees_service as svc


MAINTENANT = datetime(2026, 11, 22, 12, 0, tzinfo=timezone.utc)


class _SchedulerFactice:
    def __init__(self):
        self.scheduler = SimpleNamespace(running=True)
        self.jobs = []
        self.job_existant = None

    def get_job(self, job_id):
        return self.job_existant

    def schedule_one_time_task(self, **kwargs):
        self.jobs.append(kwargs)


def _tip(heures, base=MAINTENANT):
    return svc.normaliser_tip({
        "NORAD_CAT_ID": "25544",
        "ID": "tip-1",
        "DECAY_EPOCH": (base + timedelta(hours=heures)).isoformat(),
    })


def test_une_rentree_sous_12h_programme_un_one_shot_a_10_min():
    sched = _SchedulerFactice()
    with patch("sentinelle.core.scheduler.SCHEDULER_ACTIF", sched):
        programme = svc.planifier_prochain_passage(
            {"25544": _tip(5)}, MAINTENANT
        )

    assert programme is True
    assert len(sched.jobs) == 1
    assert sched.jobs[0]["module_name"] == "rentrees"
    assert sched.jobs[0]["task_id"].startswith("rentrees_imminent_")
    assert sched.jobs[0]["run_at"] == MAINTENANT + timedelta(minutes=10)


def test_pas_de_one_shot_si_la_rentree_est_au_dela_de_12h():
    sched = _SchedulerFactice()
    with patch("sentinelle.core.scheduler.SCHEDULER_ACTIF", sched):
        assert svc.planifier_prochain_passage({"25544": _tip(20)}, MAINTENANT) is False

    assert sched.jobs == []


def test_pas_de_doublon_dans_la_meme_tranche_de_10_min():
    sched = _SchedulerFactice()
    sched.job_existant = object()
    with patch("sentinelle.core.scheduler.SCHEDULER_ACTIF", sched):
        assert svc.planifier_prochain_passage({"25544": _tip(5)}, MAINTENANT) is False

    assert sched.jobs == []


def test_hook_de_boot_rearme_depuis_l_etat_sans_reseau():
    sched = _SchedulerFactice()
    maintenant = datetime.now(timezone.utc)
    etat = {
        "tips": {"25544": _tip(2, base=maintenant)},
        "sent": {}, "satcat": {}, "events": {},
    }
    with patch.object(svc, "_charger_etat", return_value=etat), \
         patch("sentinelle.core.scheduler.SCHEDULER_ACTIF", sched):
        assert svc.planifier_si_imminent() is True

    assert len(sched.jobs) == 1


def test_rentrees_est_active_et_auditee():
    cfg = config.SCHEDULER_CONFIG["rentrees"]
    assert cfg["enabled"] is True
    assert cfg["frequency"] == "5 * * * *"

    budget = next(b for b in budget_api.BUDGETS if b.module == "rentrees")
    assert budget.hote == "space-track.org"
    assert budget.req_par_cycle == 2
    assert budget.req_par_cycle_max == 4
    assert "rentrees" in budget_api.CACHE_PAR_MODULE
