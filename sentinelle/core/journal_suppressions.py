"""Trace minimale des suppressions de messages communautaires (P10-B).

BUG-002 (messages de quêtes disparus) n'a laissé aucune preuve exploitable :
ni l'identifiant, ni l'instant, ni l'origine d'une suppression n'étaient
journalisés. Ce module comble ce manque sans devenir une surveillance :

- il n'enregistre **que des identifiants** (message, salon, serveur), un type,
  une période, un motif applicatif et un résultat ;
- il ne lit ni ne stocke aucun contenu, aucun token, aucune donnée
  personnelle inutile ;
- il ne surveille que les salons communautaires configurés (`#niveaux`,
  `#admin`, `#rules`, `#roles`) et le fil du guide ;
- il distingue une suppression **initiée par Sentinelle** (motif applicatif)
  d'un événement **reçu de Discord** (origine `discord`, auteur jamais
  inventé) ;
- il borne la rétention (90 jours) et le volume (5 000 lignes).

Les événements gateway de suppression simple et groupée sont traités, y
compris pour un message absent du cache : Discord fournit alors l'identifiant,
le salon et le serveur, ce qui suffit à l'enquête.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sentinelle.core import database as db
from sentinelle.core.config import config

logger = logging.getLogger(__name__)

RETENTION_JOURS = 90
MAX_LIGNES = 5000
#: Fenêtre pendant laquelle un événement gateway confirme une suppression
#: déjà tracée par Sentinelle, au lieu de créer une seconde ligne.
FENETRE_CONFIRMATION_S = 300

ORIGINE_SENTINELLE = "sentinelle"
ORIGINE_DISCORD = "discord"

RESULTAT_SUPPRIME = "supprime"
RESULTAT_ECHEC = "echec"
RESULTAT_RECU = "recu"
RESULTAT_RECU_GROUPE = "recu_groupe"
RESULTAT_CONFIRMEE = "confirmee"
RESULTAT_CREE = "cree"
RESULTAT_RECREE = "recree"


def _maintenant(maintenant: datetime | None = None) -> datetime:
    if maintenant is None:
        return datetime.now(timezone.utc)
    if maintenant.tzinfo is None:
        return maintenant.replace(tzinfo=timezone.utc)
    return maintenant.astimezone(timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def enregistrer(
    *,
    message_id: str | int,
    type_message: str,
    origine: str,
    motif: str,
    resultat: str,
    salon_id: str | int | None = None,
    guild_id: str | int | None = None,
    periode: str | None = None,
    acteur_id: str | int | None = None,
    evenement_gateway: str | None = None,
    maintenant: datetime | None = None,
    date_creation: datetime | None = None,
    purger_apres: bool = True,
) -> int | None:
    """Ajoute une ligne de trace, puis applique la rétention.

    Retourne l'identifiant de la ligne, ou None si l'écriture échoue : une
    trace manquante ne doit jamais interrompre une suppression ou un cycle.
    """
    moment = _maintenant(maintenant)
    creation = _maintenant(date_creation) if date_creation else moment
    conn = db.get_connection()
    try:
        curseur = conn.execute(
            """
            INSERT INTO journal_suppressions
                (message_id, salon_id, guild_id, type_message, periode,
                 origine, motif, resultat, acteur_id, evenement_gateway,
                 date_evenement, date_creation)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(message_id),
                str(salon_id) if salon_id else None,
                str(guild_id) if guild_id else None,
                str(type_message or "message_communautaire")[:60],
                str(periode)[:80] if periode else None,
                str(origine or ORIGINE_DISCORD)[:20],
                str(motif or "")[:80],
                str(resultat or "")[:30],
                str(acteur_id) if acteur_id else None,
                str(evenement_gateway)[:80] if evenement_gateway else None,
                _iso(moment),
                _iso(creation),
            ),
        )
        conn.commit()
        identifiant = int(curseur.lastrowid or 0) or None
    except Exception:
        conn.rollback()
        logger.exception("Trace de suppression : écriture impossible")
        return None
    finally:
        conn.close()
    if purger_apres:
        purger(maintenant=moment)
    return identifiant


def purger(maintenant: datetime | None = None) -> int:
    """Supprime les traces trop anciennes et les lignes au-delà du plafond."""
    moment = _maintenant(maintenant)
    seuil = _iso(moment - timedelta(days=RETENTION_JOURS))
    supprimees = 0
    conn = db.get_connection()
    try:
        curseur = conn.execute(
            "DELETE FROM journal_suppressions WHERE date_creation < ?",
            (seuil,),
        )
        supprimees += max(0, int(curseur.rowcount or 0))
        curseur = conn.execute(
            """
            DELETE FROM journal_suppressions
            WHERE id NOT IN (
                SELECT id FROM journal_suppressions ORDER BY id DESC LIMIT ?
            )
            """,
            (MAX_LIGNES,),
        )
        supprimees += max(0, int(curseur.rowcount or 0))
        conn.commit()
    except Exception:
        conn.rollback()
        logger.exception("Trace de suppression : purge impossible")
    finally:
        conn.close()
    return supprimees


def marquer_confirmation(
    message_id: str | int,
    *,
    maintenant: datetime | None = None,
) -> bool:
    """Un événement gateway confirme une suppression déjà tracée.

    On met à jour la ligne Sentinelle la plus récente plutôt que d'en créer
    une seconde : la trace reste unique et l'origine applicative est
    conservée. Retourne True si une ligne a été confirmée.
    """
    moment = _maintenant(maintenant)
    seuil = _iso(moment - timedelta(seconds=FENETRE_CONFIRMATION_S))
    conn = db.get_connection()
    try:
        curseur = conn.execute(
            """
            UPDATE journal_suppressions
            SET resultat = ?, date_confirmation = ?
            WHERE id = (
                SELECT id FROM journal_suppressions
                WHERE message_id = ? AND origine = ?
                  AND resultat IN (?, ?) AND date_creation >= ?
                ORDER BY id DESC LIMIT 1
            )
            """,
            (RESULTAT_CONFIRMEE, _iso(moment), str(message_id),
             ORIGINE_SENTINELLE, RESULTAT_SUPPRIME, RESULTAT_ECHEC, seuil),
        )
        conn.commit()
        return bool(curseur.rowcount)
    except Exception:
        conn.rollback()
        logger.exception("Trace de suppression : confirmation impossible")
        return False
    finally:
        conn.close()


def _etat(module: str) -> dict:
    try:
        return dict((db.charger_state(module) or {}).get("donnees_etat") or {})
    except Exception:
        return {}


def salons_surveilles() -> set[str]:
    """Salons communautaires dont les suppressions sont tracées.

    Aucune permission supplémentaire n'est demandée : ce sont les salons où
    Sentinelle publie déjà ses panneaux et annonces.
    """
    identifiants = {
        getattr(config, "SALON_NIVEAUX", 0),
        getattr(config, "SALON_ADMIN", 0),
        getattr(config, "SALON_REGLES", 0),
        getattr(config, "SALON_ABONNEMENTS", 0),
    }
    panneau = _etat("panneau_quetes")
    identifiants.add(panneau.get("salon_id"))
    guide = _etat("guide_niveaux")
    identifiants.add(guide.get("salon_id"))
    identifiants.add(guide.get("fil_id"))
    return {str(v) for v in identifiants if str(v or "").strip()}


def classifier(message_id: str | int, salon_id: str | int | None) -> tuple[str, str | None]:
    """Type et période d'un message, d'après les états déjà persistés."""
    identifiant = str(message_id)
    salon = str(salon_id or "")

    panneau = _etat("panneau_quetes")
    if str(panneau.get("message_id") or "") == identifiant:
        semaine = str(panneau.get("semaine") or "")
        mois = str(panneau.get("mois") or "")
        return "panneau_quetes_public", f"{semaine}/{mois}".strip("/") or None

    selection = _etat("quetes_selection_message")
    for portee in ("hebdo", "mensuel"):
        element = selection.get(portee) or {}
        if str(element.get("message_id") or "") == identifiant:
            return (
                "selection_quetes_admin",
                f"{portee}:{element.get('periode') or ''}",
            )

    guide = _etat("guide_niveaux")
    if str(guide.get("message_id") or "") == identifiant:
        return "guide_index", f"v{guide.get('version') or ''}"
    if salon and salon == str(guide.get("fil_id") or ""):
        return "guide_fil", f"v{guide.get('version') or ''}"

    for module, type_message in (
        ("panneau_regles", "panneau_regles"),
        ("panneau_abonnements", "panneau_abonnements"),
    ):
        donnees = _etat(module)
        if str(donnees.get("message_id") or "") == identifiant:
            return type_message, None

    if salon in salons_surveilles():
        return "message_communautaire", None
    return "hors_perimetre", None


def enregistrer_suppression_gateway(payload) -> str:
    """Trace une suppression simple reçue de Discord (message ou non caché).

    L'auteur n'est **jamais** déduit : Discord ne le fournit pas dans cet
    événement. Seul le bot qui a supprimé est connu, et cette suppression a
    déjà sa propre ligne (confirmée ici, sans doublon).
    """
    message_id = str(getattr(payload, "message_id", "") or "")
    salon_id = str(getattr(payload, "channel_id", "") or "")
    guild_id = str(getattr(payload, "guild_id", "") or "")
    if not message_id or salon_id not in salons_surveilles():
        return "ignore"
    if marquer_confirmation(message_id):
        return RESULTAT_CONFIRMEE
    type_message, periode = classifier(message_id, salon_id)
    enregistrer(
        message_id=message_id,
        salon_id=salon_id,
        guild_id=guild_id,
        type_message=type_message,
        periode=periode,
        origine=ORIGINE_DISCORD,
        motif="suppression_gateway",
        resultat=RESULTAT_RECU,
        acteur_id=None,
    )
    return RESULTAT_RECU


def enregistrer_suppressions_groupees(payload) -> int:
    """Trace une suppression groupée, sans dépasser la limite Discord (100)."""
    salon_id = str(getattr(payload, "channel_id", "") or "")
    guild_id = str(getattr(payload, "guild_id", "") or "")
    if salon_id not in salons_surveilles():
        return 0
    identifiants = list(getattr(payload, "message_ids", []) or [])[:100]
    traces = 0
    for message_id in identifiants:
        identifiant = str(message_id)
        if not identifiant:
            continue
        if marquer_confirmation(identifiant):
            traces += 1
            continue
        type_message, periode = classifier(identifiant, salon_id)
        enregistrer(
            message_id=identifiant,
            salon_id=salon_id,
            guild_id=guild_id,
            type_message=type_message,
            periode=periode,
            origine=ORIGINE_DISCORD,
            motif="suppression_groupee",
            resultat=RESULTAT_RECU_GROUPE,
            acteur_id=None,
            purger_apres=False,
        )
        traces += 1
    # Une seule purge pour tout le lot (jusqu'à 100 messages).
    purger()
    return traces
