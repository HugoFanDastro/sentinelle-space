"""Journal de bord EXCLUSIF du serveur public (15/11/2026).

Le `#logs` du serveur communautaire n'est plus un miroir du `#logs` privé :
recopier les erreurs, la supervision et le battement de cœur n'apportait
rien aux admins, qui ont déjà le salon privé. Le salon public reçoit
désormais un **journal de bord propre au serveur public** :

  - les messages réellement publiés aujourd'hui dans les salons publics ;
  - leur répartition par salon ;
  - la dernière publication et l'état du pont temps réel.

Aucun payload privé n'est copié, aucun appel API n'est fait : tout vient de
`posted_messages` (`webhook_utilise = public:*`) et de l'état du curseur
`diffusion_temps_reel`. Le journal est donc bien un contenu **exclusif** au
serveur public, pas un doublon du privé.

Le salon reste réservé au rôle `👑 Admin` côté Discord ; l'embed est
volontairement court (une journée), pour que le salon reste lisible.
"""

import logging
from collections import Counter
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import requests

from sentinelle.core import database as db
from sentinelle.core import public_style
from sentinelle.core.config import config
from sentinelle.core.libelles_publics import (
    libelle_palier_public as _palier_lisible,
    libelle_salon_public as _nom_salon,
)

logger = logging.getLogger(__name__)

PARIS = ZoneInfo("Europe/Paris")
ETAT_MODULE = "journal_public"

JOURS_FR = (
    "lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche",
)
MOIS_FR = (
    "", "janvier", "février", "mars", "avril", "mai", "juin", "juillet",
    "août", "septembre", "octobre", "novembre", "décembre",
)


def webhook_public_logs() -> str | None:
    """URL du webhook public `#logs`, ou None si le journal n'est pas réglé."""
    try:
        return config.get_webhook_public("logs")
    except Exception:
        return None


def _maintenant(now: datetime | None = None) -> datetime:
    return now or datetime.now(timezone.utc)


def _jour_paris(now: datetime | None = None) -> tuple[datetime, datetime]:
    """Bornes UTC de la journée civile de Paris (00:00 → maintenant)."""
    instant = _maintenant(now).astimezone(PARIS)
    debut = instant.replace(hour=0, minute=0, second=0, microsecond=0)
    return debut.astimezone(timezone.utc), instant.astimezone(timezone.utc)


def _date_lisible(instant: datetime) -> str:
    local = instant.astimezone(PARIS)
    return f"{JOURS_FR[local.weekday()]} {local.day} {MOIS_FR[local.month]}"


def _messages_publics(now: datetime | None = None) -> list[dict]:
    """Messages réellement poussés sur le public aujourd'hui."""
    debut, fin = _jour_paris(now)
    messages = db.get_messages_par_periode(debut.isoformat(), fin.isoformat())
    return [
        message for message in messages
        if str(message.get("webhook_utilise") or "").startswith("public:")
        and message.get("webhook_utilise") != "public:logs"
    ]


def collecter_jour(now: datetime | None = None) -> dict:
    """Agrège l'activité PUBLIQUE du jour (BDD uniquement, zéro réseau)."""
    instant = _maintenant(now)
    messages = _messages_publics(instant)
    par_salon = Counter(
        _nom_salon(message.get("webhook_utilise")) for message in messages
    )
    evenements = {message.get("event_id") for message in messages}
    dernier = messages[-1] if messages else None

    # État du pont public : le curseur doit rattraper le dernier message de
    # la BDD. Un écart signifie que le pont n'a pas encore traité la file.
    curseur = -1
    try:
        etat = db.charger_state("diffusion_temps_reel") or {}
        donnees = etat.get("donnees_etat") or {}
        if isinstance(donnees, dict):
            curseur = int(donnees.get("dernier_id", -1))
    except (TypeError, ValueError):
        curseur = -1
    try:
        en_attente = max(0, db.dernier_message_id() - curseur) if curseur >= 0 else None
    except Exception:
        en_attente = None

    return {
        "date": _date_lisible(instant),
        "messages": len(messages),
        "evenements": len(evenements),
        "par_salon": par_salon.most_common(),
        "dernier": dernier,
        "en_attente": en_attente,
    }


def construire_embed(jour: dict) -> dict:
    """Embed court du journal : ce que le public a réellement reçu.

    Le radar `recap` ouvre la description (zone rendue par Discord) ; le
    titre garde son 🧾 Unicode : un custom emoji y serait littéral.
    """
    nombre = jour["messages"]
    salons = len(jour["par_salon"])
    titre = "🧾 JOURNAL DU SERVEUR PUBLIC"
    if nombre:
        description = (
            f"__Ce que le pont temps réel a relayé aujourd'hui sur le "
            f"serveur public — {jour['date']}__\n\n"
            f"**{nombre} message(s)** dans **{salons} salon(s)**, "
            f"pour **{jour['evenements']} événement(s)**."
        )
    else:
        description = (
            f"__Journal du serveur public — {jour['date']}__\n\n"
            "**Journée calme : aucun message relayé en temps réel.** Le "
            "pont reste en veille ; rien n'a été perdu."
        )

    emoji = public_style.emoji_public("recap")
    if emoji:
        description = f"{emoji} {description}"

    champs = []
    if jour["par_salon"]:
        lignes = "\n".join(
            f"• `#{nom}` — **{compte}**" for nom, compte in jour["par_salon"]
        )[:1024]
        champs.append({"name": "🗂️ Répartition par salon", "value": lignes, "inline": False})

    dernier = jour["dernier"]
    if dernier:
        titre_dernier = (dernier.get("titre") or "Événement").strip()
        champs.append({
            "name": "🕐 Dernière publication",
            "value": f"**{titre_dernier}**\n{_palier_lisible(dernier.get('palier'))}",
            "inline": False,
        })

    attente = jour["en_attente"]
    if attente is None:
        etat_pont = "État du curseur indisponible — vérifier `diffusion_temps_reel`."
    elif attente:
        etat_pont = f"⚠️ **{attente} message(s)** en attente de traitement par le pont public."
    else:
        etat_pont = "✅ À jour — le pont a traité toute la file."
    champs.append({"name": "🩺 Pont temps réel", "value": etat_pont, "inline": False})

    if nombre:
        champs.append({
            "name": "ℹ️ À propos de ce salon",
            "value": (
                "Ce journal est **exclusif au serveur public** : il ne recopie "
                "pas le #logs privé. Il raconte seulement ce que le public a reçu."
            ),
            "inline": False,
        })

    return {
        "title": titre,
        "description": description,
        "color": 0x7C5CFF,
        "timestamp": _maintenant().isoformat(),
        "fields": champs,
        "footer": {"text": "RADAR CELESTE · Journal de bord du serveur public"},
    }


def run_journal_public(dry_run: bool = False) -> bool:
    """Publie le journal du jour dans le `#logs` public réservé Admin.

    Idempotent par date : un second passage le même jour ne reposte rien.
    Sans webhook public, le module est simplement inactif (pas un échec).
    """
    url = webhook_public_logs()
    if not url:
        logger.debug("Journal public désactivé (WEBHOOK_PUBLIC_LOGS absent)")
        return True

    jour = collecter_jour()
    cle = jour["date"]
    etat = db.charger_state(ETAT_MODULE) or {}
    if (etat.get("donnees_etat") or {}).get("date") == cle:
        logger.info("Journal public du %s déjà envoyé — rien à faire", cle)
        return True

    payload = {
        "embeds": [construire_embed(jour)],
        "username": "🧾 Radar · journal public",
    }
    if dry_run:
        logger.info(
            "[DRY-RUN] Journal public %s — %d message(s) dans %d salon(s)",
            cle, jour["messages"], len(jour["par_salon"]),
        )
        return True

    try:
        reponse = requests.post(url, json=payload, timeout=10)
    except Exception as exc:
        logger.warning("Journal public impossible : %s", exc)
        return False
    if reponse.status_code not in (200, 204):
        logger.warning("Journal public refusé (HTTP %s)", reponse.status_code)
        return False

    db.sauvegarder_state(
        module=ETAT_MODULE,
        dernier_id_traite=cle,
        donnees_etat={"date": cle},
    )
    logger.info(
        "Journal public envoyé : %s — %d message(s), %d salon(s)",
        cle, jour["messages"], len(jour["par_salon"]),
    )
    return True
