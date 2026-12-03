import pytest
from datetime import datetime, timedelta
from sentinelle.core.scheduler import AlertScheduler
import time


class TestScheduler:

    def test_scheduler_start_stop(self):
        """Test 1.6.1 : Start/Stop"""
        scheduler = AlertScheduler()

        scheduler.start()
        assert scheduler.scheduler.running

        scheduler.stop()
        assert not scheduler.scheduler.running
        print("✅ Scheduler start/stop OK")

    def test_recurring_task(self):
        """Test 1.6.2 : Tâches récurrentes"""
        scheduler = AlertScheduler()
        scheduler.start()

        call_count = [0]

        def dummy_task():
            call_count[0] += 1

        job_id = scheduler.schedule_recurring_task(
            module_name="test_module",
            task_func=dummy_task,
            frequency_minutes=1
        )

        assert job_id in scheduler.jobs
        assert scheduler.jobs[job_id]['type'] == 'recurring'
        assert scheduler.jobs[job_id]['frequency_minutes'] == 1

        scheduler.stop()
        print(f"✅ Tâche récurrente planifiée: {job_id}")

    def test_one_time_task(self):
        """Test 1.6.3 : Tâches ponctuelles"""
        scheduler = AlertScheduler()
        scheduler.start()

        run_time = datetime.now() + timedelta(seconds=2)
        call_count = [0]

        def dummy_task():
            call_count[0] += 1

        job_id = scheduler.schedule_one_time_task(
            module_name="test_alert",
            task_func=dummy_task,
            run_at=run_time
        )

        assert job_id in scheduler.jobs
        assert scheduler.jobs[job_id]['type'] == 'one_time'

        # Attendre l'exécution
        time.sleep(3)

        # Vérifier que ça s'est exécuté
        assert call_count[0] >= 1

        scheduler.stop()
        print(f"✅ Tâche ponctuelle exécutée: {call_count[0]} fois")

    def test_list_jobs(self):
        """Liste les jobs"""
        scheduler = AlertScheduler()
        scheduler.start()

        scheduler.schedule_recurring_task("module_a", lambda: None, 5)
        scheduler.schedule_recurring_task("module_a", lambda: None, 10)
        scheduler.schedule_recurring_task("module_b", lambda: None, 15)

        all_jobs = scheduler.list_jobs()
        module_a_jobs = scheduler.list_jobs("module_a")

        assert len(all_jobs) == 3
        assert len(module_a_jobs) == 2

        scheduler.stop()
        print(f"✅ Liste jobs: {len(all_jobs)} total, {len(module_a_jobs)} pour module_a")

    def test_remove_job(self):
        """Test suppression de tâche"""
        scheduler = AlertScheduler()
        scheduler.start()

        job_id = scheduler.schedule_recurring_task("test", lambda: None, 5)
        assert job_id in scheduler.jobs

        removed = scheduler.remove_job(job_id)
        assert removed
        assert job_id not in scheduler.jobs

        scheduler.stop()
        print(f"✅ Tâche supprimée: {job_id}")

    def test_next_run_times(self):
        """Récupère les prochaines exécutions"""
        scheduler = AlertScheduler()
        scheduler.start()

        scheduler.schedule_recurring_task("a", lambda: None, 5)
        scheduler.schedule_recurring_task("b", lambda: None, 10)

        next_runs = scheduler.get_next_run_times(5)

        assert len(next_runs) > 0
        assert all('next_run' in item for item in next_runs)

        scheduler.stop()
        print(f"✅ Prochaines exécutions: {len(next_runs)} planifiées")

    def test_jour_cron_vers_aps_mapping(self):
        """Conversion cron STANDARD → APScheduler (bug révélé le 05/11)."""
        from sentinelle.core.scheduler import jour_cron_vers_aps

        assert jour_cron_vers_aps("*") == "*"
        assert jour_cron_vers_aps("1") == "0"    # lundi
        assert jour_cron_vers_aps("0") == "6"    # dimanche
        assert jour_cron_vers_aps("7") == "6"    # dimanche (variante cron)
        assert jour_cron_vers_aps("1,3,5") == "0,2,4"
        assert jour_cron_vers_aps("1-5") == "0-4"
        assert jour_cron_vers_aps("mon") == "mon"  # déjà au format APS

    def test_cron_lundi_est_planifie_un_lundi(self):
        """Bug réel du 05/11 : `0 7 * * 1` (anecdote publique du lundi)
        était planifié le MARDI par APScheduler, qui compte 0=lundi.
        Le boot VM affichait « prochain passage : 2026-11-10 » (mardi)."""
        scheduler = AlertScheduler()
        scheduler.start()
        try:
            job_id = scheduler.schedule_recurring_task(
                module_name="anecdotes_public",
                task_func=lambda: None,
                cron_expression="0 7 * * 1",
            )
            job = scheduler.scheduler.get_job(job_id)
            assert job.next_run_time.weekday() == 0  # lundi
            assert job.next_run_time.hour == 7
        finally:
            scheduler.stop()

    def test_cron_dimanche_est_planifie_un_dimanche(self):
        """Le digest public `0 20 * * 0` partait le LUNDI avant le fix."""
        scheduler = AlertScheduler()
        scheduler.start()
        try:
            job_id = scheduler.schedule_recurring_task(
                module_name="diffusion_publique",
                task_func=lambda: None,
                cron_expression="0 20 * * 0",
            )
            job = scheduler.scheduler.get_job(job_id)
            assert job.next_run_time.weekday() == 6  # dimanche
            assert job.next_run_time.hour == 20
        finally:
            scheduler.stop()


if __name__ == '__main__':
    pytest.main([__file__, '-v', '-s'])