"""
Mécanisme de retry avec backoff exponentiel (1.7.3).
"""
import time
from functools import wraps
from sentinelle.core.logger import scheduler_logger


def retry(max_attempts: int = 3, base_delay: float = 2.0, exceptions=(Exception,)):
    """
    Décorateur de retry avec backoff exponentiel.

    Args:
        max_attempts: nombre max de tentatives
        base_delay: délai initial en secondes (doublé à chaque échec)
        exceptions: tuple des exceptions à intercepter

    Usage:
        @retry(max_attempts=3, base_delay=2)
        def appel_api(): ...
    """
    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            last_exception = None

            for attempt in range(1, max_attempts + 1):
                try:
                    return func(*args, **kwargs)
                except exceptions as e:
                    last_exception = e
                    if attempt < max_attempts:
                        delay = base_delay * (2 ** (attempt - 1))
                        scheduler_logger.warning(
                            f"⚠️  Tentative {attempt}/{max_attempts} échouée pour "
                            f"{func.__name__}: {e}. Retry dans {delay:.1f}s..."
                        )
                        time.sleep(delay)
                    else:
                        scheduler_logger.error(
                            f"❌ Toutes les tentatives ont échoué pour {func.__name__}: {e}"
                        )

            raise last_exception

        return wrapper

    return decorator