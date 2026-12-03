# sentinelle/core/api_client.py (nouveau ou modifié)

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from sentinelle.core.logger import scheduler_logger


def create_session_with_retries(
        retries=3,
        backoff_factor=0.5,
        status_forcelist=(429, 500, 502, 503, 504)
):
    """
    Crée une session requests avec retry automatique

    - 3 tentatives
    - Backoff exponentiel (0.5s, 1s, 2s)
    - Retry sur erreurs serveur
    """
    session = requests.Session()

    retry_strategy = Retry(
        total=retries,
        backoff_factor=backoff_factor,
        status_forcelist=status_forcelist,
        allowed_methods=["GET", "POST"]
    )

    adapter = HTTPAdapter(max_retries=retry_strategy)
    session.mount("http://", adapter)
    session.mount("https://", adapter)

    return session


# Utilisation dans les modules:

def fetch_lancements_with_retry():
    """Exemple avec retry intégré"""
    session = create_session_with_retries()

    try:
        scheduler_logger.info("📡 Requête API lancements...")
        response = session.get(
            "https://api.spacexdata.com/v4/launches/upcoming",
            timeout=10
        )
        response.raise_for_status()

        scheduler_logger.info(f"✅ Réponse reçue: {len(response.json())} lancements")
        return response.json()

    except requests.exceptions.ConnectionError as e:
        scheduler_logger.error(f"🔴 Erreur connexion API: {e}")
        return None
    except requests.exceptions.Timeout as e:
        scheduler_logger.error(f"⏱️  Timeout API: {e}")
        return None
    except requests.exceptions.HTTPError as e:
        scheduler_logger.error(f"🚫 Erreur HTTP {response.status_code}: {e}")
        return None
    finally:
        session.close()