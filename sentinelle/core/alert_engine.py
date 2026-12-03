# sentinelle/core/alert_engine.py

from abc import ABC, abstractmethod
from datetime import datetime, timedelta
from typing import Dict, List, Any, Optional
from dataclasses import dataclass, field
import hashlib


@dataclass
class AlertLevel:
    """Représente un palier d'alerte"""
    name: str
    trigger_delta: timedelta
    triggered: bool = False
    triggered_at: Optional[datetime] = None

    def should_trigger(self, event_time: datetime, now: datetime) -> bool:
        """Vérifie si ce palier doit être déclenché"""
        target_time = event_time - self.trigger_delta
        return now >= target_time and not self.triggered


@dataclass
class Event:
    """Événement avec paliers d'alertes"""
    ref_id: str
    name: str
    event_time: datetime
    data: Dict[str, Any]
    levels: List[AlertLevel] = field(default_factory=list)  # ← DÉFAUT VIDE
    created_at: datetime = field(default_factory=datetime.now)
    last_date_check: Optional[datetime] = None
    hash: str = ""

    def __post_init__(self):
        self.compute_hash()

    def compute_hash(self) -> str:
        """Génère un hash pour anti-doublon"""
        content = f"{self.ref_id}_{self.name}_{self.event_time.isoformat()}"
        self.hash = hashlib.md5(content.encode()).hexdigest()
        return self.hash


class BaseModule(ABC):
    """Interface commune pour tous les modules"""

    def __init__(self, config: Dict[str, Any] = None):
        self.config = config or {}

    @abstractmethod
    def fetch(self) -> List[Dict[str, Any]]:
        """Récupère les données brutes"""
        pass

    @abstractmethod
    def normalize(self, raw_data: Dict[str, Any]) -> Event:
        """Convertit en Event avec paliers"""
        pass

    @abstractmethod
    def format(self, event: Event) -> str:
        """Formate pour affichage Discord"""
        pass

    def get_alert_levels(self, event_time: datetime) -> List[AlertLevel]:
        """Génère les paliers en fonction de la date de l'événement"""
        now = datetime.now()
        levels = []

        # T-7 jours
        level_7d = AlertLevel("T-7 jours", timedelta(days=7))
        if event_time - timedelta(days=7) >= now:  # Pas encore passé
            levels.append(level_7d)

        # T-24 heures
        level_24h = AlertLevel("T-24 heures", timedelta(hours=24))
        if event_time - timedelta(hours=24) >= now:
            levels.append(level_24h)

        # T-15 minutes
        level_15m = AlertLevel("T-15 minutes", timedelta(minutes=15))
        if event_time - timedelta(minutes=15) >= now:
            levels.append(level_15m)

        # LIFTOFF (au moment de l'événement)
        level_liftoff = AlertLevel("🔴 LIFTOFF", timedelta(seconds=0))
        if event_time >= now:
            levels.append(level_liftoff)

        return levels


class AlertEngine:
    """Moteur d'alertes central"""

    def __init__(self, db=None):
        self.db = db
        self.modules: Dict[str, BaseModule] = {}
        self.processed_hashes: set = set()

    def register_module(self, name: str, module: BaseModule):
        """Enregistre un module"""
        self.modules[name] = module

    def check_duplicate(self, event: Event) -> bool:
        """Vérifie si l'événement a déjà été traité"""
        return event.hash in self.processed_hashes

    def detect_date_change(self, old_event: Event, new_event: Event) -> bool:
        """Détecte un changement de date"""
        return old_event.event_time != new_event.event_time

    def process_all_modules(self) -> List[tuple]:
        """Traite tous les modules et génère les alertes"""
        alerts = []

        for module_name, module in self.modules.items():
            try:
                # 1. Fetch
                raw_data_list = module.fetch()

                for raw_data in raw_data_list:
                    # 2. Normalize
                    event = module.normalize(raw_data)

                    # 3. Ajouter les paliers
                    event.levels = module.get_alert_levels(event.event_time)

                    # 4. Vérifier anti-doublon
                    if self.check_duplicate(event):
                        continue

                    # 5. Générer les alertes pour chaque palier
                    for level in event.levels:
                        alerts.append((module_name, event, level))

                    # 6. Marquer comme traité
                    self.processed_hashes.add(event.hash)

            except Exception as e:
                print(f"❌ Erreur dans {module_name}: {e}")

        return alerts