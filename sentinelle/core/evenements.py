"""Événements ponctuels du staff : objectifs mesurables et récompenses uniques.

Un événement est d'abord un brouillon, puis actif, puis terminé. Une seule
activité peut être active par environnement. La progression est calculée
depuis les traces existantes : journal XP, réponses de quiz, achats de
boutique et identifiant de fil pour les messages de fil.

La récompense est versée une seule fois par membre et par événement
(`evenements_recompenses` UNIQUE), et son XP est exempté du plafond
quotidien. Un rôle temporaire optionnel est attribué au membre qui atteint
l'objectif ; la clôture le retire à tous les membres enregistrés.
"""

from __future__ import annotations

import logging
from datetime import date

import discord

from sentinelle.core import database as db
from sentinelle.core import niveaux
from sentinelle.core import salons_staff
from sentinelle.core.boutons_persistants import BoutonPersistant

logger = logging.getLogger(__name__)

METRIQUES = {
    "xp": "XP gagné",
    "messages": "Messages envoyés",
    "interactions": "Interactions avec le bot",
    "reactions": "Réactions reçues",
    "vocal": "XP vocal",
    "daily": "Jours de daily",
    "quiz": "Bonnes réponses au quiz",
    "boutique": "Achats boutique",
    "fil": "Messages dans le fil",
}

_OBJECTIFS = {
    "xp": "Gagne {n} XP pendant l'événement.",
    "messages": "Envoie {n} messages pendant l'événement.",
    "interactions": "Utilise {n} fois les commandes ou boutons.",
    "reactions": "Reçois {n} réactions.",
    "vocal": "Gagne {n} XP en vocal.",
    "daily": "Réclame ton daily {n} jour(s).",
    "quiz": "Donne {n} bonne(s) réponse(s) au quiz.",
    "boutique": "Achète {n} article(s) à la boutique.",
    "fil": "Écris {n} message(s) dans le fil de l'événement.",
}

_COLONNES = (
    "id", "nom", "description", "objectif_metric", "objectif_valeur",
    "date_debut", "date_fin", "date_cloture", "statut", "recompense_xp",
    "recompense_eclats", "role_id", "role_nom", "fil_id", "environnement",
    "cree_par", "date_creation", "date_maj",
)


def _env(environnement: str | None) -> str:
    return "test" if environnement == "test" else "prod"


def _jour() -> str:
    return niveaux.jour_paris()


def _ligne_evenement(ligne) -> dict | None:
    if ligne is None:
        return None
    return dict(zip(_COLONNES, tuple(ligne)))


def _lire(ref, environnement: str) -> dict | None:
    conn = db.get_connection()
    try:
        if str(ref).isdigit():
            ligne = conn.execute(
                f"SELECT {', '.join(_COLONNES)} FROM evenements "
                "WHERE id = ? AND environnement = ?",
                (int(ref), environnement),
            ).fetchone()
        else:
            ligne = conn.execute(
                f"SELECT {', '.join(_COLONNES)} FROM evenements "
                "WHERE lower(nom) = lower(?) AND environnement = ?",
                (str(ref).strip(), environnement),
            ).fetchone()
        return _ligne_evenement(ligne)
    finally:
        conn.close()


def evenement_actif(environnement: str = "prod") -> dict | None:
    env = _env(environnement)
    conn = db.get_connection()
    try:
        ligne = conn.execute(
            f"SELECT {', '.join(_COLONNES)} FROM evenements "
            "WHERE environnement = ? AND statut = 'actif' "
            "ORDER BY id DESC LIMIT 1",
            (env,),
        ).fetchone()
        return _ligne_evenement(ligne)
    finally:
        conn.close()


def trouver(ref: str | int | None, environnement: str = "prod") -> dict | None:
    if ref is None or str(ref).strip() == "":
        return evenement_actif(environnement)
    return _lire(ref, _env(environnement))


def liste(environnement: str = "prod", limite: int = 10) -> list[dict]:
    env = _env(environnement)
    conn = db.get_connection()
    try:
        lignes = conn.execute(
            f"SELECT {', '.join(_COLONNES)} FROM evenements "
            "WHERE environnement = ? "
            "ORDER BY CASE statut WHEN 'actif' THEN 0 WHEN 'brouillon' THEN 1 "
            "ELSE 2 END, id DESC LIMIT ?",
            (env, max(1, min(int(limite or 10), 50))),
        ).fetchall()
        return [_ligne_evenement(ligne) for ligne in lignes if ligne]
    finally:
        conn.close()


def objectif_txt(evenement: dict) -> str:
    modele = _OBJECTIFS.get(evenement["objectif_metric"], "{n}")
    return modele.format(n=evenement["objectif_valeur"])


def creer(
    nom: str,
    objectif_metric: str,
    objectif_valeur: int,
    date_debut: str,
    date_fin: str,
    *,
    description: str = "",
    recompense_xp: int = 0,
    recompense_eclats: int = 0,
    role_id: str | int | None = None,
    role_nom: str | None = None,
    fil_id: str | int | None = None,
    cree_par: str | None = None,
    environnement: str = "prod",
) -> dict:
    env = _env(environnement)
    nom = str(nom or "").strip()[:80]
    metric = str(objectif_metric or "").strip()
    if not nom:
        return {"ok": False, "erreur": "Le nom de l'événement est obligatoire."}
    if metric not in METRIQUES:
        return {"ok": False, "erreur": "Objectif inconnu."}
    try:
        valeur = int(objectif_valeur)
    except (TypeError, ValueError):
        valeur = 0
    if valeur <= 0:
        return {"ok": False, "erreur": "L'objectif doit être supérieur à zéro."}
    try:
        debut = date.fromisoformat(str(date_debut))
        fin = date.fromisoformat(str(date_fin))
    except ValueError:
        return {"ok": False, "erreur": "Les dates doivent être au format AAAA-MM-JJ."}
    if fin < debut:
        return {"ok": False, "erreur": "La date de fin précède la date de début."}
    try:
        xp = max(0, int(recompense_xp or 0))
        eclats = max(0, int(recompense_eclats or 0))
    except (TypeError, ValueError):
        return {"ok": False, "erreur": "Récompense invalide."}
    role_id = str(role_id) if role_id else None
    role_nom = str(role_nom)[:80] if role_nom else None
    fil_id = str(fil_id) if fil_id else None

    conn = db.get_connection()
    try:
        curseur = conn.execute(
            """
            INSERT INTO evenements
                (nom, description, objectif_metric, objectif_valeur,
                 date_debut, date_fin, recompense_xp, recompense_eclats,
                 role_id, role_nom, fil_id, environnement, cree_par)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (nom, str(description or "")[:1000], metric, valeur,
             debut.isoformat(), fin.isoformat(), xp, eclats,
             role_id, role_nom, fil_id, env, str(cree_par or "")[:80]),
        )
        conn.commit()
        identifiant = int(curseur.lastrowid)
    except Exception as exc:
        conn.rollback()
        logger.warning("Création d'événement refusée : %s", exc)
        return {
            "ok": False,
            "erreur": "Un événement du même nom existe déjà sur cet environnement.",
        }
    finally:
        conn.close()
    return {"ok": True, "evenement": _lire(identifiant, env)}


def demarrer(ref: str | int, environnement: str = "prod") -> dict:
    env = _env(environnement)
    evenement = _lire(ref, env)
    if evenement is None:
        return {"ok": False, "erreur": "Événement introuvable."}
    if evenement["statut"] != "brouillon":
        return {"ok": False, "erreur": "Cet événement n'est pas un brouillon."}
    if evenement_actif(env) is not None:
        return {
            "ok": False,
            "erreur": "Un autre événement est déjà actif sur cet environnement.",
        }
    conn = db.get_connection()
    try:
        conn.execute(
            "UPDATE evenements SET statut = 'actif', date_maj = datetime('now') "
            "WHERE id = ? AND environnement = ?",
            (int(evenement["id"]), env),
        )
        conn.commit()
    except Exception as exc:
        conn.rollback()
        logger.warning("Démarrage d'événement refusé : %s", exc)
        return {"ok": False, "erreur": "Un autre événement est déjà actif."}
    finally:
        conn.close()
    return {"ok": True, "evenement": _lire(evenement["id"], env)}


def _bornes(evenement: dict) -> tuple[str, str]:
    debut = str(evenement["date_debut"])
    fin = str(evenement.get("date_cloture") or evenement["date_fin"])
    today = _jour()
    if not evenement.get("date_cloture") and fin > today:
        fin = today
    return debut, fin


def progression(
    user_id: str | int,
    evenement: dict,
    environnement: str = "prod",
) -> int:
    env = _env(environnement)
    debut, fin = _bornes(evenement)
    if fin < debut:
        return 0
    metric = evenement["objectif_metric"]
    conn = db.get_connection()
    try:
        if metric in {"xp", "vocal"}:
            source = "vocal" if metric == "vocal" else None
            if source:
                ligne = conn.execute(
                    "SELECT COALESCE(SUM(xp_credite), 0) FROM xp_journal "
                    "WHERE user_id = ? AND environnement = ? AND jour BETWEEN ? AND ? "
                    "AND source IN (?, ?)",
                    (str(user_id), env, debut, fin,
                     "vocal", "test_vocal"),
                ).fetchone()
            else:
                ligne = conn.execute(
                    "SELECT COALESCE(SUM(xp_credite), 0) FROM xp_journal "
                    "WHERE user_id = ? AND environnement = ? AND jour BETWEEN ? AND ?",
                    (str(user_id), env, debut, fin),
                ).fetchone()
            return int(ligne[0] or 0) if ligne else 0
        if metric == "quiz":
            ligne = conn.execute(
                "SELECT COUNT(*) FROM quiz_reponses "
                "WHERE user_id = ? AND environnement = ? AND jour BETWEEN ? AND ? "
                "AND correct = 1",
                (str(user_id), env, debut, fin),
            ).fetchone()
            return int(ligne[0] or 0) if ligne else 0
        if metric == "boutique":
            ligne = conn.execute(
                "SELECT COUNT(*) FROM boutique_achats "
                "WHERE user_id = ? AND environnement = ? "
                "AND substr(date_creation, 1, 10) BETWEEN ? AND ?",
                (str(user_id), env, debut, fin),
            ).fetchone()
            return int(ligne[0] or 0) if ligne else 0
        if metric == "fil":
            if evenement.get("fil_id"):
                ligne = conn.execute(
                    "SELECT COUNT(*) FROM xp_journal "
                    "WHERE user_id = ? AND environnement = ? AND jour BETWEEN ? AND ? "
                    "AND fil_id = ?",
                    (str(user_id), env, debut, fin, str(evenement["fil_id"])),
                ).fetchone()
            else:
                ligne = conn.execute(
                    "SELECT COUNT(*) FROM xp_journal "
                    "WHERE user_id = ? AND environnement = ? AND jour BETWEEN ? AND ? "
                    "AND fil_id IS NOT NULL",
                    (str(user_id), env, debut, fin),
                ).fetchone()
            return int(ligne[0] or 0) if ligne else 0
        if metric == "messages":
            sources = ("message", "test_message")
            requete = (
                "SELECT COUNT(*) FROM xp_journal WHERE user_id = ? "
                "AND environnement = ? AND jour BETWEEN ? AND ? "
                "AND source IN (?, ?)"
            )
        elif metric == "interactions":
            sources = ("interaction", "test_interaction")
            requete = (
                "SELECT COUNT(*) FROM xp_journal WHERE user_id = ? "
                "AND environnement = ? AND jour BETWEEN ? AND ? "
                "AND source IN (?, ?)"
            )
        elif metric == "reactions":
            sources = ("reaction", "test_reaction")
            requete = (
                "SELECT COUNT(*) FROM xp_journal WHERE user_id = ? "
                "AND environnement = ? AND jour BETWEEN ? AND ? "
                "AND source IN (?, ?)"
            )
        elif metric == "daily":
            sources = ("daily", "test_daily")
            requete = (
                "SELECT COUNT(*) FROM xp_journal WHERE user_id = ? "
                "AND environnement = ? AND jour BETWEEN ? AND ? "
                "AND source IN (?, ?)"
            )
        else:
            return 0
        ligne = conn.execute(
            requete, (str(user_id), env, debut, fin, *sources)
        ).fetchone()
        return int(ligne[0] or 0) if ligne else 0
    finally:
        conn.close()


def recompense_membre(
    user_id: str | int, evenement_id: int, environnement: str = "prod"
) -> dict | None:
    conn = db.get_connection()
    try:
        ligne = conn.execute(
            "SELECT xp, eclats FROM evenements_recompenses "
            "WHERE evenement_id = ? AND user_id = ? AND environnement = ?",
            (int(evenement_id), str(user_id), _env(environnement)),
        ).fetchone()
        if ligne is None:
            return None
        return {"xp": int(ligne[0] or 0), "eclats": int(ligne[1] or 0)}
    finally:
        conn.close()


def verifier_et_recompenser(
    user_id: str | int,
    nom: str | None = None,
    *,
    environnement: str = "prod",
    evenement: str | int | None = None,
) -> list[dict]:
    """Vérifie l'objectif et crédite la récompense une seule fois."""
    env = _env(environnement)
    cible = trouver(evenement, env)
    if cible is None or cible["statut"] != "actif":
        return []
    if progression(user_id, cible, env) < int(cible["objectif_valeur"]):
        return []
    if recompense_membre(user_id, int(cible["id"]), env) is not None:
        return []
    reference = f"evenement:{env}:{cible['id']}:{user_id}"
    etat = niveaux.ajouter_xp(
        user_id,
        nom,
        int(cible["recompense_xp"] or 0),
        source="evenement" if env == "prod" else "test_evenement",
        reference=reference,
        eclats=int(cible["recompense_eclats"] or 0),
        appliquer_plafond=False,
        appliquer_multiplicateur=False,
        environnement=env,
    )
    if etat.get("doublon"):
        # Crédit présent mais réclamation absente (coupure entre les deux
        # écritures) : réparer la ligne sans re-verser ni annoncer, puis
        # rendre un marqueur pour que l'appelant réattribue le rôle
        # (contre-expertise P10-B, 03/12/2026).
        conn = db.get_connection()
        try:
            conn.execute(
                """
                INSERT INTO evenements_recompenses
                    (evenement_id, user_id, xp, eclats, environnement)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(evenement_id, user_id, environnement)
                DO NOTHING
                """,
                (cible["id"], str(user_id),
                 int(cible["recompense_xp"] or 0),
                 int(cible["recompense_eclats"] or 0), env),
            )
            conn.commit()
            logger.warning(
                "Événement %s : réclamation réparée pour %s sans "
                "re-versement ; rôle à réattribuer",
                cible["id"], user_id,
            )
        except Exception:
            conn.rollback()
            logger.exception(
                "Événement %s : réclamation non réparée pour %s",
                cible["id"], user_id,
            )
        finally:
            conn.close()
        return [{
            "evenement": cible,
            "gagne": 0,
            "eclats": 0,
            "role_id": cible.get("role_id"),
            "role_nom": cible.get("role_nom"),
            "reparation": True,
        }]
    conn = db.get_connection()
    try:
        curseur = conn.execute(
            """
            INSERT OR IGNORE INTO evenements_recompenses
                (evenement_id, user_id, xp, eclats, environnement)
            VALUES (?, ?, ?, ?, ?)
            """,
            (cible["id"], str(user_id), int(cible["recompense_xp"] or 0),
             int(cible["recompense_eclats"] or 0), env),
        )
        if not curseur.rowcount:
            conn.rollback()
            return []
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return [{
        "evenement": cible,
        "gagne": int(etat.get("gagne") or 0),
        "eclats": int(cible["recompense_eclats"] or 0),
        "role_id": cible.get("role_id"),
        "role_nom": cible.get("role_nom"),
        "etat": etat,
    }]


def _participants(evenement: dict, environnement: str) -> list[str]:
    debut, fin = _bornes(evenement)
    if fin < debut:
        return []
    conn = db.get_connection()
    try:
        lignes = conn.execute(
            """
            SELECT user_id FROM xp_journal
            WHERE environnement = ? AND jour BETWEEN ? AND ?
            UNION
            SELECT user_id FROM quiz_reponses
            WHERE environnement = ? AND jour BETWEEN ? AND ?
            UNION
            SELECT user_id FROM boutique_achats
            WHERE environnement = ?
              AND substr(date_creation, 1, 10) BETWEEN ? AND ?
            """,
            (environnement, debut, fin, environnement, debut, fin,
             environnement, debut, fin),
        ).fetchall()
        return [str(ligne[0]) for ligne in lignes]
    finally:
        conn.close()


def recompenser_tous(evenement: dict, environnement: str = "prod") -> list[dict]:
    rewards = []
    for user_id in _participants(evenement, _env(environnement)):
        rewards.extend(verifier_et_recompenser(
            user_id, environnement=environnement, evenement=evenement["id"]
        ))
    return rewards


def cloturer(ref: str | int, environnement: str = "prod") -> dict:
    env = _env(environnement)
    evenement = _lire(ref, env)
    if evenement is None:
        return {"ok": False, "erreur": "Événement introuvable."}
    if evenement["statut"] != "actif":
        return {"ok": False, "erreur": "Cet événement n'est pas actif."}
    rewards = recompenser_tous(evenement, env)
    conn = db.get_connection()
    try:
        conn.execute(
            """
            UPDATE evenements
            SET statut = 'termine', date_cloture = ?, date_maj = datetime('now')
            WHERE id = ? AND environnement = ? AND statut = 'actif'
            """,
            (_jour(), evenement["id"], env),
        )
        conn.commit()
    finally:
        conn.close()
    return {
        "ok": True,
        "evenement": _lire(evenement["id"], env),
        "recompenses": len(rewards),
    }


async def attribuer_role(membre, guilde, recompense: dict) -> bool:
    role_id = recompense.get("role_id")
    if not role_id or membre is None or guilde is None:
        return False
    try:
        role = guilde.get_role(int(role_id))
    except (TypeError, ValueError, AttributeError):
        role = None
    if role is None:
        logger.warning("Rôle d'événement introuvable : %s", role_id)
        return False
    try:
        if role not in getattr(membre, "roles", []):
            await membre.add_roles(
                role, reason="Sentinelle Spatiale — récompense d'événement"
            )
    except Exception:
        logger.exception("Rôle d'événement non attribué")
        return False
    evenement = recompense["evenement"]
    conn = db.get_connection()
    try:
        conn.execute(
            """
            INSERT INTO evenements_roles
                (evenement_id, user_id, role_id, environnement)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(evenement_id, user_id, environnement) DO UPDATE SET
                role_id = excluded.role_id, date_retrait = NULL
            """,
            (evenement["id"], str(getattr(membre, "id", 0)),
             str(role_id), evenement["environnement"]),
        )
        conn.commit()
    finally:
        conn.close()
    return True


async def retirer_roles(guilde, evenement_id: int, environnement: str = "prod") -> int:
    if guilde is None:
        return 0
    env = _env(environnement)
    conn = db.get_connection()
    try:
        lignes = conn.execute(
            """
            SELECT user_id, role_id FROM evenements_roles
            WHERE evenement_id = ? AND environnement = ? AND date_retrait IS NULL
            """,
            (int(evenement_id), env),
        ).fetchall()
    finally:
        conn.close()
    retires = 0
    for user_id, role_id in lignes:
        membre = guilde.get_member(int(user_id))
        role = guilde.get_role(int(role_id))
        if membre is not None and role is not None:
            try:
                if role in getattr(membre, "roles", []):
                    await membre.remove_roles(
                        role, reason="Sentinelle Spatiale — fin d'événement"
                    )
                    retires += 1
            except Exception:
                logger.exception("Rôle d'événement non retiré pour %s", user_id)
                continue
        conn = db.get_connection()
        try:
            conn.execute(
                "UPDATE evenements_roles SET date_retrait = datetime('now') "
                "WHERE evenement_id = ? AND user_id = ? AND environnement = ?",
                (int(evenement_id), str(user_id), env),
            )
            conn.commit()
        finally:
            conn.close()
    return retires


def etat_membre(
    user_id: str | int,
    nom: str | None = None,
    *,
    evenement: str | int | None = None,
    environnement: str = "prod",
) -> dict:
    env = _env(environnement)
    cible = trouver(evenement, env)
    if cible is None:
        return {
            "evenement": None,
            "liste": liste(env),
            "user_id": str(user_id),
            "environnement": env,
        }
    return {
        "evenement": cible,
        "liste": liste(env),
        "user_id": str(user_id),
        "nom": nom,
        "progression": progression(user_id, cible, env),
        "objectif": int(cible["objectif_valeur"]),
        "complete": progression(user_id, cible, env) >= int(cible["objectif_valeur"]),
        "recompense": recompense_membre(user_id, int(cible["id"]), env),
        "environnement": env,
    }


def embed_etat(etat: dict) -> discord.Embed:
    evenement = etat.get("evenement")
    if evenement is None:
        lignes = "\n".join(
            f"• **{e['nom']}** — {e['statut']}" for e in etat.get("liste", [])[:8]
        ) or "Aucun événement enregistré."
        return discord.Embed(
            title="🎪 Événements",
            description=f"Aucun événement actif.\n\n{lignes}",
            color=0xE67E22,
        )
    statut = {
        "brouillon": "📝 Brouillon",
        "actif": "🟢 En cours",
        "termine": "🏁 Terminé",
    }.get(evenement["statut"], evenement["statut"])
    embed = discord.Embed(
        title=f"🎪 {evenement['nom']}",
        description=(
            f"{evenement.get('description') or ''}\n"
            f"{statut} · du **{evenement['date_debut']}** au "
            f"**{evenement['date_fin']}**"
        ).strip(),
        color=0xE67E22 if evenement["statut"] == "actif" else 0x7F8C8D,
    )
    embed.add_field(
        name="Objectif",
        value=objectif_txt(evenement),
        inline=False,
    )
    progression = min(etat["progression"], etat["objectif"])
    embed.add_field(
        name="Ta progression",
        value=(
            f"`{niveaux.barre_progression(int(progression * 100 / max(1, etat['objectif'])))}` "
            f"**{progression}/{etat['objectif']}**"
            + ("\n✅ Objectif atteint" if etat.get("complete") else "")
        ),
        inline=False,
    )
    embed.add_field(
        name="Récompense",
        value=(
            f"**{evenement['recompense_xp']} XP** + "
            f"**{evenement['recompense_eclats']} ✨**"
            + (f" + rôle **{evenement['role_nom']}**" if evenement.get("role_nom") else "")
            + ("\n✅ Déjà reçue" if etat.get("recompense") else "")
        ),
        inline=False,
    )
    embed.set_footer(text="Les récompenses d'événement sont hors plafond")
    return embed


def embed_annonce(evenement: dict) -> discord.Embed:
    embed = discord.Embed(
        title=f"🎪 Événement : {evenement['nom']}",
        description=(
            f"{evenement.get('description') or ''}\n"
            f"Du **{evenement['date_debut']}** au **{evenement['date_fin']}**."
        ).strip(),
        color=0xE67E22,
    )
    embed.add_field(name="Objectif", value=objectif_txt(evenement), inline=False)
    embed.add_field(
        name="Récompense",
        value=(
            f"**{evenement['recompense_xp']} XP** + "
            f"**{evenement['recompense_eclats']} ✨**"
            + (f" + rôle **{evenement['role_nom']}**" if evenement.get("role_nom") else "")
        ),
        inline=False,
    )
    embed.set_footer(text="Consulte /evenement pour ta progression")
    return embed


class BoutonEvenement(BoutonPersistant):
    def __init__(self, action: str, label: str):
        super().__init__(
            label=label,
            style=discord.ButtonStyle.secondary,
            custom_id=f"evenement:{action}",
        )
        self.action = action

    async def callback(self, interaction: discord.Interaction) -> None:
        salon_id = int(
            getattr(interaction, "channel_id", None)
            or getattr(getattr(interaction, "channel", None), "id", 0)
            or 0
        )
        env = salons_staff.environnement_pour_salon(salon_id)
        nom = (
            getattr(interaction.user, "display_name", None)
            or getattr(interaction.user, "name", None)
            or "Membre"
        )
        etat = etat_membre(interaction.user.id, nom, environnement=env)
        if self.action == "moi":
            await interaction.response.send_message(
                embed=embed_etat(etat), ephemeral=True
            )
            return
        if etat.get("evenement") is None:
            await interaction.response.send_message(
                "Aucun événement actif.", ephemeral=True
            )
            return
        evenement = etat["evenement"]
        await interaction.response.send_message(
            f"**{evenement['nom']}** — {objectif_txt(evenement)}\n"
            f"Récompense : **{evenement['recompense_xp']} XP** + "
            f"**{evenement['recompense_eclats']} ✨**"
            + (f" + rôle **{evenement['role_nom']}**"
               if evenement.get("role_nom") else ""),
            ephemeral=True,
        )


class VueEvenement(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(BoutonEvenement("moi", "Ma progression"))
        self.add_item(BoutonEvenement("regles", "Règles"))
