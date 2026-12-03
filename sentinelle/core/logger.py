import logging
from logging.handlers import RotatingFileHandler
import os
from functools import wraps
import sys

from sentinelle.core.config import config

# Configuration du logger
os.makedirs("logs", exist_ok=True)

scheduler_logger = logging.getLogger("scheduler")
scheduler_logger.setLevel(logging.DEBUG)

# Handler avec rotation (fichier) — les deux seuils viennent de la config
# (audit 03/10 : ils étaient recopiés en dur ici ET déclarés dans
# config.py, où LOG_BACKUP_COUNT n'était lu par PERSONNE).
file_handler = RotatingFileHandler(
    "logs/scheduler.log",
    maxBytes=config.LOG_MAX_SIZE,
    backupCount=config.LOG_BACKUP_COUNT,
    encoding='utf-8'  # Force UTF-8
)

# Handler console avec UTF-8
console_handler = logging.StreamHandler(sys.stdout)
console_handler.setLevel(logging.DEBUG)
console_handler.stream.reconfigure(encoding='utf-8')  # Force UTF-8 sur console

formatter = logging.Formatter(
    "%(asctime)s - %(name)s - %(levelname)s - [%(funcName)s] - %(message)s"
)
file_handler.setFormatter(formatter)
console_handler.setFormatter(formatter)

scheduler_logger.addHandler(file_handler)
scheduler_logger.addHandler(console_handler)


def safe_execution(func):
    """Décorateur pour exécuter une fonction avec gestion d'erreurs"""
    @wraps(func)
    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except Exception as e:
            scheduler_logger.exception(f"Erreur dans {func.__name__}: {e}")
            raise
    return wrapper