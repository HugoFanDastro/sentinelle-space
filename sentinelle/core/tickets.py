"""
🎫 Tickets de suggestions (07/11/2026)

Demande utilisateur : « que le salon de suggestions soit un salon où on crée
des tickets à chaque requête, et que les admins puissent traiter ».

Pourquoi pas un bot tiers : la Sentinelle tourne déjà en gateway avec des
vues persistantes — un ticket n'est qu'un salon privé, et les échanges
restent chez nous (aucune donnée envoyée à une app externe).

Fonctionnement :

  · UN message dans `#suggestions-retours` porte « 🎫 Ouvrir un ticket » ;
  · le clic crée `ticket-<pseudo>` dans la MÊME catégorie que le salon,
    visible de l'auteur, de `👑 Admin` et du bot — invisible des autres
    (un `@everyone` en `view_channel=False`) ;
  · un seul ticket ouvert par personne : un second clic renvoie vers
    l'existant. Sans ça, trois clics créent trois salons et Discord
    plafonne à 500 salons par serveur ;
  · « 🔒 Fermer » n'est accepté QUE d'un admin (`Gérer les salons` ou le
    rôle `👑 Admin`) : le salon est SUPPRIMÉ (décision du 07/11 — plus de
    salons `ferme-…` qui s'accumulent), et la catégorie `🎫 Tickets` est
    supprimée avec lui s'il ne reste aucun autre ticket ouvert.

⚠️ Le bot doit avoir « Gérer les salons ». Sans lui, l'ouverture échoue en
403 et le message éphémère le dit, au lieu d'un « rien ne se passe ».
"""

import logging

import discord

from sentinelle.core import database as db
from sentinelle.core.boutons_persistants import BoutonPersistant
from sentinelle.core.config import config
from sentinelle.core.roles_publics import ROLE_ADMIN, ROLE_MEMBRE

logger = logging.getLogger(__name__)

ETAT_PANNEAU = "panneau_tickets"
#: À incrémenter dès que le panneau change : Discord ne met JAMAIS à jour
#: les composants d'un message déjà posté, `installer` doit le reposter.
#: v1 = panneau initial ; v2 = republication du 07/11 après le message
#: « L'application n'a pas répondu à temps » : le panneau avait été posté
#: par un processus tué quelques secondes plus tard par un redéploiement.
#: Republier depuis le processus vivant garantit que le message affiché
#: correspond à une session qui écoute réellement.
VERSION_PANNEAU = 2

BOUTON_OUVRIR = "ticket:ouvrir"
BOUTON_FERMER = "ticket:fermer"

#: Préfixe des salons créés. Un salon fermé est renommé `ferme-…` : c'est
#: ce qui le distingue d'un ticket encore actif, sans colonne en base.
PREFIXE = "ticket-"
PREFIXE_FERME = "ferme-"

#: Marque dans le `topic` du salon : `ticket:<id utilisateur>`. Sert à
#: retrouver le ticket d'une personne (un seul à la fois) et à savoir qui
#: remettre en lecture seule à la clôture.
MARQUE_TOPIC = "ticket:"

#: Catégorie DÉDIÉE aux tickets (07/11). Piège mesuré : créé dans la
#: catégorie `suggestions/retours`, un ticket héritait de son « Voir »
#: accordé à `✅ Membre` — tous les membres voyaient donc tous les tickets
#: malgré le `@everyone` masqué. Une catégorie à nous, fermée par défaut,
#: rend la confidentialité indépendante des réglages du salon source.
NOM_CATEGORIE = "🎫 Tickets"

#: Texte du panneau public. Une seule source : l'installation ET la mise à
#: jour d'un panneau existant utilisent exactement ce texte.
TEXTE_PANNEAU = (
    "**Une idée, un bug, une suggestion ?**\n"
    "Clique sur « 🎫 Ouvrir un ticket » : un salon privé s'ouvre "
    "entre toi et l'équipe."
)


def salon_textuel(guilde, identifiant):
    """Salon TEXTUEL correspondant à l'identifiant, ou None.

    Piège réel du 07/11 : `get_channel` rend aussi bien un salon qu'une
    CATÉGORIE. Une catégorie n'a pas de `send` — l'erreur brute était un
    `AttributeError` au boot, illisible. On vérifie la capacité plutôt que
    le type : c'est ce dont on a besoin.
    """
    if not identifiant:
        return None
    salon = guilde.get_channel(int(identifiant))
    if salon is None or not hasattr(salon, "send"):
        return None
    return salon


def nom_salon(pseudo: str) -> str:
    """Nom de salon sûr : minuscules, ASCII raisonnable, longueur bornée.

    Discord refuse certains caractères et plafonne à 100 caractères ; un
    pseudo peut contenir des emojis ou des espaces.
    """
    propre = "".join(
        c if (c.isalnum() or c in "-_") else "-" for c in (pseudo or "").lower()
    )
    propre = "-".join(part for part in propre.split("-") if part)
    return (PREFIXE + (propre or "membre"))[:90]


def ticket_existant(guilde, user_id: int):
    """Salon du ticket encore ACTIF d'un membre, ou None.

    Un salon `ferme-…` n'est pas rouvert : l'auteur doit créer un nouveau
    ticket, sinon la clôture ne servirait à rien.
    """
    marque = f"{MARQUE_TOPIC}{user_id}"
    for salon in getattr(guilde, "text_channels", None) or []:
        if marque not in (getattr(salon, "topic", "") or ""):
            continue
        if str(getattr(salon, "name", "")).startswith(PREFIXE_FERME):
            continue
        return salon
    return None


def _est_admin(membre) -> bool:
    """Admin = « Gérer les salons », ou porteur du rôle `👑 Admin`."""
    permissions = getattr(membre, "guild_permissions", None)
    if permissions is not None and getattr(permissions, "manage_channels", False):
        return True
    for role in getattr(membre, "roles", None) or []:
        if getattr(role, "name", None) == ROLE_ADMIN:
            return True
    return False


async def _categorie_tickets(guilde):
    """Catégorie fermée des tickets, créée à la première ouverture.

    Retourne None si Discord refuse : on retombe alors sur la catégorie du
    salon source, avec le refus explicite de `✅ Membre` en second filet.
    """
    categorie = discord.utils.get(getattr(guilde, "categories", None) or [], name=NOM_CATEGORIE)
    if categorie is not None:
        return categorie
    try:
        return await guilde.create_category(
            NOM_CATEGORIE,
            overwrites={
                guilde.default_role: discord.PermissionOverwrite(view_channel=False)
            },
            reason="Sentinelle Spatiale — tickets privés",
        )
    except Exception:
        logger.exception("Catégorie de tickets non créée")
        return None


async def ouvrir_ticket(interaction) -> None:
    """Crée le salon privé du ticket. Suppose l'interaction déjà ACK."""
    guilde = getattr(interaction, "guild", None)
    if guilde is None:
        await interaction.followup.send(
            "❌ Ticket impossible : serveur introuvable.", ephemeral=True
        )
        return

    salon_id = int(getattr(config, "SALON_SUGGESTIONS", 0) or 0)
    source = salon_textuel(guilde, salon_id)
    if source is None:
        await interaction.followup.send(
            "❌ Le salon des suggestions n'est pas disponible pour le moment.",
            ephemeral=True,
        )
        return

    auteur = interaction.user
    existant = ticket_existant(guilde, auteur.id)
    if existant is not None:
        await interaction.followup.send(
            f"🎫 Tu as déjà un ticket ouvert : {existant.mention}",
            ephemeral=True,
        )
        return

    admin = discord.utils.get(guilde.roles, name=ROLE_ADMIN)
    membre = discord.utils.get(guilde.roles, name=ROLE_MEMBRE)
    categorie = await _categorie_tickets(guilde)
    surcharges = {
        guilde.default_role: discord.PermissionOverwrite(view_channel=False),
        auteur: discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            read_message_history=True,
            attach_files=True,
        ),
        guilde.me: discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            read_message_history=True,
            manage_channels=True,
        ),
    }
    if admin is not None:
        surcharges[admin] = discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            read_message_history=True,
            manage_channels=True,
        )
    if membre is not None:
        # Second filet : même si la catégorie de repli accorde « Voir » au
        # rôle Membre (c'est le cas de `suggestions/retours`), le ticket
        # reste fermé aux autres membres au niveau du salon.
        surcharges[membre] = discord.PermissionOverwrite(view_channel=False)

    try:
        salon = await guilde.create_text_channel(
            name=nom_salon(getattr(auteur, "display_name", None) or auteur.name),
            category=categorie or getattr(source, "category", None),
            overwrites=surcharges,
            topic=f"{MARQUE_TOPIC}{auteur.id}",
            reason="Sentinelle Spatiale — ticket de suggestion",
        )
    except discord.Forbidden:
        logger.warning("Création de ticket refusée (Gérer les salons manquant)")
        await interaction.followup.send(
            "❌ Je ne peux pas ouvrir le ticket pour le moment. "
            "Réessaie dans un instant.",
            ephemeral=True,
        )
        return
    except discord.HTTPException:
        logger.exception("Création de ticket impossible")
        await interaction.followup.send(
            "❌ Discord a refusé la création du ticket, réessaie dans un instant.",
            ephemeral=True,
        )
        return

    try:
        lignes = [f"🎫 **Ticket de {auteur.mention}**"]
        if admin is not None:
            # Mention RÉELLE du rôle : sans elle, le salon est visible des
            # admins mais Discord ne leur envoie aucune notification.
            lignes.append(f"{admin.mention} — un nouveau ticket est ouvert.")
        lignes.append(
            "Décris ta demande ici : l'équipe te répondra. "
            "Quand c'est réglé, le ticket est fermé."
        )
        await salon.send(
            content="\n".join(lignes),
            view=VueTicket(),
        )
    except Exception:
        # Le salon existe : on ne le laisse pas orphelin sans explication.
        logger.exception("Message d'accueil du ticket non envoyé")

    logger.info("Ticket ouvert par %s (salon %s)", auteur.id, salon.id)
    await interaction.followup.send(
        f"✅ Ticket ouvert : {salon.mention}", ephemeral=True
    )


async def _supprimer_categorie_si_vide(guilde, categorie, salon_id) -> None:
    """Supprime `🎫 Tickets` quand plus aucun ticket n'y vit.

    On ne touche JAMAIS à une autre catégorie : supprimer celle de
    `suggestions/retours` emporterait les salons qu'elle contient et
    changerait leur visibilité — un dégât bien plus large qu'un ticket
    mal fermé.
    """
    if categorie is None or getattr(categorie, "name", "") != NOM_CATEGORIE:
        return
    restants = [
        salon
        for salon in (getattr(guilde, "text_channels", None) or [])
        if getattr(salon, "category_id", None) == getattr(categorie, "id", None)
        and getattr(salon, "id", None) != salon_id
    ]
    if restants:
        logger.info(
            "Catégorie de tickets conservée : %d ticket(s) encore ouvert(s)",
            len(restants),
        )
        return
    try:
        await categorie.delete(reason="Plus aucun ticket ouvert")
        logger.info("Catégorie de tickets supprimée (plus aucun ticket)")
    except Exception:
        logger.warning("Catégorie de tickets non supprimée", exc_info=True)


async def fermer_ticket(interaction) -> None:
    """Supprime le ticket, et sa catégorie s'il n'en reste aucun.

    Décision du 07/11 : la clôture nettoie au lieu d'archiver. La réponse
    éphémère part AVANT la suppression — une fois le salon effacé, il n'y
    a plus de contexte pour répondre proprement.
    """
    if not _est_admin(interaction.user):
        await interaction.followup.send(
            "❌ Seule l'équipe peut fermer un ticket.", ephemeral=True
        )
        return

    salon = getattr(interaction, "channel", None)
    if salon is None:
        await interaction.followup.send(
            "❌ Salon du ticket introuvable.", ephemeral=True
        )
        return

    guilde = getattr(interaction, "guild", None)
    categorie = getattr(salon, "category", None)
    identifiant = getattr(salon, "id", "?")
    nom = getattr(salon, "name", "?")

    try:
        await interaction.followup.send(
            "✅ Ticket fermé — le salon est supprimé.", ephemeral=True
        )
    except Exception:
        logger.debug("Réponse de fermeture non envoyée", exc_info=True)

    try:
        await salon.delete(reason="Ticket fermé par un admin")
    except discord.Forbidden:
        logger.warning("Suppression du ticket refusée (permissions)")
        return
    except Exception:
        logger.exception("Suppression du ticket impossible")
        return

    logger.info("Ticket %s (%s) fermé par %s", identifiant, nom, interaction.user.id)
    await _supprimer_categorie_si_vide(guilde, categorie, identifiant)


class BoutonOuvrir(BoutonPersistant):
    """Bouton unique du panneau de #suggestions-retours."""

    def __init__(self):
        super().__init__(
            label="🎫 Ouvrir un ticket",
            custom_id=BOUTON_OUVRIR,
            style=discord.ButtonStyle.primary,
        )

    async def callback(self, interaction: discord.Interaction):
        logger.info(
            "Clic ticket : ouverture (utilisateur %s)",
            getattr(interaction.user, "id", "?"),
        )
        # ACK immédiat : Discord expire une interaction sans réponse en 3 s,
        # et `create_text_channel` peut dépasser ce délai.
        await interaction.response.defer(ephemeral=True)
        await ouvrir_ticket(interaction)


class BoutonFermer(BoutonPersistant):
    """Bouton présent dans CHAQUE ticket."""

    def __init__(self):
        super().__init__(
            label="🔒 Fermer",
            custom_id=BOUTON_FERMER,
            style=discord.ButtonStyle.secondary,
        )

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        await fermer_ticket(interaction)


class PanneauTickets(discord.ui.View):
    """Vue PERSISTANTE : le bouton survit aux redémarrages."""

    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(BoutonOuvrir())


class VueTicket(discord.ui.View):
    """Vue PERSISTANTE des salons de ticket (bouton de clôture)."""

    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(BoutonFermer())


async def installer(client: discord.Client) -> None:
    """Publie le panneau de tickets, une seule fois par version.

    Même logique que le panneau d'abonnements : on ne reposte que si la
    version ou le salon a changé. Jamais bloquant.
    """
    identifiant = int(getattr(config, "PUBLIC_GUILD_ID", 0) or 0)
    salon_id = int(getattr(config, "SALON_SUGGESTIONS", 0) or 0)
    if not identifiant or not salon_id:
        return
    guilde = client.get_guild(identifiant)
    if guilde is None:
        return
    salon = salon_textuel(guilde, salon_id)
    if salon is None:
        logger.error(
            "Panneau de tickets non publié : DISCORD_SALON_SUGGESTIONS=%s "
            "n'est pas un salon textuel (catégorie ? identifiant faux ?)",
            salon_id,
        )
        return

    etat = db.charger_state(ETAT_PANNEAU) or {}
    donnees = etat.get("donnees_etat") or {}
    if (
        donnees.get("message_id")
        and donnees.get("version") == VERSION_PANNEAU
        and str(donnees.get("salon_id")) == str(salon.id)
    ):
        # Le panneau existe déjà : on met le TEXTE à jour sur place, sans
        # le supprimer ni le reposter (les boutons restent identiques).
        try:
            message = await salon.fetch_message(int(donnees["message_id"]))
            if message.content != TEXTE_PANNEAU:
                await message.edit(content=TEXTE_PANNEAU)
                logger.info(
                    "✅ Panneau de tickets mis à jour dans #%s", salon.name
                )
        except Exception:
            logger.debug(
                "Panneau de tickets non mis à jour", exc_info=True
            )
        return

    ancien = donnees.get("message_id")
    if ancien:
        try:
            await salon.get_partial_message(int(ancien)).delete()
        except Exception:
            logger.debug("Ancien panneau de tickets non supprimé", exc_info=True)

    message = await salon.send(
        content=TEXTE_PANNEAU,
        view=PanneauTickets(),
    )
    db.sauvegarder_state(
        module=ETAT_PANNEAU,
        dernier_id_traite=str(message.id),
        donnees_etat={
            "message_id": str(message.id),
            "salon_id": str(salon.id),
            "version": VERSION_PANNEAU,
        },
    )
    logger.info("✅ Panneau de tickets publié dans #%s", salon.name)
