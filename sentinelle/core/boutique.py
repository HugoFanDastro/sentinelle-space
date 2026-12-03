"""Boutique en Éclats : cosmétiques permanents, sans avantage d'XP.

Quatre badges sont proposés. Un membre ne peut acheter qu'une fois le
même article par mois ; un nouvel achat dans un mois ultérieur est
possible. Cliquer sur un badge déjà possédé ce mois-ci le rééquipe
gratuitement, ce qui évite de bloquer un membre qui veut changer de
badge.

Aucun rôle Discord n'est créé ni retiré ici : le badge est une donnée
affichée par /profil, pas une permission.
"""

import discord

from sentinelle.core import database as db
from sentinelle.core import evenements
from sentinelle.core import niveaux
from sentinelle.core.boutons_persistants import BoutonPersistant
from sentinelle.core import salons_staff

ARTICLES = (
    {
        "id": "badge_lune",
        "nom": "Badge Lune",
        "emoji": "🌙",
        "prix": 40,
        "description": "Un croissant de Lune pour les veilleurs.",
    },
    {
        "id": "badge_comete",
        "nom": "Badge Comète",
        "emoji": "☄️",
        "prix": 70,
        "description": "Pour ceux qui traversent le ciel sans ralentir.",
    },
    {
        "id": "badge_aurore",
        "nom": "Badge Aurore",
        "emoji": "✨",
        "prix": 100,
        "description": "La lumière des particules, en permanence.",
    },
    {
        "id": "badge_phare",
        "nom": "Badge Phare",
        "emoji": "🌌",
        "prix": 150,
        "description": "Le badge des grands explorateurs de la station.",
    },
)

_ARTICLES = {article["id"]: article for article in ARTICLES}


def _env(environnement: str | None) -> str:
    return "test" if environnement == "test" else "prod"


def article(article_id: str) -> dict | None:
    return _ARTICLES.get(str(article_id))


def badge_nom(article_id: str | None) -> str | None:
    if not article_id:
        return None
    article = _ARTICLES.get(str(article_id))
    if article is not None:
        return f"{article['emoji']} {article['nom']}"
    # Badge de saison (ou autre badge catalogue) : la boutique reste le
    # point d'affichage unique de `/profil`.
    conn = db.get_connection()
    try:
        ligne = conn.execute(
            "SELECT emoji, nom FROM badges_catalogue WHERE badge_id = ?",
            (str(article_id),),
        ).fetchone()
    except Exception:
        ligne = None
    finally:
        conn.close()
    if ligne is None:
        return None
    return f"{ligne[0]} {ligne[1]}"


def acheter(
    user_id: str | int,
    article_id: str,
    *,
    environnement: str = "prod",
) -> dict:
    """Achète (ou rééquipe) un badge. Ne lève pas pour un solde insuffisant."""
    env = _env(environnement)
    identifiant = str(user_id)
    article = _ARTICLES.get(str(article_id))
    if article is None:
        return {"ok": False, "erreur": "Article inconnu."}
    mois = niveaux.mois_iso()
    colonne_eclats = "eclats_test" if env == "test" else "eclats"
    colonne_badge = "badge_test" if env == "test" else "badge"

    conn = db.get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        ligne = conn.execute(
            f"SELECT {colonne_eclats}, {colonne_badge} "
            "FROM membres_niveaux WHERE user_id = ?",
            (identifiant,),
        ).fetchone()
        solde = int(ligne[0] or 0) if ligne else 0
        deja = conn.execute(
            """
            SELECT 1 FROM boutique_achats
            WHERE user_id = ? AND article_id = ? AND mois = ?
              AND environnement = ?
            """,
            (identifiant, article["id"], mois, env),
        ).fetchone()
        if deja is not None:
            if ligne is not None:
                conn.execute(
                    f"UPDATE membres_niveaux SET {colonne_badge} = ?, "
                    "date_maj = datetime('now') WHERE user_id = ?",
                    (article["id"], identifiant),
                )
                conn.commit()
            else:
                conn.rollback()
            return {
                "ok": True,
                "deja": True,
                "article": article,
                "prix": 0,
                "reste": solde,
                "etat": niveaux.stats_membre(identifiant, environnement=env),
            }
        if solde < article["prix"]:
            conn.rollback()
            return {
                "ok": False,
                "manque": article["prix"] - solde,
                "article": article,
                "solde": solde,
            }
        conn.execute(
            f"UPDATE membres_niveaux SET {colonne_eclats} = ?, "
            f"{colonne_badge} = ?, date_maj = datetime('now') "
            "WHERE user_id = ?",
            (solde - article["prix"], article["id"], identifiant),
        )
        conn.execute(
            """
            INSERT INTO boutique_achats
                (user_id, article_id, mois, prix, environnement)
            VALUES (?, ?, ?, ?, ?)
            """,
            (identifiant, article["id"], mois, article["prix"], env),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return {
        "ok": True,
        "deja": False,
        "article": article,
        "prix": article["prix"],
        "reste": solde - article["prix"],
        "etat": niveaux.stats_membre(identifiant, environnement=env),
    }


class BoutonAchat(BoutonPersistant):
    """Bouton d'achat persistant, un par article."""

    def __init__(self, article: dict):
        super().__init__(
            label=f"{article['emoji']} {article['prix']} ✨",
            style=discord.ButtonStyle.secondary,
            custom_id=f"boutique:{article['id']}",
        )
        self.article_id = article["id"]

    async def callback(self, interaction: discord.Interaction) -> None:
        salon_id = int(
            getattr(interaction, "channel_id", None)
            or getattr(getattr(interaction, "channel", None), "id", 0)
            or 0
        )
        env = salons_staff.environnement_pour_salon(salon_id)
        resultat = acheter(
            interaction.user.id, self.article_id, environnement=env
        )
        if not resultat.get("ok"):
            await interaction.response.send_message(
                f"💸 Il te manque **{resultat.get('manque', 0)} ✨** pour "
                f"**{resultat['article']['nom']}**.",
                ephemeral=True,
            )
            return
        article = resultat["article"]
        if resultat.get("deja"):
            texte = (
                f"✅ Tu possèdes déjà **{article['nom']}** ce mois-ci : "
                "il est maintenant équipé."
            )
        else:
            texte = (
                f"🎉 **{article['nom']}** acheté pour **{resultat['prix']} ✨**.\n"
                f"Il est équipé sur ton profil. Solde : "
                f"**{resultat['reste']} ✨**."
            )
        try:
            recompenses = evenements.verifier_et_recompenser(
                interaction.user.id,
                getattr(interaction.user, "display_name", None)
                or getattr(interaction.user, "name", None),
                environnement=env,
            )
            for recompense in recompenses:
                await evenements.attribuer_role(
                    interaction.user, interaction.guild, recompense
                )
        except Exception:
            recompenses = []
        recompenses = [r for r in recompenses if not r.get("reparation")]
        if recompenses:
            texte += "\n🎪 " + " · ".join(
                f"**{r['evenement']['nom']}** (+{r['gagne']} XP, +{r['eclats']} ✨)"
                for r in recompenses
            )
        await interaction.response.send_message(texte, ephemeral=True)


class VueBoutique(discord.ui.View):
    """Vue persistante de la boutique."""

    def __init__(self):
        super().__init__(timeout=None)
        for article in ARTICLES:
            self.add_item(BoutonAchat(article))


def texte_catalogue(solde: int) -> str:
    lignes = [f"**Solde : {solde} ✨**", ""]
    for article in ARTICLES:
        lignes.append(
            f"{article['emoji']} **{article['nom']}** — {article['prix']} ✨\n"
            f"-# {article['description']}"
        )
    return "\n".join(lignes)


def solde(user_id: str | int, environnement: str = "prod") -> int:
    etat = niveaux.stats_membre(user_id, environnement=environnement)
    return int(etat.get("eclats") or 0)
