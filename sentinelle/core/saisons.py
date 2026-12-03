"""Saisons de progression : thème, multiplicateur, paliers et historique.

Une seule saison active par environnement (index partiel SQLite). Les XP
sont lus dans `xp_journal` : le multiplicateur est appliqué au moment du
gain par `niveaux.ajouter_xp`, et le classement saisonnier ne fait que
relire les gains réellement crédités.

La clôture est idempotente : `saison_recompenses` a une contrainte UNIQUE
(saison, membre, palier, environnement), et chaque crédit XP possède une
référence unique. Un redémarrage ou un second appel de clôture ne peut donc
pas doubler une récompense.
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

#: (palier, seuil d'XP saisonnier, XP de récompense, Éclats)
PALIERS_DEFAUT = (
    (1, 100, 20, 10),
    (2, 300, 40, 25),
    (3, 600, 75, 50),
)
MULTIPLICATEUR_MIN = 1.0
MULTIPLICATEUR_MAX = 5.0
MAX_NOM = 80
MAX_THEME = 160

_COLONNES = (
    "id", "nom", "theme", "date_debut", "date_fin", "date_cloture",
    "multiplicateur", "statut", "badge_id", "badge_nom", "badge_emoji",
    "environnement", "date_creation", "date_maj",
)


def _env(environnement: str | None) -> str:
    return "test" if environnement == "test" else "prod"


def _jour() -> str:
    return niveaux.jour_paris()


def _ligne_saison(ligne) -> dict | None:
    if ligne is None:
        return None
    return dict(zip(_COLONNES, tuple(ligne)))


def _lire(ref, environnement: str) -> dict | None:
    conn = db.get_connection()
    try:
        if str(ref).isdigit():
            ligne = conn.execute(
                f"SELECT {', '.join(_COLONNES)} FROM saisons "
                "WHERE id = ? AND environnement = ?",
                (int(ref), environnement),
            ).fetchone()
        else:
            ligne = conn.execute(
                f"SELECT {', '.join(_COLONNES)} FROM saisons "
                "WHERE lower(nom) = lower(?) AND environnement = ?",
                (str(ref).strip(), environnement),
            ).fetchone()
        return _ligne_saison(ligne)
    finally:
        conn.close()


def _slug(texte: str) -> str:
    propre = "".join(
        caractere.lower() if caractere.isalnum() else "_"
        for caractere in str(texte or "saison")
    )
    return "_".join(partie for partie in propre.split("_") if partie)[:30] or "saison"


def saison_active(environnement: str = "prod") -> dict | None:
    """La saison au statut actif, ou None."""
    env = _env(environnement)
    conn = db.get_connection()
    try:
        ligne = conn.execute(
            f"SELECT {', '.join(_COLONNES)} FROM saisons "
            "WHERE environnement = ? AND statut = 'active' "
            "ORDER BY id DESC LIMIT 1",
            (env,),
        ).fetchone()
        return _ligne_saison(ligne)
    finally:
        conn.close()


def saisons_passees(environnement: str = "prod", limite: int = 10) -> list[dict]:
    env = _env(environnement)
    conn = db.get_connection()
    try:
        lignes = conn.execute(
            f"SELECT {', '.join(_COLONNES)} FROM saisons "
            "WHERE environnement = ? AND statut = 'close' "
            "ORDER BY date_fin DESC, id DESC LIMIT ?",
            (env, max(1, min(int(limite or 10), 50))),
        ).fetchall()
        return [_ligne_saison(ligne) for ligne in lignes if ligne]
    finally:
        conn.close()


def historique(environnement: str = "prod", limite: int = 10) -> list[dict]:
    return saisons_passees(environnement, limite)


def trouver(ref: str | int | None, environnement: str = "prod") -> dict | None:
    if ref is None or str(ref).strip() == "":
        return saison_active(environnement)
    return _lire(ref, _env(environnement))


def creer(
    nom: str,
    date_debut: str,
    date_fin: str,
    *,
    theme: str = "",
    multiplicateur: float = 1.0,
    badge_nom: str | None = None,
    badge_emoji: str = "🏅",
    cree_par: str | None = None,
    environnement: str = "prod",
) -> dict:
    """Ouvre une saison. Refuse une deuxième saison active."""
    env = _env(environnement)
    nom = str(nom or "").strip()[:MAX_NOM]
    theme = str(theme or "").strip()[:MAX_THEME]
    if not nom:
        return {"ok": False, "erreur": "Le nom de la saison est obligatoire."}
    try:
        debut = date.fromisoformat(str(date_debut))
        fin = date.fromisoformat(str(date_fin))
    except ValueError:
        return {"ok": False, "erreur": "Les dates doivent être au format AAAA-MM-JJ."}
    if fin < debut:
        return {"ok": False, "erreur": "La date de fin précède la date de début."}
    try:
        multi = float(multiplicateur)
    except (TypeError, ValueError):
        return {"ok": False, "erreur": "Le multiplicateur doit être un nombre."}
    if not MULTIPLICATEUR_MIN <= multi <= MULTIPLICATEUR_MAX:
        return {
            "ok": False,
            "erreur": (
                f"Le multiplicateur doit être compris entre "
                f"{MULTIPLICATEUR_MIN:g} et {MULTIPLICATEUR_MAX:g}."
            ),
        }
    badge_nom = (str(badge_nom or "").strip() or f"Badge {nom}")[:MAX_NOM]
    badge_emoji = str(badge_emoji or "🏅").strip()[:8] or "🏅"

    conn = db.get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        curseur = conn.execute(
            """
            INSERT INTO saisons
                (nom, theme, date_debut, date_fin, multiplicateur, statut,
                 badge_nom, badge_emoji, environnement, cree_par)
            VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?, ?)
            """,
            (nom, theme, debut.isoformat(), fin.isoformat(), multi,
             badge_nom, badge_emoji, env, str(cree_par or "")[:80]),
        )
        saison_id = int(curseur.lastrowid)
        badge_id = f"saison_{saison_id}_{_slug(nom)}"
        conn.execute(
            "UPDATE saisons SET badge_id = ? WHERE id = ?",
            (badge_id, saison_id),
        )
        conn.execute(
            """
            INSERT INTO badges_catalogue
                (badge_id, nom, emoji, description, source, environnement)
            VALUES (?, ?, ?, ?, 'saison', ?)
            """,
            (badge_id, badge_nom, badge_emoji,
             f"Badge de la saison « {nom} »", env),
        )
        for palier, seuil, xp, eclats in PALIERS_DEFAUT:
            conn.execute(
                """
                INSERT INTO saison_paliers
                    (saison_id, palier, seuil_xp, recompense_xp, eclats, badge_id)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (saison_id, palier, seuil, xp, eclats,
                 badge_id if palier == PILIER_BADGE else None),
            )
        conn.commit()
    except Exception as exc:
        conn.rollback()
        logger.warning("Création de saison refusée : %s", exc)
        return {
            "ok": False,
            "erreur": (
                "Une saison active existe déjà sur cet environnement "
                "ou ce nom est déjà utilisé."
            ),
        }
    finally:
        conn.close()
    saison = _lire(saison_id, env)
    return {"ok": True, "saison": saison}


#: Le badge est remis au dernier palier par défaut.
PILIER_BADGE = PALIERS_DEFAUT[-1][0]


def paliers(saison_id: int, environnement: str = "prod") -> list[dict]:
    conn = db.get_connection()
    try:
        lignes = conn.execute(
            """
            SELECT palier, seuil_xp, recompense_xp, eclats, badge_id
            FROM saison_paliers WHERE saison_id = ? ORDER BY palier
            """,
            (int(saison_id),),
        ).fetchall()
        return [
            {
                "palier": int(l[0]),
                "seuil_xp": int(l[1]),
                "recompense_xp": int(l[2]),
                "eclats": int(l[3]),
                "badge_id": l[4],
            }
            for l in lignes
        ]
    finally:
        conn.close()


def _bornes(saison: dict) -> tuple[str, str]:
    debut = str(saison["date_debut"])
    if saison.get("date_cloture"):
        fin = str(saison["date_cloture"])
    else:
        fin = str(saison["date_fin"])
        today = _jour()
        if fin > today:
            fin = today
    return debut, fin


def xp_saison(user_id: str | int, saison: dict, environnement: str = "prod") -> int:
    env = _env(environnement)
    debut, fin = _bornes(saison)
    if fin < debut:
        return 0
    conn = db.get_connection()
    try:
        ligne = conn.execute(
            """
            SELECT COALESCE(SUM(xp_credite), 0) FROM xp_journal
            WHERE user_id = ? AND environnement = ?
              AND jour BETWEEN ? AND ?
            """,
            (str(user_id), env, debut, fin),
        ).fetchone()
        return int(ligne[0] or 0) if ligne else 0
    finally:
        conn.close()


def classement_saison(
    saison: dict,
    environnement: str = "prod",
    limite: int = 10,
) -> list[dict]:
    env = _env(environnement)
    debut, fin = _bornes(saison)
    if fin < debut:
        return []
    conn = db.get_connection()
    try:
        lignes = conn.execute(
            """
            SELECT user_id, MAX(nom) AS nom, SUM(xp_credite) AS xp
            FROM xp_journal
            WHERE environnement = ? AND jour BETWEEN ? AND ?
            GROUP BY user_id
            HAVING SUM(xp_credite) > 0
            ORDER BY xp DESC, MAX(date_creation) ASC
            LIMIT ?
            """,
            (env, debut, fin, max(1, min(int(limite or 10), 25))),
        ).fetchall()
        return [
            {
                "rang": index,
                "user_id": str(ligne[0]),
                "nom": str(ligne[1] or "Membre"),
                "xp": int(ligne[2] or 0),
            }
            for index, ligne in enumerate(lignes, start=1)
        ]
    finally:
        conn.close()


def rang_saison(user_id: str | int, saison: dict, environnement: str = "prod") -> int | None:
    env = _env(environnement)
    xp = xp_saison(user_id, saison, env)
    if xp <= 0:
        return None
    debut, fin = _bornes(saison)
    conn = db.get_connection()
    try:
        ligne = conn.execute(
            """
            SELECT COUNT(*) + 1 FROM (
                SELECT user_id, SUM(xp_credite) AS total
                FROM xp_journal
                WHERE environnement = ? AND jour BETWEEN ? AND ?
                GROUP BY user_id
                HAVING total > ?
            )
            """,
            (env, debut, fin, xp),
        ).fetchone()
        return int(ligne[0] or 1) if ligne else None
    finally:
        conn.close()


def recompenses_membre(
    user_id: str | int, saison_id: int, environnement: str = "prod"
) -> dict[int, dict]:
    conn = db.get_connection()
    try:
        lignes = conn.execute(
            """
            SELECT palier, xp, eclats, badge_id FROM saison_recompenses
            WHERE saison_id = ? AND user_id = ? AND environnement = ?
            """,
            (int(saison_id), str(user_id), _env(environnement)),
        ).fetchall()
        return {
            int(ligne[0]): {
                "xp": int(ligne[1] or 0),
                "eclats": int(ligne[2] or 0),
                "badge_id": ligne[3],
            }
            for ligne in lignes
        }
    finally:
        conn.close()


def etat_membre(
    user_id: str | int,
    nom: str | None = None,
    *,
    saison: str | int | None = None,
    environnement: str = "prod",
) -> dict:
    env = _env(environnement)
    choisie = trouver(saison, env)
    if choisie is None:
        return {
            "saison": None,
            "passees": saisons_passees(env),
            "environnement": env,
            "user_id": str(user_id),
        }
    xp = xp_saison(user_id, choisie, env)
    obtenues = recompenses_membre(user_id, int(choisie["id"]), env)
    paliers_saison = []
    for palier in paliers(int(choisie["id"]), env):
        paliers_saison.append({
            **palier,
            "atteint": xp >= palier["seuil_xp"],
            "recompense": obtenues.get(palier["palier"]),
        })
    return {
        "saison": choisie,
        "passees": saisons_passees(env),
        "user_id": str(user_id),
        "nom": nom,
        "xp": xp,
        "rang": rang_saison(user_id, choisie, env),
        "paliers": paliers_saison,
        "environnement": env,
    }


def _participants(saison: dict, environnement: str) -> list[dict]:
    debut, fin = _bornes(saison)
    if fin < debut:
        return []
    conn = db.get_connection()
    try:
        lignes = conn.execute(
            """
            SELECT user_id, MAX(nom) AS nom, SUM(xp_credite) AS xp
            FROM xp_journal
            WHERE environnement = ? AND jour BETWEEN ? AND ?
            GROUP BY user_id
            HAVING SUM(xp_credite) > 0
            ORDER BY xp DESC
            """,
            (environnement, debut, fin),
        ).fetchall()
        return [
            {"user_id": str(l[0]), "nom": str(l[1] or "Membre"), "xp": int(l[2] or 0)}
            for l in lignes
        ]
    finally:
        conn.close()


def _equiper_badge(user_id: str, badge_id: str, env: str) -> None:
    colonne = "badge_test" if env == "test" else "badge"
    conn = db.get_connection()
    try:
        conn.execute(
            f"UPDATE membres_niveaux SET {colonne} = ?, date_maj = datetime('now') "
            "WHERE user_id = ?",
            (badge_id, str(user_id)),
        )
        conn.commit()
    finally:
        conn.close()


def cloturer(
    saison: str | int,
    *,
    environnement: str = "prod",
    date_cloture: str | None = None,
) -> dict:
    """Clôt une saison et verse les paliers atteints, une seule fois."""
    env = _env(environnement)
    cible = trouver(saison, env)
    if cible is None:
        return {"ok": False, "erreur": "Saison introuvable."}
    if cible["statut"] == "close":
        return {"ok": False, "erreur": "Cette saison est déjà clôturée."}
    jour = str(date_cloture or _jour())
    if jour < cible["date_debut"]:
        jour = cible["date_debut"]
    travail = dict(cible)
    travail["date_cloture"] = jour
    participants = _participants(travail, env)
    paliers_saison = paliers(int(cible["id"]), env)
    recompenses = 0
    badges = 0
    for participant in participants:
        for palier in paliers_saison:
            if participant["xp"] < palier["seuil_xp"]:
                continue
            reference = (
                f"saison:{env}:{cible['id']}:{participant['user_id']}:"
                f"{palier['palier']}"
            )
            niveaux.ajouter_xp(
                participant["user_id"], participant["nom"],
                palier["recompense_xp"],
                source="saison" if env == "prod" else "test_saison",
                reference=reference,
                eclats=palier["eclats"],
                appliquer_plafond=False,
                appliquer_multiplicateur=False,
                environnement=env,
            )
            conn = db.get_connection()
            try:
                curseur = conn.execute(
                    """
                    INSERT OR IGNORE INTO saison_recompenses
                        (saison_id, user_id, palier, xp, eclats, badge_id,
                         environnement)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (cible["id"], participant["user_id"], palier["palier"],
                     palier["recompense_xp"], palier["eclats"],
                     palier["badge_id"], env),
                )
                conn.commit()
                nouveau_palier = bool(curseur.rowcount)
            finally:
                conn.close()
            # Un redémarrage avant le passage en `close` rejoue la clôture :
            # le crédit est idempotent et la ligne existante ne doit pas être
            # comptée comme une nouvelle récompense.
            if nouveau_palier:
                recompenses += 1
            if palier["badge_id"]:
                conn = db.get_connection()
                try:
                    curseur = conn.execute(
                        """
                        INSERT OR IGNORE INTO badges_membres
                            (user_id, badge_id, source, saison_id, environnement)
                        VALUES (?, ?, 'saison', ?, ?)
                        """,
                        (participant["user_id"], palier["badge_id"],
                         cible["id"], env),
                    )
                    conn.commit()
                    nouveau_badge = bool(curseur.rowcount)
                finally:
                    conn.close()
                # Ne jamais rééquiper un badge lors d'une reprise : le membre
                # a pu choisir un autre badge entre-temps.
                if nouveau_badge:
                    _equiper_badge(
                        participant["user_id"], palier["badge_id"], env
                    )
                    badges += 1
    conn = db.get_connection()
    try:
        curseur = conn.execute(
            """
            UPDATE saisons
            SET statut = 'close', date_cloture = ?, date_maj = datetime('now')
            WHERE id = ? AND environnement = ? AND statut = 'active'
            """,
            (jour, cible["id"], env),
        )
        conn.commit()
        fermee = bool(curseur.rowcount)
    finally:
        conn.close()
    if not fermee:
        # Une autre exécution a clôturé la saison entre-temps : le crédit est
        # déjà idempotent, mais on ne prétend pas avoir fermé cette fois-ci.
        return {
            "ok": False,
            "erreur": "Cette saison est déjà clôturée.",
            "saison": trouver(cible["id"], env),
            "participants": len(participants),
            "recompenses": recompenses,
            "badges": badges,
        }
    return {
        "ok": True,
        "saison": trouver(cible["id"], env),
        "participants": len(participants),
        "recompenses": recompenses,
        "badges": badges,
    }


def cloturer_expirees(
    environnement: str = "prod", *, jour: str | None = None
) -> list[dict]:
    """Clôt les saisons dont la date de fin est passée. Idempotent.

    `jour` permet à la boucle de sélection de raisonner sur la même
    horloge que ses autres étapes ; sans lui, la date de Paris reste la
    référence (comportement historique de l'amorçage).
    """
    env = _env(environnement)
    today = str(jour or _jour())
    conn = db.get_connection()
    try:
        lignes = conn.execute(
            "SELECT id, date_fin FROM saisons "
            "WHERE environnement = ? AND statut = 'active' AND date_fin < ?",
            (env, today),
        ).fetchall()
    finally:
        conn.close()
    resultats = []
    for saison_id, date_fin in lignes:
        # La saison s'arrête à sa date de fin, pas au jour où le bot la
        # constate : les XP du jour suivant appartiennent déjà à la
        # nouvelle saison, qui commence le lendemain.
        resultat = cloturer(
            saison_id, environnement=env, date_cloture=str(date_fin)
        )
        if resultat.get("ok"):
            resultats.append(resultat)
    return resultats


def _affiche_paliers(etat: dict) -> str:
    lignes = []
    for palier in etat.get("paliers", []):
        coche = "✅" if palier["recompense"] else ("🎁" if palier["atteint"] else "⏳")
        lignes.append(
            f"{coche} **{palier['seuil_xp']} XP** → "
            f"{palier['recompense_xp']} XP + {palier['eclats']} ✨"
            + (" + badge" if palier.get("badge_id") else "")
        )
    return "\n".join(lignes) or "Aucun palier configuré."


def embed_etat(etat: dict) -> discord.Embed:
    saison = etat.get("saison")
    if saison is None:
        passees = etat.get("passees") or []
        lignes = "\n".join(
            f"• **{s['nom']}** — {s['date_debut']} → {s['date_fin']}"
            for s in passees[:8]
        ) or "Aucune saison passée."
        embed = discord.Embed(
            title="🌌 Saisons",
            description=(
                "Aucune saison active pour le moment.\n\n"
                f"**Historique**\n{lignes}"
            ),
            color=0x5DA9E9,
        )
        embed.set_footer(text="Une nouvelle saison peut être ouverte par l'équipe")
        return embed
    statut = "🟢 En cours" if saison["statut"] == "active" else "🏁 Terminée"
    embed = discord.Embed(
        title=f"🌌 {saison['nom']}",
        description=(
            f"**{saison.get('theme') or 'Saison de progression'}**\n"
            f"{statut} · du **{saison['date_debut']}** au "
            f"**{saison['date_fin']}**\n"
            f"Multiplicateur d'XP : **×{float(saison['multiplicateur']):g}**"
        ),
        color=0x9B59B6 if saison["statut"] == "active" else 0x7F8C8D,
    )
    embed.add_field(
        name="Ton avancement",
        value=(
            f"**{etat['xp']} XP** de saison"
            + (f" · rang **#{etat['rang']}**" if etat.get("rang") else "")
        ),
        inline=False,
    )
    embed.add_field(name="Paliers", value=_affiche_paliers(etat), inline=False)
    if saison.get("badge_id"):
        embed.add_field(
            name="Badge de saison",
            value=(
                f"{saison.get('badge_emoji') or '🏅'} "
                f"**{saison.get('badge_nom') or 'Badge de saison'}** "
                "(dernier palier)"
            ),
            inline=False,
        )
    passees = etat.get("passees") or []
    if passees:
        embed.add_field(
            name="Saisons passées",
            value=" · ".join(s["nom"] for s in passees[:5]),
            inline=False,
        )
    embed.set_footer(text="Les récompenses de saison sont hors plafond")
    return embed


def embed_classement(saison: dict, top: list[dict]) -> discord.Embed:
    lignes = [
        f"`{membre['rang']:>2}.` **{membre['nom']}** — "
        f"{membre['xp']} XP"
        for membre in top
    ]
    embed = discord.Embed(
        title=f"🏆 Classement — {saison['nom']}",
        description="\n".join(lignes) or "Personne n'a encore marqué de points.",
        color=0xF1C40F,
    )
    embed.set_footer(text=f"Saison du {saison['date_debut']} au {saison['date_fin']}")
    return embed


def embed_annonce(saison: dict) -> discord.Embed:
    embed = discord.Embed(
        title=f"🌌 Nouvelle saison : {saison['nom']}",
        description=(
            f"**{saison.get('theme') or 'Une nouvelle page de la station'}**\n"
            f"Du **{saison['date_debut']}** au **{saison['date_fin']}**.\n"
            f"Tous les gains d'XP sont multipliés par "
            f"**×{float(saison['multiplicateur']):g}** !"
        ),
        color=0x9B59B6,
    )
    embed.add_field(
        name="Paliers",
        value="\n".join(
            f"**{seuil} XP** → {xp} XP + {eclats} ✨"
            + (" + badge" if palier == PILIER_BADGE else "")
            for palier, seuil, xp, eclats in PALIERS_DEFAUT
        ),
        inline=False,
    )
    embed.set_footer(text="Consulte /saison pour ton avancement")
    return embed


class BoutonSaison(BoutonPersistant):
    def __init__(self, action: str, label: str):
        super().__init__(
            label=label,
            style=discord.ButtonStyle.secondary,
            custom_id=f"saison:{action}",
        )
        self.action = action

    async def callback(self, interaction: discord.Interaction) -> None:
        salon_id = int(
            getattr(interaction, "channel_id", None)
            or getattr(getattr(interaction, "channel", None), "id", 0)
            or 0
        )
        env = salons_staff.environnement_pour_salon(salon_id)
        if self.action == "moi":
            nom = (
                getattr(interaction.user, "display_name", None)
                or getattr(interaction.user, "name", None)
                or "Membre"
            )
            etat = etat_membre(interaction.user.id, nom, environnement=env)
            await interaction.response.send_message(
                embed=embed_etat(etat), ephemeral=True
            )
            return
        saison = saison_active(env)
        if saison is None:
            await interaction.response.send_message(
                "Aucune saison active.", ephemeral=True
            )
            return
        await interaction.response.send_message(
            embed=embed_classement(saison, classement_saison(saison, env)),
            ephemeral=True,
        )


class VueSaison(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(BoutonSaison("moi", "Mon avancement"))
        self.add_item(BoutonSaison("classement", "Classement"))
