import pytest
from datetime import datetime, timedelta
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sentinelle.core.scheduler import AlertScheduler
from sentinelle.models.scheduler_state import Base, SchedulerState
import json
import time

# BD temporaire pour les tests
TEST_DB = "sqlite:///:memory:"


class TestSchedulerPersistence:

    @pytest.fixture
    def db_session(self):
        """Crée une session BDD temporaire"""
        engine = create_engine(TEST_DB)
        Base.metadata.create_all(engine)
        Session = sessionmaker(bind=engine)
        session = Session()
        yield session
        session.close()

    def test_save_recurring_job(self, db_session):
        """Test 1.6.4.1 : Sauvegarde tâche récurrente"""
        scheduler = AlertScheduler()
        scheduler.start()

        # Créer une tâche récurrente
        job_id = scheduler.schedule_recurring_task(
            module_name="test_module",
            task_func=lambda: None,
            frequency_minutes=10
        )

        # Sauvegarder en BDD
        scheduler.save_jobs_state(db_session)

        # Vérifier en BDD
        state = db_session.query(SchedulerState).filter_by(job_id=job_id).first()
        assert state is not None
        assert state.module_name == "test_module"
        assert state.job_type == "recurring"

        config = json.loads(state.config)
        assert config['frequency_minutes'] == 10

        print(f"✅ Tâche récurrente sauvegardée : {job_id}")
        scheduler.stop()

    def test_save_one_time_job(self, db_session):
        """Test 1.6.4.2 : Sauvegarde tâche ponctuelle"""
        scheduler = AlertScheduler()
        scheduler.start()

        run_time = datetime.now() + timedelta(minutes=5)

        # Créer une tâche ponctuelle
        job_id = scheduler.schedule_one_time_task(
            module_name="alert_module",
            task_func=lambda: None,
            run_at=run_time
        )

        # Sauvegarder en BDD
        scheduler.save_jobs_state(db_session)

        # Vérifier en BDD
        state = db_session.query(SchedulerState).filter_by(job_id=job_id).first()
        assert state is not None
        assert state.module_name == "alert_module"
        assert state.job_type == "one_time"

        print(f"✅ Tâche ponctuelle sauvegardée : {job_id}")
        scheduler.stop()

    def test_restore_recurring_job(self, db_session):
        """Test 1.6.4.3 : Restaure tâche récurrente"""
        # Première instance : crée et sauvegarde
        scheduler1 = AlertScheduler()
        scheduler1.start()

        job_id = scheduler1.schedule_recurring_task(
            module_name="spacex",
            task_func=lambda: None,
            frequency_minutes=15
        )
        scheduler1.save_jobs_state(db_session)
        scheduler1.stop()

        print(f"💾 Sauvegardé : {job_id}")

        # Deuxième instance : restaure depuis BDD
        scheduler2 = AlertScheduler()
        scheduler2.start()
        scheduler2.restore_jobs_state(db_session)

        # Vérifier que le job est restauré
        assert job_id in scheduler2.jobs
        assert scheduler2.jobs[job_id]['module'] == "spacex"

        print(f"📂 Restauré : {job_id}")
        scheduler2.stop()

    def test_multiple_jobs_persistence(self, db_session):
        """Test 1.6.4.4 : Plusieurs jobs"""
        scheduler = AlertScheduler()
        scheduler.start()

        # Créer plusieurs jobs
        job1 = scheduler.schedule_recurring_task("nasa", lambda: None, 20)
        job2 = scheduler.schedule_recurring_task("spacex", lambda: None, 30)
        job3 = scheduler.schedule_one_time_task(
            "alert",
            lambda: None,
            datetime.now() + timedelta(hours=1)
        )

        scheduler.save_jobs_state(db_session)

        # Vérifier
        states = db_session.query(SchedulerState).filter_by(is_active=True).all()
        assert len(states) == 3

        modules = {s.module_name for s in states}
        assert modules == {"nasa", "spacex", "alert"}

        print(f"✅ {len(states)} jobs sauvegardés")
        scheduler.stop()