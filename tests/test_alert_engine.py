# tests/test_alert_engine.py

import pytest
from datetime import datetime, timedelta
from sentinelle.core.alert_engine import (
    AlertLevel, Event, BaseModule, AlertEngine
)


class MockModule(BaseModule):
    """Module fictif pour tester l'engine"""

    def __init__(self, config=None):
        super().__init__(config or {})
        self.mock_data = []

    def fetch(self) -> list:
        return self.mock_data

    def normalize(self, raw_data: dict) -> Event:
        return Event(
            ref_id=raw_data['id'],
            name=raw_data['name'],
            event_time=raw_data['event_time'],
            data=raw_data
        )

    def format(self, event: Event) -> str:
        return f"📡 {event.name} à {event.event_time}"


class TestAlertLevel:
    def test_alert_level_trigger(self):
        """Un palier se déclenche au bon moment"""
        now = datetime.now()
        event_time = now + timedelta(days=7)

        level = AlertLevel("T-7 jours", timedelta(days=7))
        assert level.should_trigger(event_time, now) == True
        print("✅ Palier T-7j se déclenche")

    def test_alert_levels_generation(self):
        """Génération des paliers"""
        module = MockModule()
        now = datetime.now()
        event_time = now + timedelta(days=10)

        levels = module.get_alert_levels(event_time)

        assert len(levels) == 4
        assert levels[0].name == "T-7 jours"
        assert levels[-1].name == "🔴 LIFTOFF"
        print(f"✅ {len(levels)} paliers générés")

    def test_ignore_past_levels(self):
        """Ignorer paliers déjà passés"""
        module = MockModule()
        now = datetime.now()
        event_time = now + timedelta(hours=12)  # Passé T-24h

        levels = module.get_alert_levels(event_time)
        level_names = [lvl.name for lvl in levels]

        assert "T-24 heures" not in level_names
        assert "T-15 minutes" in level_names
        print("✅ Paliers passés ignorés")


class TestEvent:
    def test_event_hash_generation(self):
        """Deux événements identiques = même hash"""
        event1 = Event(
            ref_id="LAUNCH-001",
            name="Falcon Heavy",
            event_time=datetime(2026, 10, 15, 1, 0),
            data={}
        )
        event2 = Event(
            ref_id="LAUNCH-001",
            name="Falcon Heavy",
            event_time=datetime(2026, 10, 15, 1, 0),
            data={}
        )
        assert event1.hash == event2.hash
        print(f"✅ Hash généré: {event1.hash}")

    def test_event_hash_different(self):
        """Deux événements différents = hashes différents"""
        event1 = Event(
            ref_id="LAUNCH-001",
            name="Falcon Heavy",
            event_time=datetime(2026, 10, 15, 1, 0),
            data={}
        )
        event2 = Event(
            ref_id="LAUNCH-002",
            name="Falcon 9",
            event_time=datetime(2026, 10, 16, 2, 0),
            data={}
        )
        assert event1.hash != event2.hash
        print(f"✅ Hashes différents: {event1.hash} vs {event2.hash}")


class TestAlertEngine:
    def test_module_registration(self):
        """Enregistrer un module"""
        engine = AlertEngine(db=None)
        module = MockModule()
        engine.register_module("test", module)

        assert "test" in engine.modules
        print("✅ Module enregistré")

    def test_duplicate_detection(self):
        """Anti-doublon"""
        engine = AlertEngine(db=None)

        event = Event(
            ref_id="TEST-001",
            name="Test Event",
            event_time=datetime.now() + timedelta(days=7),
            data={}
        )

        assert engine.check_duplicate(event) == False
        engine.processed_hashes.add(event.hash)
        assert engine.check_duplicate(event) == True
        print(f"✅ Anti-doublon: {event.hash}")

    def test_date_change_detection(self):
        """Détection changement de date"""
        old_event = Event(
            ref_id="LAUNCH-001",
            name="Falcon Heavy",
            event_time=datetime(2026, 10, 15, 1, 0),
            data={}
        )

        new_event = Event(
            ref_id="LAUNCH-001",
            name="Falcon Heavy",
            event_time=datetime(2026, 10, 16, 2, 0),
            data={}
        )

        engine = AlertEngine(db=None)
        changed = engine.detect_date_change(old_event, new_event)

        assert changed == True
        print(f"✅ Changement détecté")

    def test_full_pipeline(self):
        """Pipeline complet"""
        engine = AlertEngine(db=None)
        module = MockModule()

        now = datetime.now()
        module.mock_data = [
            {
                'id': 'MOCK-001',
                'name': 'Test Launch',
                'event_time': now + timedelta(hours=10),
            }
        ]

        engine.register_module("mock", module)
        alerts = engine.process_all_modules()

        assert len(alerts) >= 2
        print(f"✅ {len(alerts)} alertes générées")
        for module_name, event, level in alerts:
            print(f"   - {level.name} pour {event.name}")