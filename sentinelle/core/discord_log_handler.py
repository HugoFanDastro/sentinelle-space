"""
Envoi des erreurs critiques vers le salon Discord #logs via webhook.

P07 (28/11/2026) : si le webhook de maintenance est lui-même indisponible,
l'alerte ne doit pas disparaître. Elle reste dans journalctl via
`scheduler_logger.critical` et dans un fichier JSONL local, sans URL de
webhook et sans secret. Aucun renvoi automatique n'est tenté : le fichier
sert de preuve à relire, pas de file de republication.
"""
import json
import re
import threading
from datetime import datetime, timezone
from pathlib import Path

import requests

from sentinelle.core.logger import scheduler_logger
from sentinelle.core.config import config

#: Repli local, volontairement dans le dossier de logs déjà utilisé par
#: l'application. Il ne contient que l'horodatage, le module et le message.
FICHIER_REPLI = Path("logs/alertes_non_delivrees.jsonl")
#: Un fichier de preuve ne doit pas remplir le disque si un webhook reste
#: cassé pendant des semaines.
TAILLE_MAX_REPLI = 1_000_000
_URL = re.compile(r"https?://\S+")
#: Motifs de secrets qui pourraient apparaître dans un message d'erreur
#: (token Discord, clé API, en-tête Authorization). Le JSONL ne doit
#: jamais devenir une fuite parallèle du .env.
_SECRET = re.compile(
    r"(?i)\bBot\s+\S+|\bBearer\s+\S+|"
    r"\b(?:token|api[_-]?key|secret|authorization)\s*[=:]\s*(?:Bearer\s+)?\S+"
)

#: Garde de réentrance : un envoi d'alerte ne doit jamais se rappeler
#: lui-même via un handler de logs ou un chemin d'erreur Discord.
_ENVOI_LOCAL = threading.local()


def _sans_url(texte: str) -> str:
    """Neutralise URL et secrets avant toute écriture locale."""
    nettoye = _URL.sub("<url>", str(texte or ""))
    nettoye = _SECRET.sub("<secret>", nettoye)
    return nettoye[:4000]


def consigner_repli(module_name: str, message: str) -> None:
    """Trace une alerte non délivrée localement, sans donnée sensible."""
    entree = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "module": _sans_url(module_name),
        "message": _sans_url(message),
    }
    try:
        FICHIER_REPLI.parent.mkdir(parents=True, exist_ok=True)
        if FICHIER_REPLI.exists() and FICHIER_REPLI.stat().st_size >= TAILLE_MAX_REPLI:
            FICHIER_REPLI.replace(FICHIER_REPLI.with_suffix(".jsonl.1"))
        with FICHIER_REPLI.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entree, ensure_ascii=False) + "\n")
        scheduler_logger.critical(
            "ALERTE NON DÉLIVRÉE [%s] : %s", module_name, _sans_url(message)
        )
    except Exception as exc:  # le repli ne doit jamais masquer l'incident
        scheduler_logger.critical(
            "ALERTE NON DÉLIVRÉE [%s] : %s (repli local impossible : %s)",
            module_name,
            _sans_url(message),
            type(exc).__name__,
        )


def _envoyer_alerte(
    module_name: str,
    error_msg: str,
    traceback_str: str = "",
    public: bool = False,
) -> bool:
    """
    Envoie une alerte d'erreur critique via webhook Discord (#logs).
    Synchrone, rapide, pas de login bot nécessaire.

    `public=True` route l'alerte vers le `#logs` du serveur public et
    n'a AUCUN repli vers le webhook privé : une panne d'un module public
    ne doit pas créer de message dans le serveur privé.

    Retourne True seulement si le webhook a répondu 2xx. Tout échec est
    conservé dans journalctl et dans `FICHIER_REPLI`.
    """
    try:
        if public:
            webhook_url = config.get_webhook_public("logs")
        else:
            webhook_url = config.get_webhook("logs")
    except Exception as e:
        scheduler_logger.error(f"❌ Impossible de récupérer le webhook logs: {e}")
        consigner_repli(module_name, f"Webhook logs indisponible : {e}")
        return False

    if not webhook_url:
        scheduler_logger.error(
            "❌ Webhook %s 'logs' vide ou introuvable, alerte non envoyée",
            "public" if public else "privé",
        )
        consigner_repli(module_name, "Webhook logs absent")
        return False

    embed = {
        "title": f"❌ ERREUR CRITIQUE — {module_name}",
        "description": error_msg[:4000],
        "color": 0xE74C3C,  # rouge
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "footer": {
            "text": (
                "RADAR CELESTE · Erreur système"
                if public else
                "SENTINELLE SPATIALE · Erreur système"
            )
        },
    }

    if traceback_str:
        embed["fields"] = [{
            "name": "Traceback",
            "value": f"```py\n{traceback_str[:1000]}\n```",
            "inline": False
        }]

    payload = {"embeds": [embed]}

    try:
        response = requests.post(webhook_url, json=payload, timeout=5)
        if 200 <= response.status_code < 300:
            scheduler_logger.info(f"📢 Alerte Discord envoyée pour {module_name}")
            return True
        scheduler_logger.error(
            f"❌ Échec envoi webhook Discord ({response.status_code}): {response.text}"
        )
        consigner_repli(
            module_name,
            f"{error_msg} (HTTP {response.status_code})",
        )
        return False
    except Exception as e:
        scheduler_logger.error(f"❌ Erreur réseau envoi webhook Discord: {e}")
        consigner_repli(
            module_name,
            f"{error_msg} ({type(e).__name__})",
        )
        return False


def send_error_to_discord(
    module_name: str,
    error_msg: str,
    traceback_str: str = "",
    public: bool = False,
) -> bool:
    """Envoie une alerte critique, avec garde de réentrance.

    P08 : un handler de logs ou un appel indirect pourrait rappeler cette
    fonction pendant qu'elle échoue. La garde thread-local évite alors une
    récursion infinie ; le premier appel reste seul responsable du repli
    JSONL. Aucun nouveau service, aucun renvoi automatique.
    """
    if getattr(_ENVOI_LOCAL, "actif", False):
        scheduler_logger.critical(
            "ALERTE NON DÉLIVRÉE [%s] : récursion d'envoi évitée",
            _sans_url(module_name),
        )
        return False
    _ENVOI_LOCAL.actif = True
    try:
        return _envoyer_alerte(module_name, error_msg, traceback_str, public)
    finally:
        _ENVOI_LOCAL.actif = False
