"""Guide public de progression — version express (15/11/2026).

Retour utilisateur du 15/11 : « c'est un peu TROP complet, les gens n'ont
pas envie de tout lire, raccourcis ». La première version alignait cinq
sections détaillées (30 grades célestes, events, boutique, saisons). Elle est
remplacée par UN message d'index et UN message de fil, lisibles en 30 s.

Le guide vit dans `#niveaux` :
  - un message d'index, ÉPINGLÉ dans le salon ;
  - un fil « 📖 Guide express » avec l'essentiel ;
  - un lien discret posté une seule fois dans `#rules`.

Mise à jour : `GUIDE_VERSION` passe à 9. Au boot, l'index existant est
ÉDITÉ, l'ancien fil est réutilisé et ses anciennes sections sont remplacées
(la première est éditée, les autres supprimées). Aucun doublon.

Version 4 : retrait des informations staff (`#admin`, `#tests`,
`/test_reset`), de l'exemption des quêtes et du vocabulaire de déploiement.

Version 5 (15/11/2026) : `/daily`, `/quiz`, `/quetes` et `/boutique`
sont désormais disponibles. Le guide public ne montre que ce qu'un membre
doit savoir pour jouer, sans date de saison ni détail staff.

Version 6 (15/11/2026) : les saisons et les événements sont ouverts.
Le guide ajoute `/saison`, `/classement_saison` et `/evenement`, ainsi
que les paliers de saison et les récompenses d'événement hors plafond.

Version 7 (15/11/2026) : `/profil` devient **privé** (réponse éphémère)
et perd son cooldown d'une heure ; il reste sous le throttle commun de
3 s. Le guide ne le présente plus comme
public.

Version 8 (15/11/2026) : les 30 grades sont désormais célestes (Lune à
Univers observable) et les 8 rôles portent directement ces noms. Le guide
parle de « grades célestes » plutôt que de « titres ».

Version 9 (16/11/2026) : les 8 rôles deviennent des CATÉGORIES visuelles
(🌙 LUNES, ☄️ COMÈTES, …) et les 30 grades sont des objets particuliers
(Lune, Phobos, Tchouri, Halley…). Le guide présente cette hiérarchie.

Version 10 (03/12/2026) : le guide précise que l'XP du `/daily` est soumise
au plafond quotidien (D-18). Aucune règle économique n'est modifiée : seul
un texte fonctionnellement trompeur est corrigé.

⚠️ Aucune date de saison n'apparaît ici : la saison 1 est décidée en staff
et ne doit pas être annoncée publiquement avant l'heure.
"""

import logging

import discord

from sentinelle.core import database as db
from sentinelle.core import journal_suppressions
from sentinelle.core.config import config
from sentinelle.core.roles_publics import ROLES_NIVEAUX

logger = logging.getLogger(__name__)

ETAT_GUIDE = "guide_niveaux"
GUIDE_VERSION = 10
NOM_FIL = "📖 Guide express"


def _embed_index() -> discord.Embed:
    embed = discord.Embed(
        title="📈 XP & récompenses — l'essentiel",
        description=(
            "Gagne de l'XP, monte de niveau et débloque des rôles.\n"
            "Le guide express est dans le fil **📖 Guide express**, juste "
            "sous ce message."
        ),
        color=0x5DA9E9,
    )
    embed.add_field(
        name="⚡ Gagne de l'XP",
        value=(
            "💬 Message : **+2 XP**\n"
            "🤖 Commande ou clic : **+5 XP**\n"
            "🎙️ Vocal à 2+ : **+1 XP / 5 min**\n"
            "❤️ Réaction reçue : **+1 XP**\n"
            "📅 `/daily` : **10 XP + 5 ✨** (XP soumise au plafond quotidien), "
            "série jusqu'à **30 XP**\n"
            "🧠 `/quiz` : **5 XP** par bonne réponse, **+5** sans-faute"
        ),
        inline=False,
    )
    embed.add_field(
        name="⏳ Jusqu'à 200 XP/jour",
        value=(
            "**150 XP** comptent à 100 %, puis **50 %** jusqu'à **200 XP**. "
            "Remise à zéro à **00:00 (Paris)**."
        ),
        inline=False,
    )
    embed.add_field(
        name="🎁 À débloquer",
        value=(
            "**30 grades-objets**, **8 rôles-catégories** légendaires, des "
            "**Éclats ✨** et des **badges** à équiper depuis `/boutique`.\n"
            "**Saisons** : des paliers d'XP à réclamer, avec un badge de saison."
        ),
        inline=False,
    )
    embed.add_field(
        name="🌌 Saisons & événements",
        value=(
            "`/saison` — la saison en cours, tes paliers et ton rang\n"
            "`/classement_saison` — le classement saisonnier\n"
            "`/evenement` — l'événement en cours et ta progression"
        ),
        inline=False,
    )
    embed.set_footer(text="Guide express dans le fil · /profil privé")
    return embed


def _embed_express() -> discord.Embed:
    embed = discord.Embed(
        title="⚡ Le guide express",
        description="Tout ce qu'il faut savoir en **30 secondes**.",
        color=0x5DA9E9,
    )
    embed.add_field(
        name="⚡ Gagner de l'XP",
        value=(
            "Message **+2 XP** · commande **+5 XP** · vocal à 2+ "
            "**+1 XP/5 min** · réaction reçue **+1 XP**.\n"
            "`/daily` : **10 XP + 5 ✨**/jour, série jusqu'à **30 XP** "
            "(XP soumise au plafond).\n"
            "`/quiz` : **3 questions/jour**, **5 XP** par bonne réponse, "
            "**+5 XP** sans-faute."
        ),
        inline=False,
    )
    embed.add_field(
        name="⏳ Plafond",
        value=(
            "**150 XP** comptent à 100 %, puis **50 %** jusqu'à **200 XP** "
            "par jour. Reset à **00:00 (Paris)**."
        ),
        inline=False,
    )
    embed.add_field(
        name="🧭 Commandes",
        value=(
            "`/profil [membre]` — profil **privé** (niveau, XP, Éclats, rang)\n"
            "`/niveau` — ton résumé **privé** · `/classement` — top 10 privé\n"
            "`/daily` · `/quiz` · `/quetes` · `/boutique` — disponibles\n"
            "`/saison` · `/classement_saison` · `/evenement` — saisons et événements"
        ),
        inline=False,
    )
    embed.add_field(
        name="🎁 Récompenses",
        value=(
            "**30 grades-objets** de profil et **8 rôles-catégories** aux niveaux "
            f"{', '.join(str(s) for s in sorted(ROLES_NIVEAUX))}.\n"
            "**Éclats ✨** pour les badges de `/boutique`. "
            "`/quetes` ajoute une quête hebdo et une mensuelle, hors plafond.\n"
            "Les **paliers de saison** et les **récompenses d'événement** "
            "sont eux aussi hors plafond."
        ),
        inline=False,
    )
    embed.set_footer(
        text="Guide express · /profil pour le détail de ta progression"
    )
    return embed


def embeds_guide() -> list[discord.Embed]:
    """Le fil ne contient plus qu'UN message : l'essentiel."""
    return [_embed_express()]


def _lien_message(guilde_id: int, salon_id: int, message_id: int) -> str:
    return f"https://discord.com/channels/{guilde_id}/{salon_id}/{message_id}"


def _etat() -> dict:
    return dict((db.charger_state(ETAT_GUIDE) or {}).get("donnees_etat") or {})


def _sauver(etat: dict) -> None:
    db.sauvegarder_state(ETAT_GUIDE, donnees_etat=etat)


async def _trouver_fil(message, etat: dict):
    fil = getattr(message, "thread", None)
    if fil is None and etat.get("fil_id"):
        try:
            fil = await message.guild.fetch_channel(int(etat["fil_id"]))
        except Exception:
            fil = None
    return fil


async def _mettre_a_jour_fil(fil, message, forcer: bool = False) -> bool:
    """Remplace les anciennes sections par l'unique message express.

    La v1 avait cinq messages. On édite le plus ancien avec le nouveau
    contenu, puis on supprime les suivants : aucun doublon, aucun fil
    supprimé, et le lien #rules continue de fonctionner.
    """
    anciens = []
    try:
        async for m in fil.history(limit=50, oldest_first=True):
            auteur_message = getattr(message, "author", None)
            # Les messages système du fil (« fil créé », épinglage) ont le
            # même auteur bot mais ne sont pas éditables : Discord répond
            # 403 code 50021. Les sections du guide, elles, ont un embed.
            if (
                getattr(getattr(m, "author", None), "id", None)
                == getattr(auteur_message, "id", None)
                and getattr(m, "embeds", None)
            ):
                anciens.append(m)
    except Exception:
        logger.debug("Guide : historique du fil illisible", exc_info=True)

    if anciens:
        try:
            await anciens[0].edit(embed=_embed_express())
            for extra in anciens[1:]:
                try:
                    await extra.delete()
                    journal_suppressions.enregistrer(
                        message_id=getattr(extra, "id", ""),
                        salon_id=getattr(fil, "id", None),
                        guild_id=getattr(getattr(fil, "guild", None), "id", None),
                        type_message="guide_fil",
                        periode=f"v{GUIDE_VERSION}",
                        origine=journal_suppressions.ORIGINE_SENTINELLE,
                        motif="guide_sections_obsoletes",
                        resultat=journal_suppressions.RESULTAT_SUPPRIME,
                    )
                except Exception:
                    logger.debug("Guide : ancienne section non supprimée", exc_info=True)
                    journal_suppressions.enregistrer(
                        message_id=getattr(extra, "id", ""),
                        salon_id=getattr(fil, "id", None),
                        guild_id=getattr(getattr(fil, "guild", None), "id", None),
                        type_message="guide_fil",
                        periode=f"v{GUIDE_VERSION}",
                        origine=journal_suppressions.ORIGINE_SENTINELLE,
                        motif="guide_sections_obsoletes",
                        resultat=journal_suppressions.RESULTAT_ECHEC,
                    )
            logger.info("✅ Guide express mis à jour dans le fil existant")
            return True
        except Exception:
            logger.exception("Guide : mise à jour du fil impossible")

    try:
        await fil.send(embed=_embed_express())
        logger.info("✅ Guide express publié dans le fil")
        return True
    except Exception:
        logger.exception("Guide : publication du guide express impossible")
        return False


async def _publier_fil(message, etat: dict, forcer: bool = False) -> None:
    """Réutilise le fil existant ou en crée un, puis garantit UN message."""
    fil = await _trouver_fil(message, etat)
    if fil is None:
        try:
            fil = await message.create_thread(
                name=NOM_FIL,
                auto_archive_duration=10080,
                reason="Sentinelle Spatiale — guide express",
            )
        except discord.Forbidden:
            logger.warning("Guide : permission « Créer des fils » manquante")
            return
        except Exception:
            logger.exception("Guide : création du fil impossible")
            return
    etat["fil_id"] = str(getattr(fil, "id", "") or "")
    if not etat["fil_id"]:
        return
    if getattr(fil, "name", None) != NOM_FIL:
        try:
            await fil.edit(name=NOM_FIL, reason="Sentinelle Spatiale — guide express")
        except Exception:
            logger.debug("Guide : fil non renommé", exc_info=True)
    if etat.get("fil_complet") and not forcer:
        return
    if await _mettre_a_jour_fil(fil, message, forcer=forcer):
        etat["fil_complet"] = True


async def _publier_lien_regles(client, guilde_id: int, salon_niveaux: int,
                               message_id: int, etat: dict) -> None:
    salon_id = int(getattr(config, "SALON_REGLES", 0) or 0)
    if not salon_id:
        return
    salon = client.get_channel(salon_id)
    if salon is None:
        try:
            salon = await client.fetch_channel(salon_id)
        except Exception:
            logger.warning("Guide : #rules introuvable (%s)", salon_id)
            return
    lien = _lien_message(guilde_id, salon_niveaux, message_id)
    contenu = (
        "📈 **Comment fonctionnent l'XP et les récompenses ?**\n"
        f"Le guide express est dans <#{salon_niveaux}> : {lien}"
    )
    # Le lien a déjà été posté : on le met à jour SUR PLACE, jamais en
    # ajoutant un second message dans #rules.
    if etat.get("lien_regles_id"):
        try:
            message = await salon.fetch_message(int(etat["lien_regles_id"]))
            if message.content != contenu:
                await message.edit(content=contenu)
                logger.info("✅ Lien du guide mis à jour dans #rules")
            return
        except Exception:
            logger.debug(
                "Guide : ancien lien #rules introuvable, republication",
                exc_info=True,
            )
    try:
        message = await salon.send(contenu)
        etat["lien_regles_id"] = str(getattr(message, "id", "") or "")
        logger.info("✅ Lien du guide publié dans #rules")
    except Exception:
        logger.exception("Guide : lien dans #rules impossible")


async def installer(client) -> bool:
    """Publie ou met à jour l'index puis le guide express. Idempotent."""
    salon_id = int(getattr(config, "SALON_NIVEAUX", 0) or 0)
    if not salon_id:
        logger.info("Guide : DISCORD_SALON_NIVEAUX absent, publication ignorée")
        return False
    salon = client.get_channel(salon_id)
    if salon is None:
        try:
            salon = await client.fetch_channel(salon_id)
        except Exception:
            logger.warning("Guide : salon #niveaux introuvable (%s)", salon_id)
            return False

    guilde = getattr(salon, "guild", None)
    guilde_id = int(getattr(guilde, "id", 0) or getattr(config, "PUBLIC_GUILD_ID", 0) or 0)
    etat = _etat()
    message = None
    if etat.get("message_id"):
        try:
            message = await salon.fetch_message(int(etat["message_id"]))
        except Exception:
            message = None

    a_mettre_a_jour = bool(
        message is not None
        and int(etat.get("version") or 0) != GUIDE_VERSION
    )

    if message is None:
        try:
            message = await salon.send(embed=_embed_index())
            etat["message_id"] = str(getattr(message, "id", "") or "")
            etat["version"] = GUIDE_VERSION
            etat["salon_id"] = str(salon_id)
            etat["fil_id"] = ""
            etat["fil_complet"] = False
            _sauver(etat)
            logger.info("✅ Guide XP publié dans #niveaux")
        except Exception:
            logger.exception("Guide : publication de l'index impossible")
            return False
    elif a_mettre_a_jour:
        try:
            await message.edit(embed=_embed_index())
            etat["version"] = GUIDE_VERSION
            logger.info("✅ Index du guide XP raccourci")
        except Exception:
            logger.exception("Guide : mise à jour de l'index impossible")
            return False

    try:
        await message.pin(reason="Sentinelle Spatiale — guide de progression")
    except discord.HTTPException as exc:
        if getattr(exc, "code", None) != 30007:
            logger.warning("Guide : épinglage impossible (%s)", exc)
    except Exception:
        logger.debug("Guide : épinglage impossible", exc_info=True)

    if a_mettre_a_jour:
        # Si l'édition du fil échoue, on doit réessayer au prochain boot.
        etat["fil_complet"] = False
    await _publier_fil(message, etat, forcer=a_mettre_a_jour)
    if guilde_id:
        await _publier_lien_regles(
            client, guilde_id, salon_id, int(etat.get("message_id") or 0), etat
        )
    _sauver(etat)
    return True
