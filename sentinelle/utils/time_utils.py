"""
📡 SENTINELLE SPATIALE · Gestion du temps
Toutes les dates sont stockées en UTC en base.
Ce module gère la conversion vers l'heure de Paris (été/hiver)
et le formatage en français pour l'affichage dans les messages Discord.
"""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

PARIS_TZ = ZoneInfo("Europe/Paris")

JOURS_FR = [
    "lundi", "mardi", "mercredi", "jeudi",
    "vendredi", "samedi", "dimanche"
]

MOIS_FR = [
    "janvier", "février", "mars", "avril", "mai", "juin",
    "juillet", "août", "septembre", "octobre", "novembre", "décembre"
]


def maintenant_utc() -> datetime:
    """Retourne le datetime actuel en UTC (timezone-aware)."""
    return datetime.now(timezone.utc)


def vers_paris(dt_utc: datetime) -> datetime:
    """
    Convertit un datetime UTC vers l'heure de Paris.
    Gère automatiquement le passage été/hiver (CET/CEST).
    """
    if dt_utc.tzinfo is None:
        dt_utc = dt_utc.replace(tzinfo=timezone.utc)
    return dt_utc.astimezone(PARIS_TZ)


def vers_utc(dt: datetime) -> datetime:
    """Convertit un datetime (naïf ou avec tz) vers UTC."""
    if dt.tzinfo is None:
        # On considère qu'un datetime naïf est déjà en UTC
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def formater_date_fr(dt_utc: datetime) -> str:
    """
    Formate une date UTC en français, convertie en heure de Paris.
    Exemple : "samedi 3 octobre, 21h14"
    """
    dt_paris = vers_paris(dt_utc)
    jour_nom = JOURS_FR[dt_paris.weekday()]
    mois_nom = MOIS_FR[dt_paris.month - 1]
    return f"{jour_nom.capitalize()} {dt_paris.day} {mois_nom}, {dt_paris.hour}h{dt_paris.minute:02d}"


def formater_date_fr_long(dt_utc: datetime) -> str:
    """
    Format long avec l'année, conforme aux maquettes de la section 5 :
    exemple : "Jeudi 15 octobre 2026, 14h32"
    """
    dt_paris = vers_paris(dt_utc)
    jour_nom = JOURS_FR[dt_paris.weekday()].capitalize()
    mois_nom = MOIS_FR[dt_paris.month - 1]
    return (
        f"{jour_nom} {dt_paris.day} {mois_nom} {dt_paris.year}, "
        f"{dt_paris.hour}h{dt_paris.minute:02d}"
    )


def calculer_delai(dt_cible_utc: datetime) -> dict:
    """
    Calcule le délai entre maintenant et une date cible (UTC).
    Retourne un dict avec days, hours, minutes, total_seconds, est_passe.
    """
    now = maintenant_utc()

    if dt_cible_utc.tzinfo is None:
        dt_cible_utc = dt_cible_utc.replace(tzinfo=timezone.utc)

    delta = dt_cible_utc - now
    est_passe = delta.total_seconds() < 0

    total_seconds = abs(int(delta.total_seconds()))
    days = total_seconds // 86400
    hours = (total_seconds % 86400) // 3600
    minutes = (total_seconds % 3600) // 60

    return {
        "days": days,
        "hours": hours,
        "minutes": minutes,
        "total_seconds": total_seconds,
        "est_passe": est_passe
    }


def formater_delai(delai: dict) -> str:
    """
    Formate un délai (issu de calculer_delai) en texte français.
    Exemple : "dans 3j 11h 44min" ou "il y a 2j 3h"
    """
    prefixe = "il y a" if delai["est_passe"] else "dans"

    parties = []
    if delai["days"] > 0:
        parties.append(f"{delai['days']}j")
    if delai["hours"] > 0:
        parties.append(f"{delai['hours']}h")
    if delai["minutes"] > 0 and delai["days"] == 0:
        # On n'affiche les minutes que si moins d'un jour, pour rester lisible
        parties.append(f"{delai['minutes']}min")

    if not parties:
        return f"{prefixe} moins d'une minute"

    return f"{prefixe} {' '.join(parties)}"


def formater_ecart_horaire(ancien, nouveau) -> str | None:
    """Écart entre deux créneaux ISO, façon « +3h45min ».

    Demande du 23/11 : dans TOUS les messages de report, la durée du
    décalage doit être lisible d'un coup d'œil, sans que le lecteur ait à
    soustraire deux horodatages. Arrondi à la minute (les heures affichées
    le sont déjà) ; le signe est conservé pour un tir avancé. None si l'un
    des créneaux est illisible : un report part toujours, même sans ce
    détail.

    Demande du 24/11 : dès 24 h, les JOURS apparaissent aussi
    (« +8j00h00min ») — « +192h00min » n'était pas lisible. En dessous,
    le format heures/minutes reste inchangé (« +3h45min », « +45min »).
    """
    try:
        avant = datetime.fromisoformat(str(ancien).replace("Z", "+00:00"))
        apres = datetime.fromisoformat(str(nouveau).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if avant.tzinfo is None:
        avant = avant.replace(tzinfo=timezone.utc)
    if apres.tzinfo is None:
        apres = apres.replace(tzinfo=timezone.utc)

    secondes = (apres - avant).total_seconds()
    signe = "+" if secondes >= 0 else "-"
    minutes = int(round(abs(secondes) / 60))
    jours, reste_jour = divmod(minutes, 24 * 60)
    heures, reste = divmod(reste_jour, 60)
    if jours:
        return f"{signe}{jours}j{heures:02d}h{reste:02d}min"
    if heures:
        return f"{signe}{heures}h{reste:02d}min"
    return f"{signe}{reste}min"