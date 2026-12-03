"""Client for The Space Devs Launch Library 2 API (v2.0.0)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Mapping

import requests

from sentinelle.core.env_file import charger_env

LL2_LAUNCHES_URL = "https://lldev.thespacedevs.com/api/2.0.0/launches/"
DEFAULT_TIMEOUT = 15

# Charge l'environnement du projet (ou le fichier externe choisi par
# SENTINELLE_ENV_FILE). NASA_API_KEY reste disponible pour les autres
# clients ; l'endpoint public LL2 n'en a pas besoin.
_PROJECT_ROOT = Path(__file__).resolve().parents[3]
ENV_FILE = charger_env(defaut=_PROJECT_ROOT / ".env")
NASA_KEY = os.getenv("NASA_API_KEY") or os.getenv("NASA_KEY")


def parse_launches(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Convert an LL2 response into the application's small launch schema.

    LL2 returns a paginated object with a ``results`` list. Missing nested
    objects are handled without raising so a partially populated API record
    remains usable by callers.
    """
    results = payload.get("results", [])
    if not isinstance(results, list):
        raise ValueError("LL2 response field 'results' must be a list")

    launches: list[dict[str, Any]] = []
    for item in results:
        if not isinstance(item, Mapping):
            continue
        provider = item.get("launch_service_provider") or {}
        rocket = item.get("rocket") or {}
        configuration = rocket.get("configuration") if isinstance(rocket, Mapping) else {}
        pad = item.get("pad") or {}
        location = pad.get("location") if isinstance(pad, Mapping) else {}

        launches.append(
            {
                "id": item.get("id"),
                "name": item.get("name") or "Unnamed launch",
                "net": item.get("net"),
                "status": (item.get("status") or {}).get("name") if isinstance(item.get("status"), Mapping) else item.get("status"),
                "provider": provider.get("name") if isinstance(provider, Mapping) else None,
                "rocket": configuration.get("full_name") if isinstance(configuration, Mapping) else None,
                "pad": pad.get("name") if isinstance(pad, Mapping) else None,
                "location": location.get("name") if isinstance(location, Mapping) else None,
                "image": item.get("image"),
                "url": item.get("webcast_live") or item.get("url"),
                "description": item.get("mission", {}).get("description") if isinstance(item.get("mission"), Mapping) else None,
            }
        )
    return launches


def fetch_launches(
    *,
    limit: int = 20,
    session: requests.Session | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    **params: Any,
) -> list[dict[str, Any]]:
    """Fetch and parse launches from LL2.

    Additional keyword arguments are passed as LL2 query parameters, allowing
    callers to use filters such as ``net__gte`` and ``ordering``.
    """
    if limit < 1:
        raise ValueError("limit must be positive")
    query = {"limit": limit, **params}
    client = session or requests.Session()
    try:
        response = client.get(LL2_LAUNCHES_URL, params=query, timeout=timeout)
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, Mapping):
            raise ValueError("LL2 response must be a JSON object")
        return parse_launches(payload)
    finally:
        if session is None:
            client.close()


# Convenient backwards-compatible alias for callers that use get_* naming.
get_launches = fetch_launches
