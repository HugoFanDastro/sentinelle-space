"""Marqueur persistant des annonces de niveau (P10-B, 03/12/2026).

Le correctif P10-A relisait le membre avant de conclure qu'un rôle manquait.
Il restait une course : deux événements strictement simultanés pouvaient
tous deux lire un état sans rôle et annoncer le même palier. La clé métier
`(environnement, membre, niveau)` tranche désormais en base, avant l'envoi.

États :

- `en_cours` : une exécution a réservé l'annonce et livrera ;
- `envoyee` : Discord a répondu 200/204 — aucune seconde annonce ;
- `incertaine` : timeout, 5xx ou réponse ambiguë — le message est peut-être
  parti ; on ne republie **jamais immédiatement** (délai borné) ;
- `echec` : refus définitif (401/403/404/400) — plus de tentative automatique.

Un bail court protège d'un processus mort pendant l'envoi : la ligne passe en
`incertaine`, jamais en nouvelle annonce immédiate. Les tentatives sont
bornées ; après épuisement, la ligne reste `echec` et rien n'est republié.

Ce module ne promet pas une livraison « exactement une fois » : une réponse
perdue suivie d'une reprise peut produire un doublon. Il garantit qu'aucune
annonce n'est envoyée sans réservation, et qu'une annonce confirmée n'est
jamais répétée.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from sentinelle.core import database as db

logger = logging.getLogger(__name__)

#: Décisions rendues par `reserver`.
ANNONCER = "annoncer"
DEJA = "deja"
EN_COURS = "en_cours"
INCERTAINE = "incertaine"
ECHEC = "echec"
ABANDON = "abandon"

#: États stockés.
STATUT_EN_COURS = "en_cours"
STATUT_ENVOYEE = "envoyee"
STATUT_INCERTAINE = "incertaine"
STATUT_ECHEC = "echec"

#: Au-delà, un `en_cours` est considéré comme un processus mort.
LEASE_EN_COURS_S = 120
#: Délai avant de retenter une livraison incertaine (doublon possible).
DELAI_INCERTAIN_S = 1800
#: Nombre total de tentatives, réservation initiale comprise.
MAX_TENTATIVES = 3


def _maintenant(maintenant: datetime | None = None) -> datetime:
    if maintenant is None:
        return datetime.now(timezone.utc)
    if maintenant.tzinfo is None:
        return maintenant.replace(tzinfo=timezone.utc)
    return maintenant.astimezone(timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def _age(texte, maintenant: datetime) -> float:
    try:
        moment = datetime.fromisoformat(str(texte))
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return max(0.0, (maintenant - moment.astimezone(timezone.utc)).total_seconds())
    except Exception:
        return float("inf")


def reserver(
    environnement: str,
    user_id: str | int,
    niveau: int,
    *,
    maintenant: datetime | None = None,
) -> str:
    """Réserve le droit d'annoncer `(env, membre, niveau)`.

    `BEGIN IMMEDIATE` + la contrainte UNIQUE font foi : un seul appelant
    obtient `ANNONCER`, même si plusieurs tâches appellent en parallèle.
    En cas d'erreur de base, on renvoie `INCERTAINE` : jamais d'annonce sans
    marqueur durable.
    """
    env = str(environnement or "prod")
    identifiant = str(user_id)
    niveau = int(niveau)
    moment = _maintenant(maintenant)
    conn = db.get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        ligne = conn.execute(
            """
            SELECT statut, tentatives, date_maj
            FROM annonces_niveaux
            WHERE environnement = ? AND user_id = ? AND niveau = ?
            """,
            (env, identifiant, niveau),
        ).fetchone()
        if ligne is None:
            conn.execute(
                """
                INSERT INTO annonces_niveaux
                    (environnement, user_id, niveau, statut, tentatives,
                     date_creation, date_maj)
                VALUES (?, ?, ?, ?, 1, ?, ?)
                """,
                (env, identifiant, niveau, STATUT_EN_COURS, _iso(moment), _iso(moment)),
            )
            conn.commit()
            return ANNONCER

        statut = str(ligne[0] or "")
        tentatives = int(ligne[1] or 0)
        age = _age(ligne[2], moment)

        if statut == STATUT_ENVOYEE:
            conn.rollback()
            return DEJA
        if statut == STATUT_ECHEC:
            conn.rollback()
            return ECHEC
        if statut == STATUT_EN_COURS:
            if age < LEASE_EN_COURS_S:
                conn.rollback()
                return EN_COURS
            # Bail expiré : le message est peut-être parti. Aucune
            # republication immédiate.
            conn.execute(
                """
                UPDATE annonces_niveaux
                SET statut = ?, date_maj = ?, derniere_erreur = ?
                WHERE environnement = ? AND user_id = ? AND niveau = ?
                """,
                (STATUT_INCERTAINE, _iso(moment), "bail expiré", env,
                 identifiant, niveau),
            )
            conn.commit()
            return INCERTAINE

        # Statut incertain.
        if age < DELAI_INCERTAIN_S:
            conn.rollback()
            return INCERTAINE
        if tentatives >= MAX_TENTATIVES:
            conn.execute(
                """
                UPDATE annonces_niveaux
                SET statut = ?, date_maj = ?, derniere_erreur = ?
                WHERE environnement = ? AND user_id = ? AND niveau = ?
                """,
                (STATUT_ECHEC, _iso(moment), "tentatives épuisées", env,
                 identifiant, niveau),
            )
            conn.commit()
            return ABANDON
        conn.execute(
            """
            UPDATE annonces_niveaux
            SET statut = ?, tentatives = tentatives + 1, date_maj = ?
            WHERE environnement = ? AND user_id = ? AND niveau = ?
            """,
            (STATUT_EN_COURS, _iso(moment), env, identifiant, niveau),
        )
        conn.commit()
        return ANNONCER
    except Exception:
        conn.rollback()
        logger.exception(
            "Annonce de niveau : réservation impossible (%s/%s/%s)",
            env, identifiant, niveau,
        )
        return INCERTAINE
    finally:
        conn.close()


def finaliser(
    environnement: str,
    user_id: str | int,
    niveau: int,
    statut: str,
    *,
    message_id: str | None = None,
    erreur: str | None = None,
    maintenant: datetime | None = None,
) -> None:
    """Enregistre le résultat réel d'une livraison réservée.

    Seules les lignes encore `en_cours` (ou `incertaine` pour une réponse
    tardive) sont mises à jour : un résultat périmé ne peut pas écraser un
    état plus récent.
    """
    cible = {
        "envoyee": STATUT_ENVOYEE,
        "incertaine": STATUT_INCERTAINE,
        "echec": STATUT_ECHEC,
    }.get(str(statut or ""))
    if cible is None:
        logger.warning("Annonce de niveau : statut inconnu %r ignoré", statut)
        return
    env = str(environnement or "prod")
    identifiant = str(user_id)
    moment = _maintenant(maintenant)
    conn = db.get_connection()
    try:
        conn.execute(
            """
            UPDATE annonces_niveaux
            SET statut = ?, message_id = COALESCE(?, message_id),
                derniere_erreur = ?, date_maj = ?
            WHERE environnement = ? AND user_id = ? AND niveau = ?
              AND statut IN (?, ?)
            """,
            (cible, str(message_id) if message_id else None,
             str(erreur)[:200] if erreur else None, _iso(moment),
             env, identifiant, int(niveau), STATUT_EN_COURS,
             STATUT_INCERTAINE),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        logger.exception(
            "Annonce de niveau : résultat non enregistré (%s/%s/%s)",
            env, identifiant, niveau,
        )
    finally:
        conn.close()


def etat(
    environnement: str,
    user_id: str | int,
    niveau: int,
) -> dict | None:
    """État brut du marqueur, pour les tests et le diagnostic."""
    conn = db.get_connection()
    try:
        ligne = conn.execute(
            """
            SELECT statut, tentatives, message_id, derniere_erreur,
                   date_creation, date_maj
            FROM annonces_niveaux
            WHERE environnement = ? AND user_id = ? AND niveau = ?
            """,
            (str(environnement or "prod"), str(user_id), int(niveau)),
        ).fetchone()
    finally:
        conn.close()
    if ligne is None:
        return None
    return {
        "statut": ligne[0],
        "tentatives": int(ligne[1] or 0),
        "message_id": ligne[2],
        "derniere_erreur": ligne[3],
        "date_creation": ligne[4],
        "date_maj": ligne[5],
    }

