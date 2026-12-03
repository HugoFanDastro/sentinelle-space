"""
Wrapper d'isolation d'erreurs pour les tâches du scheduler (1.7.2).
Un module qui plante ne doit jamais bloquer les autres.
"""
import traceback
from functools import wraps
from sentinelle.core.logger import scheduler_logger


def safe_execution(func=None, *, critical=False):
    """
    Décorateur d'isolation d'erreurs.

    Usage:
        @safe_execution
        def ma_tache(): ...

        @safe_execution(critical=True)  # envoie aussi une alerte Discord
        def tache_importante(): ...
    """
    def decorator(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            scheduler_logger.info(f"▶️  Démarrage: {f.__name__}")
            try:
                result = f(*args, **kwargs)
                scheduler_logger.info(f"✅ Succès: {f.__name__}")
                return result
            except Exception as e:
                error_msg = str(e)
                tb = traceback.format_exc()
                scheduler_logger.error(
                    f"❌ ERREUR dans {f.__name__}: {error_msg}\n{tb}",
                    exc_info=False
                )

                if critical:
                    try:
                        from sentinelle.core.discord_log_handler import send_error_to_discord
                        send_error_to_discord(f.__name__, error_msg, tb)
                    except Exception as discord_err:
                        scheduler_logger.error(f"❌ Impossible d'alerter Discord: {discord_err}")

                return None

        return wrapper

    if func is not None:
        return decorator(func)
    return decorator