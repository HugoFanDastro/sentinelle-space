"""
🎭 Rôles et abonnements du serveur communautaire (05/11/2026)

Décision du 05/11 : « un rôle par salon + un rôle alertes », le bot crée les
rôles lui-même, et les membres s'abonnent avec des BOUTONS (aucun intent de
réaction, aucune lecture de messages).

Depuis le 15/11/2026, l'accueil est NATIF : Discord porte le screening des
membres (acceptation obligatoire des règles) et l'onboarding (choix des
rôles). `installer_natif` crée seulement les rôles d'abonnement et mémorise
leurs IDs : il ne republie plus automatiquement les panneaux provisoires.

Le panneau d'abonnements a été restauré dans #roles le 15/11/2026 (demande de
l'utilisateur), en même temps que le panneau de RÈGLES historique dans
#rules : `PanneauAbonnements` et `PanneauRegles` sont donc ré-enregistrés
dans la gateway. Sans cela, les boutons restaurés seraient morts.

Même jour, second arbitrage : cosmos violent, exoplanètes, aurores et
géocroiseurs sont regroupés dans UN salon `detections` (éruptions incluses) ;
les grosses tempêtes géomagnétiques vont dans `alertes`. Le salon `transits`
disparaît aussi : seuls Mercure et Vénus sont relayés (dans `alertes`), les
passages ISS/Tiangong sont ignorés. Il n'y a donc plus que 9 rôles
d'abonnement (+ Admin), et les anciens rôles ne sont plus créés.

Le bot doit avoir la permission **Gérer les rôles** et son rôle doit être
placé AU-DESSUS des rôles qu'il crée — sinon Discord renvoie 403.
"""

import logging
import re

import discord

from sentinelle.core import database as db
from sentinelle.core.boutons_persistants import BoutonPersistant
from sentinelle.core.config import config
from sentinelle.core.niveaux import CATEGORIES_NIVEAUX, SEUILS_ROLES

logger = logging.getLogger(__name__)

ETAT_PANNEAU = "panneau_abonnements"
#: State des IDs de rôles (nom → id). Un message public a besoin de
#: `<@&id>` pour pinger les abonnés : le nom du rôle ne suffit pas.
ETAT_ROLES = "roles_publics"

#: Catégorie BDD → nom du rôle Discord. `detections` couvre quatre
#: catégories sources (éruptions, géocroiseurs, exoplanètes, cosmos
#: violent) : c'est le seul bouton qui les active.
ROLES_SALONS = {
    "lancements": "🔔 Lancements",
    "eclipses": "🌑 Éclipses",
    "meteores": "🌠 Météores",
    "cometes": "☄️ Comètes",
    "missions": "🚀 Missions",
    "anecdotes": "📖 Anecdotes",
    "recap": "📅 Recaps",
    "alertes": "🚨 Alertes",
    "detections": "📡 Détections",
}

#: Rôle ADMINISTRATEUR, réservé au propriétaire (demande 05/11) : c'est lui
#: qui donne accès aux salons de logs. Il n'est PAS un bouton d'abonnement —
#: on se l'attribue à la main une seule fois, dans les paramètres du serveur.
ROLE_ADMIN = "👑 Admin"

#: Ancien rôle d'ACCÈS (dispositif provisoire 06/11). Depuis le 15/11,
#: le screening natif bloque les actions et `@everyone` voit les salons
#: publics : ce rôle n'est plus REQUIS ni créé sur un nouveau serveur. Le
#: bouton historique restauré dans #rules peut encore l'attribuer comme
#: trace d'acceptation ; il peut aussi subsister sur un serveur installé.
ROLE_MEMBRE = "✅ Membre"

#: Ancien rôle d'ACCEPTATION des règles (dispositif provisoire 05/11).
#: Discord avait retiré l'écran natif du client, mais l'API Membership
#: Screening fonctionne de nouveau (vérifié le 15/11/2026 : PATCH 200 +
#: feature MEMBER_VERIFICATION_GATE_ENABLED). Le rôle n'est donc plus créé
#: ni requis ; il peut subsister comme trace historique, et le bouton de
#: règles restauré le 15/11/2026 continue de l'attribuer à qui clique.
ROLE_REGLES = "📜 Règles acceptées"

#: Huit rôles automatiques majeurs (décision 15/11, refonte du 16/11) :
#: ce sont des CATÉGORIES génériques et visuelles, pas des grades. Les 30
#: grades restent des objets particuliers dans /profil. Le nom et la couleur
#: sont dérivés de `niveaux.CATEGORIES_NIVEAUX` : une seule source de vérité.
ROLE_CATEGORIES = {
    "Lunes": ("🌙", 0xC0C0C0),             # argent lunaire
    "Comètes": ("☄️", 0x00E5FF),           # glace bleue
    "Planètes": ("🪐", 0x3498DB),          # bleu orbital
    "Étoiles": ("🌟", 0xF1C40F),           # or stellaire
    "Objets compacts": ("💫", 0x9B59B6),   # violet extrême
    "Trous noirs": ("🕳️", 0x6C3483),       # abîme pourpre
    "Galaxies": ("🌌", 0xE91E63),          # rose cosmique
    "Structures cosmiques": ("🌐", 0x1ABC9C),  # turquoise du Grand Mur
}

ROLES_NIVEAUX = {
    seuil: f"{ROLE_CATEGORIES[categorie][0]} {categorie.upper()}"
    for seuil, categorie in zip(SEUILS_ROLES, CATEGORIES_NIVEAUX)
}

#: Retrouver le palier d'un rôle (pour les retirer lors d'une montée).
NIVEAU_PAR_ROLE = {nom: seuil for seuil, nom in ROLES_NIVEAUX.items()}

#: Couleurs des rôles de niveau, du plus discret au plus prestigieux.
COULEURS_NIVEAUX = {
    seuil: ROLE_CATEGORIES[categorie][1]
    for seuil, categorie in zip(SEUILS_ROLES, CATEGORIES_NIVEAUX)
}

#: Anciens rôles de la génération « un rôle = un objet » (15/11/2026).
#: Ils restent reconnus UNIQUEMENT pour la migration : les renommer sur
#: place conserve les IDs et les attributions des membres.
ANCIENS_ROLES_NIVEAUX = (
    "🏅 Lune",
    "🏅 Mercure",
    "🏅 Terre",
    "🏅 Saturne",
    "🏅 Sirius",
    "🏅 Amas globulaire",
    "🏅 Superamas",
    "🏅 Univers observable",
)

#: Anciens paliers dans le même ordre, pour les rôles `Niv. N` historiques.
ANCIENS_SEUILS_NIVEAUX = (1, 2, 5, 8, 12, 20, 25, 30)

#: Tous les rôles HISTORIQUES (9 abonnements + Membre + Admin + Règles
#: + 8 paliers = 20). Le parcours natif en crée 18 : il exclut Membre et
#: Règles via `inclure_provisoires=False`.
TOUS_LES_ROLES = (
    list(ROLES_SALONS.values())
    + [ROLE_MEMBRE, ROLE_ADMIN, ROLE_REGLES]
    + list(ROLES_NIVEAUX.values())
)

#: custom_id du bouton « tout » — un seul clic pour suivre les 9 salons.
BOUTON_TOUT = "abo:tout"

#: custom_id du bouton d'acceptation des règles — la clé de tout le reste.
BOUTON_REGLES = "abo:regles"

#: Version du panneau d'abonnement. À INCRÉMENTER dès qu'un bouton est
#: ajouté ou modifié : Discord ne met JAMAIS à jour les composants d'un
#: message déjà posté, donc `installer` doit reposter un panneau neuf.
#: v1 = les 9 boutons de salons ; v2 = + le bouton « ✨ Tout » ;
#: v3 = republication forcée du 05/11 : le message de #roles datait d'avant
#: l'avatar du bot, et il fallait un message neuf pour vérifier le routage
#: des interactions (chaque clic est désormais tracé).
#: v4 = texte recentré sur l'action : le commentaire du bouton « ✨ Tout »
#: est retiré à la demande de l'utilisateur (05/11).
#: v5 = acceptation des règles dans le panneau (05/11) : l'écran natif de
#: Discord n'existe plus, donc le bouton « 📜 J'accepte les règles » devient
#: le SEUL chemin vers `✅ Membre`, et le texte explique les deux étapes.
#: v6 = `✅ Membre` vient de l'acceptation SEULE (06/11) : les thèmes ne
#: l'accordent ni ne le retirent plus, le texte du panneau est réécrit.
#: v7 = description du CONTENU de chaque rôle (07/11, demande utilisateur :
#: « qu'on décrive mieux quel rôle permet de recevoir quoi ») — un arrivant
#: ne pouvait pas savoir ce que « 📡 Détections » ou « ✨ Anecdotes »
#: signifiaient avant de cliquer.
#: v8 = le rôle Anecdotes est décrit sans le mot « transmission cosmique »
#: (retour utilisateur du 07/11 : on parle d'ANECDOTE, c'est le mot compris).
#: v9 = cadence RÉELLE du serveur public (retour 07/11 : « c'est une fois par
#: semaine les deux ») — le panneau annonçait « chaque matin » et un récap
#: « quotidien », alors que `anecdotes_public` tourne le lundi 7h et que le
#: récap y est hebdomadaire. Un panneau qui promet du quotidien fait croire à
#: une panne dès le deuxième jour.
#: v10 = l'étape 1 ne détaille plus ce que l'acceptation débloque (retour
#: utilisateur du 07/11 : pas de « tu deviens membre et tous les salons
#: s'ouvrent (sauf #logs) » dans le texte).
VERSION_PANNEAU = 12
#: v12 = texte resserré (demande 07/11) : plus de « le bouton se trouve dans
#: ce salon » à l'étape 1, ni de rappel de lecture seule en fin de panneau.
#: v11 = le bouton « 📜 J'accepte les règles » quitte #roles pour un panneau
#: dédié dans **#rules** (demande 07/11), et les thèmes refusent désormais un
#: non-membre : on ne règle pas ses notifications avant d'avoir accepté.

#: Panneau d'acceptation publié dans `#rules` — état et version SÉPARÉS :
#: il vit dans un autre salon et se republie indépendamment de #roles.
ETAT_PANNEAU_REGLES = "panneau_regles"
#: v1 = création (07/11) ; v2 = texte réduit à la consigne seule, sans le
#: paragraphe « le bouton ajoute Membre… » (demande utilisateur du 07/11).
VERSION_PANNEAU_REGLES = 2


#: Refus opposé à un arrivant qui clique un thème avant d'accepter les règles.
TEXTE_PAS_MEMBRE = (
    "📜 Accepte d'abord les règles : lis **#rules** et clique sur "
    "« 📜 J'accepte les règles ». Les thèmes s'ouvrent juste après."
)


def _est_membre(interaction) -> bool:
    """Vrai si la personne a accepté les règles.

    Deux traces sont valides depuis l'accueil natif du 15/11/2026 :
      - le rôle `✅ Membre` (bouton historique de #rules) ;
      - `member.pending is False`, qui signifie que Discord a validé le
        Membership Screening. Le rôle n'est alors pas forcément attribué.
    Si l'attribut `pending` manque (fakes/tests), on reste strict : le rôle
    est obligatoire. Un `pending=True` n'est jamais accepté.
    """
    membre = discord.utils.get(interaction.guild.roles, name=ROLE_MEMBRE)
    if membre is not None and membre in getattr(interaction.user, "roles", []):
        return True
    return getattr(interaction.user, "pending", True) is False


async def attribuer_role_membre(membre) -> bool:
    """Ajoute `✅ Membre` à un membre dont le screening est validé.

    Depuis le 15/11/2026, Discord valide les règles sans attribuer de rôle :
    un membre `pending=False` peut donc n'avoir AUCUN rôle. Les salons
    `#sondages` et le vocal sont réservés à `✅ Membre` (17/11/2026) ; sans
    cette synchronisation, un membre ayant accepté les règles ne verrait
    pas ces salons. Idempotent, jamais bloquant.
    """
    if getattr(membre, "bot", False):
        return False
    if getattr(membre, "pending", None) is not False:
        return False
    guilde = getattr(membre, "guild", None)
    role = discord.utils.get(
        getattr(guilde, "roles", []) or [], name=ROLE_MEMBRE
    ) if guilde is not None else None
    if role is None:
        return False
    if role in (getattr(membre, "roles", []) or []):
        return True
    try:
        await membre.add_roles(
            role,
            reason="Sentinelle Spatiale — accès après acceptation des règles",
        )
    except discord.Forbidden:
        logger.warning(
            "Rôle « %s » non attribué à %s (permissions/position)",
            ROLE_MEMBRE, getattr(membre, "id", "?"),
        )
        return False
    except Exception:
        logger.exception(
            "Attribution de « %s » impossible à %s",
            ROLE_MEMBRE, getattr(membre, "id", "?"),
        )
        return False
    logger.info("✅ Membre validé : « %s » attribué à %s", ROLE_MEMBRE, getattr(membre, "id", "?"))
    return True


async def synchroniser_membres_acceptes(guilde) -> int:
    """Rattrape les membres déjà validés qui n'ont pas `✅ Membre`.

    Le screening natif de Discord ne crée pas de rôle : au 17/11/2026,
    seuls 4 membres sur 10 le portaient. Cette synchronisation est appelée
    au boot (et le passage `pending=True → False` est traité par
    `on_member_update`). Retourne le nombre de rôles réellement ajoutés.
    """
    role = discord.utils.get(
        getattr(guilde, "roles", []) or [], name=ROLE_MEMBRE
    )
    if role is None:
        logger.warning(
            "Synchronisation des membres : rôle « %s » absent", ROLE_MEMBRE
        )
        return 0
    membres = list(getattr(guilde, "members", []) or [])
    if not membres:
        logger.info(
            "Synchronisation des membres : aucun membre en cache "
            "(intent SERVER MEMBERS absent ?)"
        )
        return 0
    ajoutes = 0
    for membre in membres:
        if role in (getattr(membre, "roles", []) or []):
            continue
        if await attribuer_role_membre(membre):
            ajoutes += 1
    if ajoutes:
        logger.info(
            "✅ %d membre(s) validé(s) par le screening ont reçu « %s »",
            ajoutes, ROLE_MEMBRE,
        )
    return ajoutes


def _roles_sans_everyone(membre, guilde) -> list:
    """Rôles d'un membre, `@everyone` exclu (l'API le refuse dans un PATCH)."""
    defaut = getattr(guilde, "default_role", None)
    return [r for r in getattr(membre, "roles", []) if r is not defaut]


def _cle_role(role):
    """Clé de comparaison : l'id Discord, ou le nom pour les fakes de test."""
    identifiant = getattr(role, "id", None)
    return identifiant if identifiant is not None else getattr(role, "name", str(role))


def role_pour_niveau(niveau: int) -> str:
    """Nom du rôle du dernier palier atteint (niveau 1 inclus)."""
    niveau = max(1, int(niveau or 1))
    seuil = max(seuil for seuil in ROLES_NIVEAUX if seuil <= niveau)
    return ROLES_NIVEAUX[seuil]


def _index_ancien_role(nom: str) -> int | None:
    """Index de l'ancien rôle dans la migration, ou None.

    Deux générations sont reconnues : les rôles `🏅 <objet>` du 15/11 et
    les très anciens `🏅 Niv. N · …`. Les seuils ne sont pas réutilisés
    tels quels : les catégories ont leurs propres paliers.
    """
    if nom in ANCIENS_ROLES_NIVEAUX:
        return ANCIENS_ROLES_NIVEAUX.index(nom)
    correspondance = re.match(r"^🏅 Niv\. (\d+) · ", nom)
    if not correspondance:
        return None
    try:
        return ANCIENS_SEUILS_NIVEAUX.index(int(correspondance.group(1)))
    except ValueError:
        return None


async def renommer_roles_niveaux(guilde) -> int:
    """Renomme SUR PLACE les anciens rôles vers les 8 catégories.

    Refonte du 16/11 : un rôle n'est plus un objet mais une catégorie
    (`🌙 LUNES`, `☄️ COMÈTES`, …). Les rôles de la génération précédente
    sont renommés dans l'ordre des paliers, sans supprimer ni recréer :
    `role.edit` conserve l'ID, les permissions et les attributions. La
    resynchronisation des membres est faite séparément pour corriger un
    éventuel décalage de catégorie.
    """
    renommes = 0
    noms_presents = {
        str(getattr(role, "name", "") or "")
        for role in (getattr(guilde, "roles", []) or [])
    }
    ordre_nouveaux = list(ROLES_NIVEAUX.values())
    for role in list(getattr(guilde, "roles", []) or []):
        nom_actuel = str(getattr(role, "name", "") or "")
        index = _index_ancien_role(nom_actuel)
        if index is None or index >= len(ordre_nouveaux):
            continue
        cible = ordre_nouveaux[index]
        if nom_actuel == cible:
            continue
        if cible in noms_presents:
            logger.warning(
                "Renommage de « %s » ignoré : le rôle « %s » existe déjà",
                nom_actuel, cible,
            )
            continue
        seuil = list(ROLES_NIVEAUX)[index]
        try:
            await role.edit(
                name=cible,
                colour=discord.Colour(COULEURS_NIVEAUX[seuil]),
                reason="Sentinelle Spatiale — rôles de catégories célestes",
            )
            renommes += 1
            noms_presents.discard(nom_actuel)
            noms_presents.add(cible)
            logger.info("Rôle de niveau renommé : « %s » → « %s »", nom_actuel, cible)
        except discord.Forbidden:
            logger.warning(
                "Renommage du rôle « %s » refusé (permissions/position)",
                nom_actuel,
            )
        except Exception:
            logger.exception("Renommage du rôle « %s » impossible", nom_actuel)
    return renommes


def _niveau_du_role(role) -> int | None:
    """Palier d'un rôle de niveau, y compris un ancien titre non renommé.

    Si le renommage d'un rôle a échoué (permissions), il ne faut PAS que
    l'ancien rôle reste collé au membre en plus du nouveau : on le
    reconnaît par son ancien nom ou par son préfixe stable `🏅 Niv. N ·`.
    """
    nom = str(getattr(role, "name", "") or "")
    if nom in NIVEAU_PAR_ROLE:
        return NIVEAU_PAR_ROLE[nom]
    index = _index_ancien_role(nom)
    if index is not None:
        return ANCIENS_SEUILS_NIVEAUX[index]
    return None


async def attribuer_role_niveau(membre, guilde, niveau: int) -> tuple[str | None, bool]:
    """Ajoute le rôle du palier courant et retire les paliers précédents.

    Un seul PATCH de rôles (`member.edit`) : on conserve tous les autres
    rôles (Membre, abonnements, Admin) et on ne touche qu'aux rôles de
    niveau. Non bloquant : une erreur de permission est retournée à
    l'appelant, jamais levée.
    """
    nom = role_pour_niveau(niveau)
    role = discord.utils.get(guilde.roles, name=nom)
    if role is None:
        logger.warning("Rôle de niveau introuvable : « %s »", nom)
        return nom, False

    actuels = _roles_sans_everyone(membre, guilde)

    # Un membre ne porte qu'UN rôle de niveau : les anciens paliers sont
    # remplacés. Les autres rôles sont réécrits à l'identique.
    cibles = [r for r in actuels if _niveau_du_role(r) is None]
    cibles.append(role)
    if {_cle_role(r) for r in cibles} == {_cle_role(r) for r in actuels}:
        return nom, True
    try:
        await membre.edit(roles=cibles)
    except discord.Forbidden:
        logger.warning(
            "Attribution du rôle « %s » refusée (permissions/position)", nom
        )
        return nom, False
    except discord.HTTPException:
        logger.exception("Échec Discord en attribuant le rôle « %s »", nom)
        return nom, False
    except Exception:
        logger.exception("Attribution du rôle « %s » impossible", nom)
        return nom, False
    logger.info("Rôle de niveau « %s » attribué à %s", nom, getattr(membre, "id", "?"))
    return nom, True


async def _ecrire_roles(interaction, cibles) -> None:
    """Applique la liste COMPLÈTE des rôles en UNE seule requête Discord.

    Retour utilisateur du 07/11 : « le bouton Tout se clique facilement et
    rapidement, mais après le bot envoie sa confirmation LONGTEMPS après, et
    ce temps n'est pas constant ». Cause : `add_roles(*9)` /
    `remove_roles(*9)` font NEUF requêtes successives sur la même route
    (`/guilds/{g}/members/{u}/roles`), chacune soumise au seau de rate limit
    du serveur — d'où 1 s ou 8 s selon la fenêtre. Un seul PATCH
    (`member.edit(roles=...)`) rend le délai stable et minimal.
    """
    actuels = _roles_sans_everyone(interaction.user, interaction.guild)
    if {_cle_role(r) for r in actuels} == {_cle_role(r) for r in cibles}:
        return
    await interaction.user.edit(roles=list(cibles))


class BoutonAbonnement(BoutonPersistant):
    """Un bouton = un rôle. Cliquer dessus l'ajoute ou le retire."""

    def __init__(self, categorie: str, label: str, row: int = 1):
        super().__init__(
            label=label,
            custom_id=f"abo:{categorie}",
            style=discord.ButtonStyle.secondary,
            row=row,
        )
        self.categorie = categorie

    async def callback(self, interaction: discord.Interaction):
        # Trace AVANT l'ACK : distingue « interaction jamais reçue » de
        # « callback en échec » dans journalctl (diagnostic 05/11).
        logger.info(
            "Clic abonnement : %s (utilisateur %s)",
            self.categorie,
            getattr(interaction.user, "id", "?"),
        )
        # ACK IMMÉDIAT : Discord expire une interaction sans réponse en 3 s.
        # Bug réel du 05/11 : « L'application n'a pas répondu à temps » sur
        # chaque clic, car `add_roles` passait AVANT l'ACK — et une erreur
        # de permission laissait l'interaction sans aucune réponse.
        await interaction.response.defer(ephemeral=True)
        # Demande 07/11 : un arrivant ne règle pas ses thèmes avant d'avoir
        # accepté les règles — sinon #roles sert de porte dérobée.
        if not _est_membre(interaction):
            logger.info(
                "Abonnement refusé (règles non acceptées) : %s (utilisateur %s)",
                self.categorie,
                getattr(interaction.user, "id", "?"),
            )
            await interaction.followup.send(TEXTE_PAS_MEMBRE, ephemeral=True)
            return
        nom = ROLES_SALONS[self.categorie]
        role = discord.utils.get(interaction.guild.roles, name=nom)
        if role is None:
            await interaction.followup.send(
                "❌ Rôle indisponible pour le moment. Réessaie dans un instant.",
                ephemeral=True,
            )
            return
        # Arbitrage du 06/11 : `✅ Membre` ne dépend QUE de l'acceptation des
        # règles. Ce bouton ne doit donc jamais y toucher — ni pour l'ajouter
        # (un thème sans règles n'ouvre rien), ni pour le retirer (retirer son
        # dernier thème ne referme plus les salons).
        try:
            if role in interaction.user.roles:
                await interaction.user.remove_roles(role)
                texte = f"🔕 Abonnement retiré : {nom}"
            else:
                await interaction.user.add_roles(role)
                texte = f"🔔 Abonnement ajouté : {nom}"
        except discord.Forbidden:
            logger.warning("Gestion du rôle « %s » refusée (permissions/position)", nom)
            await interaction.followup.send(
                "❌ Je ne peux pas mettre à jour tes rôles pour le moment. "
                "Réessaie dans un instant.",
                ephemeral=True,
            )
            return
        except discord.HTTPException:
            logger.exception("Échec Discord en gérant le rôle « %s »", nom)
            await interaction.followup.send(
                "❌ Discord a refusé l'opération, réessaie dans un instant.", ephemeral=True
            )
            return
        await interaction.followup.send(texte, ephemeral=True)


class BoutonTout(BoutonPersistant):
    """Un seul clic pour s'abonner à TOUS les salons — ou tout retirer.

    Demande 05/11 : « un bouton pour s'abonner à tout d'un coup ». Le rôle
    `👑 Admin` n'est JAMAIS touché : il n'est pas un abonnement.
    """

    def __init__(self):
        super().__init__(
            label="✨ Tout",
            custom_id=BOUTON_TOUT,
            style=discord.ButtonStyle.primary,
            row=0,
        )

    async def callback(self, interaction: discord.Interaction):
        logger.info(
            "Clic abonnement : TOUT (utilisateur %s)",
            getattr(interaction.user, "id", "?"),
        )
        # ACK immédiat — cf. BoutonAbonnement : sans defer, l'interaction
        # expirait avant la fin de `add_roles` (bug du 05/11).
        await interaction.response.defer(ephemeral=True)
        if not _est_membre(interaction):
            logger.info(
                "Abonnement « tout » refusé (règles non acceptées, utilisateur %s)",
                getattr(interaction.user, "id", "?"),
            )
            await interaction.followup.send(TEXTE_PAS_MEMBRE, ephemeral=True)
            return
        roles = []
        for nom in ROLES_SALONS.values():
            role = discord.utils.get(interaction.guild.roles, name=nom)
            if role is not None:
                roles.append(role)
        if not roles:
            await interaction.followup.send(
                "❌ Les rôles sont indisponibles pour le moment. "
                "Réessaie dans un instant.",
                ephemeral=True,
            )
            return

        # `✅ Membre` n'est pas un abonnement : il reste attaché à
        # l'acceptation des règles (arbitrage du 06/11), donc ce bouton
        # ne le touche jamais.
        # UN SEUL PATCH (07/11) : neuf `add_roles` successifs passaient neuf
        # fois dans le seau de rate limit de la route des rôles de membre —
        # d'où une confirmation parfois immédiate, parfois huit secondes
        # plus tard (retour utilisateur du 07/11, mesuré en prod).
        actuels = _roles_sans_everyone(interaction.user, interaction.guild)
        manquants = [r for r in roles if r not in actuels]
        try:
            if not manquants:
                cibles = [r for r in actuels if r not in roles]
                texte = "🔕 Tous les abonnements retirés"
            else:
                cibles = actuels + manquants
                texte = f"🔔 Abonné à tout — {len(manquants)} rôle(s) ajouté(s)"
            await _ecrire_roles(interaction, cibles)
        except discord.Forbidden:
            logger.warning("Abonnement global refusé (permissions/position)")
            await interaction.followup.send(
                "❌ Je ne peux pas mettre à jour tes rôles pour le moment. "
                "Réessaie dans un instant.",
                ephemeral=True,
            )
            return
        except discord.HTTPException:
            logger.exception("Échec Discord en gérant les rôles")
            await interaction.followup.send(
                "❌ Discord a refusé l'opération, réessaie dans un instant.", ephemeral=True
            )
            return
        await interaction.followup.send(texte, ephemeral=True)


class BoutonRegles(BoutonPersistant):
    """Acceptation des règles — voie HISTORIQUE restaurée dans #rules.

    Créé le 05/11/2026 après constat en réel : la page « Protection contre les
    MP et les spams » ne propose plus « Les membres doivent accepter les règles »
    (l'écran natif a été retiré du client). Sans ce bouton, l'acceptation des
    règles n'était plus qu'une phrase dans #rules, sans aucune conséquence.

    Depuis le 15/11/2026, le screening natif est la voie principale ; ce
    bouton a été restauré avec son message à la demande de l'utilisateur et
    reste fonctionnel en secours. Il n'est plus « le seul chemin ».
    """

    def __init__(self):
        super().__init__(
            label="📜 J'accepte les règles",
            custom_id=BOUTON_REGLES,
            style=discord.ButtonStyle.success,
            row=0,
        )

    async def callback(self, interaction: discord.Interaction):
        logger.info(
            "Clic acceptation des règles (utilisateur %s)",
            getattr(interaction.user, "id", "?"),
        )
        # ACK immédiat : cf. BoutonAbonnement (expiration à 3 s du 05/11).
        await interaction.response.defer(ephemeral=True)
        regles = discord.utils.get(interaction.guild.roles, name=ROLE_REGLES)
        membre = discord.utils.get(interaction.guild.roles, name=ROLE_MEMBRE)
        if regles is None:
            await interaction.followup.send(
                "❌ Rôle indisponible pour le moment. Réessaie dans un instant.",
                ephemeral=True,
            )
            return
        try:
            if regles not in interaction.user.roles:
                await interaction.user.add_roles(regles)
            # L'ACCÈS vient de l'acceptation seule (arbitrage du 06/11 :
            # « membre = qui a coché les règles ») — aucun thème requis.
            if membre is not None and membre not in interaction.user.roles:
                await interaction.user.add_roles(membre)
        except discord.Forbidden:
            logger.warning("Acceptation des règles refusée (permissions/position)")
            await interaction.followup.send(
                "❌ Je ne peux pas mettre à jour tes rôles pour le moment. "
                "Réessaie dans un instant.",
                ephemeral=True,
            )
            return
        except discord.HTTPException:
            logger.exception("Échec Discord en enregistrant l'acceptation des règles")
            await interaction.followup.send(
                "❌ Discord a refusé l'opération, réessaie dans un instant.", ephemeral=True
            )
            return
        texte = (
            "✅ Règles acceptées — tu es membre et tu vois maintenant tous "
            "les salons. Choisis tes thèmes dans **#roles** pour être notifié."
        )
        await interaction.followup.send(texte, ephemeral=True)


class PanneauAbonnements(discord.ui.View):
    """Vue PERSISTANTE (timeout=None) des thèmes, publiée dans #roles.

    Depuis le 07/11, l'acceptation des règles a SON panneau dans `#rules` :
    les thèmes ne cohabitent plus avec le bouton d'entrée, et chaque clic
    vérifie `✅ Membre` (un arrivant ne choisit pas ses notifications avant
    d'avoir accepté).
    """

    def __init__(self):
        super().__init__(timeout=None)
        # Rang 0 : « tout suivre » + les 4 premiers thèmes ; rang 1 : le reste.
        self.add_item(BoutonTout())
        for i, (categorie, nom) in enumerate(ROLES_SALONS.items()):
            self.add_item(BoutonAbonnement(categorie, nom, row=0 if i < 4 else 1))


class PanneauRegles(discord.ui.View):
    """Vue PERSISTANTE du panneau d'acceptation, publié dans `#rules`."""

    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(BoutonRegles())


async def creer_roles_publics(
    guilde: discord.Guild, inclure_provisoires: bool = True
) -> int:
    """Crée les rôles manquants. Retourne le nombre de créations.

    `inclure_provisoires=False` est utilisé par le parcours d'accueil NATIF
    (15/11/2026) : `✅ Membre` et `📜 Règles acceptées` ne sont plus créés,
    car Discord impose désormais l'acceptation des règles lui-même. Le
    paramètre reste à True par défaut pour le chemin historique et ses
    tests ; les rôles déjà présents sur le serveur ne sont jamais supprimés.
    """
    # D'abord renommer les rôles existants (aucun membre ne perd son rôle),
    # puis créer uniquement les paliers nouveaux (25, 30).
    await renommer_roles_niveaux(guilde)
    existants = {role.name for role in guilde.roles}
    crees = 0
    provisoires = {ROLE_MEMBRE, ROLE_REGLES}
    noms = [
        nom for nom in TOUS_LES_ROLES
        if inclure_provisoires or nom not in provisoires
    ]
    for nom in noms:
        if nom in existants:
            continue
        options = {
            "name": nom,
            # Mentionnable = le webhook public peut pinger les abonnés.
            # Un rôle non mentionnable n'est JAMAIS pingé, même avec
            # `allowed_mentions` (test réel du 05/11 : `mentions: []`).
            # `👑 Admin` et les rôles de niveau ne sont pas des abonnements.
            "mentionable": (
                nom not in (ROLE_ADMIN, ROLE_MEMBRE, ROLE_REGLES)
                and nom not in NIVEAU_PAR_ROLE
            ),
            "reason": "Sentinelle Spatiale — rôles du serveur public",
        }
        if nom == ROLE_ADMIN:
            # Hissé en haut de la liste et en or : c'est le rôle du
            # propriétaire, celui qui doit voir les salons de logs.
            options.update(hoist=True, colour=discord.Colour.gold())
        elif nom == ROLE_MEMBRE:
            # Vert, discret : c'est la clé d'accès aux salons, pas un thème.
            options.update(colour=discord.Colour.green())
        elif nom == ROLE_REGLES:
            # Bleu : trace d'acceptation, jamais pingée, jamais un thème.
            options.update(colour=discord.Colour.blurple())
        elif nom in NIVEAU_PAR_ROLE:
            # Les paliers sont purement cosmétiques : une couleur par
            # niveau, aucun ping possible, aucune permission supplémentaire.
            options.update(
                colour=discord.Colour(COULEURS_NIVEAUX[NIVEAU_PAR_ROLE[nom]])
            )
        try:
            await guilde.create_role(**options)
            crees += 1
        except discord.Forbidden:
            logger.error(
                "Création du rôle « %s » refusée : permission Gérer les rôles "
                "manquante, ou rôle du bot trop bas dans la hiérarchie", nom,
            )
        except Exception:
            logger.exception("Création du rôle « %s » impossible", nom)
    # Les rôles créés AVANT le 05/11 étaient non mentionnables : un webhook
    # ne peut alors pas les pinger (test réel : `mentions: []`). On les
    # rend mentionnables au boot, sans jamais toucher à Admin.
    for role in guilde.roles:
        if role.name not in ROLES_SALONS.values():
            continue
        if getattr(role, "mentionable", True):
            continue
        try:
            await role.edit(
                mentionable=True,
                reason="Sentinelle Spatiale — ping des abonnés publics",
            )
            logger.info("Rôle « %s » rendu mentionnable", role.name)
        except Exception:
            logger.warning("Rôle « %s » non rendu mentionnable", role.name)

    if crees:
        logger.info("✅ %d rôle(s) public(s) créé(s)", crees)
    return crees


def _memoriser_roles(guilde) -> None:
    """Garde les IDs des rôles d'abonnement en BDD (nom → id).

    Appelé à chaque boot, après la création des rôles manquants : sans ces
    IDs, aucun message public ne peut mentionner le rôle du salon, donc
    aucun abonné ne reçoit de notification.
    """
    ids = {
        role.name: str(role.id)
        for role in guilde.roles
        if role.name in ROLES_SALONS.values() or role.name == ROLE_MEMBRE
    }
    if not ids:
        return
    db.sauvegarder_state(
        module=ETAT_ROLES,
        dernier_id_traite=None,
        donnees_etat=ids,
    )
    logger.info("%d rôle(s) mémorisé(s)", len(ids))


def mention_role(salon: str) -> str | None:
    """Mention `<@&id>` du rôle d'abonnement d'un salon, ou None.

    `👑 Admin` n'est jamais mentionné : ce n'est pas un abonnement.
    """
    nom = ROLES_SALONS.get(salon)
    if not nom:
        return None
    etat = db.charger_state(ETAT_ROLES) or {}
    identifiant = (etat.get("donnees_etat") or {}).get(nom)
    return f"<@&{identifiant}>" if identifiant else None


async def installer_panneau_regles(client: discord.Client) -> None:
    """Publie le bouton d'acceptation dans `#rules`, une fois par version.

    Pourquoi un panneau séparé (07/11) : l'acceptation est la PREMIÈRE
    étape. La placer dans `#rules` met le bouton là où la personne lit ce
    qu'elle accepte, et laisse `#roles` aux seuls thèmes.
    """
    identifiant = int(getattr(config, "PUBLIC_GUILD_ID", 0) or 0)
    salon_id = int(getattr(config, "SALON_REGLES", 0) or 0)
    if not identifiant or not salon_id:
        logger.info("Panneau de règles non publié (DISCORD_SALON_REGLES absent)")
        return
    guilde = client.get_guild(identifiant)
    if guilde is None:
        return
    salon = guilde.get_channel(salon_id)
    if salon is None or not hasattr(salon, "send"):
        logger.warning("Salon des règles %s introuvable", salon_id)
        return

    etat = db.charger_state(ETAT_PANNEAU_REGLES) or {}
    donnees = etat.get("donnees_etat") or {}
    if (
        donnees.get("message_id")
        and donnees.get("version") == VERSION_PANNEAU_REGLES
        and str(donnees.get("salon_id") or "") == str(salon.id)
    ):
        return

    ancien = donnees.get("message_id")
    if ancien:
        ancien_salon = guilde.get_channel(int(donnees.get("salon_id") or 0)) or salon
        try:
            await ancien_salon.get_partial_message(int(ancien)).delete()
        except Exception:
            logger.debug(
                "Ancien panneau de règles %s non supprimé", ancien, exc_info=True
            )

    message = await salon.send(
        content="**Lis les règles ci-dessus, puis accepte-les.**",
        view=PanneauRegles(),
    )
    db.sauvegarder_state(
        module=ETAT_PANNEAU_REGLES,
        dernier_id_traite=str(message.id),
        donnees_etat={
            "message_id": str(message.id),
            "salon_id": str(salon.id),
            "version": VERSION_PANNEAU_REGLES,
        },
    )
    logger.info("✅ Panneau de règles publié dans #%s", getattr(salon, "name", salon_id))


async def installer_natif(client: discord.Client) -> None:
    """Parcours d'accueil NATIF : rôles d'abonnement seulement, zéro panneau.

    Depuis le 15/11/2026, Discord porte lui-même l'acceptation des règles
    (Membership Screening) et le choix des rôles (Onboarding). Le bot ne
    republie donc plus automatiquement les panneaux provisoires de
    #rules/#roles : il crée les rôles manquants et mémorise leurs IDs pour
    les mentions des messages publics. Le panneau de règles restauré
    manuellement le 15/11 n'est PAS reposté par cette fonction — il vit sa
    vie dans le salon et son bouton est routé par la gateway. Idempotent et
    jamais bloquant.
    """
    identifiant = int(getattr(config, "PUBLIC_GUILD_ID", 0) or 0)
    if not identifiant:
        return
    guilde = client.get_guild(identifiant)
    if guilde is None:
        logger.warning("Serveur public %s introuvable (bot invité ?)", identifiant)
        return

    await creer_roles_publics(guilde, inclure_provisoires=False)
    _memoriser_roles(guilde)
    # Le screening natif ne pose pas de rôle : on resynchronise les membres
    # déjà validés pour que les salons réservés s'ouvrent sans attendre.
    await synchroniser_membres_acceptes(guilde)
    logger.info(
        "✅ Accueil natif : rôles prêts, panneau d'abonnements provisoire désactivé"
    )


async def installer(client: discord.Client) -> None:
    """Ancien parcours provisoire : rôles + panneaux (conservé pour tests).

    Le runtime n'appelle PLUS cette fonction depuis le 15/11/2026 ; il
    utilise `installer_natif`. Elle reste disponible pour ne pas casser les
    outils/tests historiques, et parce que les messages déjà postés peuvent
    encore être inspectés.
    """
    identifiant = int(getattr(config, "PUBLIC_GUILD_ID", 0) or 0)
    if not identifiant:
        return
    guilde = client.get_guild(identifiant)
    if guilde is None:
        logger.warning("Serveur public %s introuvable (bot invité ?)", identifiant)
        return

    await creer_roles_publics(guilde)
    _memoriser_roles(guilde)

    # Panneau d'acceptation dans #rules : indépendant de celui des thèmes,
    # il doit partir même si `DISCORD_SALON_ABONNEMENTS` n'est pas réglé.
    await installer_panneau_regles(client)

    salon_id = int(getattr(config, "SALON_ABONNEMENTS", 0) or 0)
    if not salon_id:
        logger.info("Panneau d'abonnements non publié (DISCORD_SALON_ABONNEMENTS absent)")
        return

    salon = guilde.get_channel(salon_id)
    if salon is None:
        logger.warning("Salon d'abonnements %s introuvable", salon_id)
        return

    etat = db.charger_state(ETAT_PANNEAU) or {}
    donnees = etat.get("donnees_etat") or {}
    meme_salon = str(donnees.get("salon_id") or "") == str(salon.id)
    if (
        donnees.get("message_id")
        and donnees.get("version") == VERSION_PANNEAU
        and meme_salon
    ):
        return

    # Panneau d'une version antérieure, ou DÉPLACÉ DANS UN AUTRE SALON :
    # le supprimer (dans SON salon d'origine) avant de reposter. Discord
    # ne modifie pas les composants d'un message déjà envoyé — sans ça le
    # bouton « ✨ Tout » n'apparaîtrait jamais sur un serveur équipé, et
    # une migration vers #rôles laisserait l'ancien panneau derrière
    # (retour 05/11). Non bloquant : si la suppression échoue, le nouveau
    # panneau part quand même.
    ancien = donnees.get("message_id")
    if ancien:
        ancien_salon = guilde.get_channel(int(donnees.get("salon_id") or 0)) or salon
        try:
            await ancien_salon.get_partial_message(int(ancien)).delete()
        except Exception:
            logger.debug("Ancien panneau %s non supprimé", ancien, exc_info=True)

    message = await salon.send(
        content=(
            "**Bienvenue ! Deux étapes : entrer, puis choisir ce que tu reçois.**\n"
            "1️⃣ Lis **#rules** et accepte-les.\n"
            "2️⃣ Choisis tes thèmes ci-dessous : chaque bouton t'abonne, "
            "reclique pour te désabonner. **Sans abonnement, tu vois les "
            "salons mais tu ne reçois aucune notification.**\n\n"
            "**Ce que chaque rôle t'envoie**\n"
            "🔔 **Lancements** — chaque tir : annonce, rappels T-7j / T-1h / "
            "T-15min, puis le résultat.\n"
            "🚨 **Alertes** — tempêtes géomagnétiques, aurores fortes, transits "
            "Mercure/Vénus.\n"
            "📡 **Détections** — éruptions solaires, géocroiseurs, exoplanètes "
            "confirmées, supernovae.\n"
            "🚀 **Missions** — actualités des missions spatiales (NASA, ESA…).\n"
            "🌒 **Éclipses** — éclipses solaires et lunaires, avec rappels."
            "\n"
            "🌠 **Météores** — pics des pluies de météorites (Perséides, "
            "Géminides…).\n"
            "☄️ **Comètes** — nouvelles comètes et leur visibilité.\n"
            "✨ **Anecdotes** — une anecdote spatiale par semaine "
            "(le lundi matin).\n"
            "🗞️ **Recaps** — le bilan de la semaine : derniers ajouts, "
            "mises à jour et changements.\n\n"
            "✨ **Tout** = les 9 thèmes d'un coup (reclique pour tout retirer)."
        ),
        view=PanneauAbonnements(),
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
    logger.info("✅ Panneau d'abonnements publié dans #%s", salon.name)
