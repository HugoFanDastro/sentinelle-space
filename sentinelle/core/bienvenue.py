"""
👋 Bienvenue dans le salon d'accueil (05/11/2026)

Depuis le 06/11, ce salon est **#landing-pad** (premier salon visible des
arrivants) : `DISCORD_SALON_BIENVENUE` a été basculé dessus, le code ne
connaît pas l'ID.

Demande de l'utilisateur : « dire bvn aux gens qui arrivent, un truc
discret genre 1/2 ligne ». Le message est posté par le BOT (pas par un
webhook) dans le salon d'accueil, mentionne le nouveau membre et pointe
vers `#rules` ET `#rôles` avec `<#id>` — des liens cliquables, sans embed.

Retour 07/11 : le message doit citer `#rules` aussi, sinon on demande
d'accepter des règles sans dire où les lire. Le lien vers `#rules` est
OMIS si `DISCORD_SALON_REGLES` n'est pas configuré (repli), pour ne jamais
produire de lien mort sur une autre instance.

⚠️ `on_member_join` exige l'intent privilégié **SERVER MEMBERS**, coché
dans le Developer Portal. `commandes.py` ne le demande que si
`DISCORD_SALON_BIENVENUE` est défini, et se replie sans lui : sans le
portail, la bienvenue est simplement inactive, les commandes survivent.
"""

import logging

from sentinelle.core.config import config

logger = logging.getLogger(__name__)

#: Une seule ligne, volontairement. `{mention}` = ping du nouveau membre,
#: `{regles}` / `{roles}` = ids des salons #rules et #rôles (rendus
#: `<#id>`, cliquables dans Discord).
MESSAGE_BIENVENUE = (
    "👋 Bienvenue {mention} ! Accepte les règles dans <#{regles}> et choisis "
    "tes rôles dans <#{roles}>, et tu ne rateras plus rien de l'actu spatiale."
)

#: Repli quand `DISCORD_SALON_REGLES` est absent : même message, sans le
#: lien vers les règles. Un `{regles}` non formaté s'afficherait en clair.
MESSAGE_BIENVENUE_SANS_REGLES = (
    "👋 Bienvenue {mention} ! Accepte les règles et choisis tes rôles "
    "dans <#{roles}>, et tu ne rateras plus rien de l'actu spatiale."
)


def construire_message(
    member, salon_roles_id: int | None, salon_regles_id: int | None = 0
) -> str | None:
    """Texte de bienvenue, ou None si le salon #rôles n'est pas connu.

    Le lien vers `#rules` n'apparaît que si son salon est configuré :
    sans lui, on retombe sur le message d'avant le 07/11 plutôt que
    d'afficher un `{regles}` littéral.
    """
    if not salon_roles_id:
        return None
    if salon_regles_id:
        return MESSAGE_BIENVENUE.format(
            mention=member.mention,
            roles=int(salon_roles_id),
            regles=int(salon_regles_id),
        )
    return MESSAGE_BIENVENUE_SANS_REGLES.format(
        mention=member.mention, roles=int(salon_roles_id)
    )


async def souhaiter_bienvenue(member) -> bool:
    """Poste UN message court dans le salon d'accueil. Jamais bloquant.

    Retourne True si le message est parti. Un bot qui rejoint (webhook,
    autre app) n'est jamais salué, et l'absence de salon configuré est un
    état normal (instance privée).
    """
    if getattr(member, "bot", False):
        return False

    salon_id = int(getattr(config, "SALON_BIENVENUE", 0) or 0)
    if not salon_id:
        return False

    contenu = construire_message(
        member,
        getattr(config, "SALON_ABONNEMENTS", 0),
        getattr(config, "SALON_REGLES", 0),
    )
    if contenu is None:
        return False

    guilde = getattr(member, "guild", None)
    salon = guilde.get_channel(salon_id) if guilde is not None else None
    if salon is None:
        logger.warning("Salon de bienvenue %s introuvable", salon_id)
        return False

    try:
        await salon.send(contenu)
        return True
    except Exception:
        # Une bienvenue ratée ne doit JAMAIS interrompre la gateway.
        logger.exception(
            "Bienvenue non envoyée pour %s", getattr(member, "id", "?")
        )
        return False
