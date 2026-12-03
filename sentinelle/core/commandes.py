"""
🛰️ SENTINELLE SPATIALE — Commandes slash (05/11/2026, lot 2)

Le bot était 100 % passif : webhooks sortants, aucune interaction. La seule
gateway existante (`passerelle_discord`) ne sert qu'au clic d'inauguration,
et `anecdotes_notes` ouvre une connexion muette pour lire les ⭐.

Décision 05/11/2026 — ajouter des commandes SANS perdre l'esprit du projet :

  - `Intents.none()` : AUCUN message de membre n'est lu, aucune présence,
    aucun contenu. Les slash commands n'exigent aucun intent privilégié
    (contrairement à un préfixe `!quand`, qui imposerait `message_content`,
    intent PRIVILÉGIÉ à justifier auprès de Discord).
  - connexion gateway SORTANTE : le bot se connecte à Discord, aucun port
    n'est ouvert sur la VM. La surface d'attaque reste nulle.
  - réponses ÉPHÉMÈRES (`ephemeral=True`) : seul l'auteur voit la réponse.
    Un serveur communautaire ne se remplit pas de messages de commande.
  - LECTURE BDD UNIQUEMENT : aucune commande n'interroge LL2, la NASA, NOAA
    ou Gemini. C'est la règle qui protège le budget API (LL2 = 15 req/h
    partagées) : une commande qui appellerait l'API à chaque invocation
    serait un ban assuré le jour où la communauté s'en sert.
  - THROTTLE par utilisateur : 3 s entre deux commandes, pour éviter qu'un
    membre martèle le bot (et le rate limit Discord des interactions).
  - PROFIL PRIVÉ : `/profil` répond en éphémère et n'a plus de cooldown
    horaire (demande 15/11), mais reste soumis au throttle commun de 3 s
    comme les autres commandes.

LOT 2 (05/11) — 15 commandes, toutes branchées sur la base locale :
  /quand /prochain /apod /transit /lancements /eclipses /meteores /cometes
  /geocroiseurs /aurores /dernier /recherche /stats /sante /aide

LOT 3 (14/11) — progression communautaire : /niveau /classement.
  L'XP vient de l'activité (messages et interactions), avec anti-spam ;
  aucun contenu de message, aucune présence, aucun appel API.

LOT 3 (15/11) — saisons et événements : /saison /classement_saison
  /evenement, plus les groupes staff /saison_staff et /evenement_staff
  (créer, démarrer, clôturer, annoncer, liste). Les récompenses sont
  uniques en base, hors plafond, et les rôles temporaires sont retirés à
  la clôture.

LOT 4 (16/11) — quêtes choisies par le staff : /quetes_staff etat,
  choisir_hebdo, choisir_mensuel. La sélection de la période suivante
  reste ouverte le dernier jour et se verrouille au basculement ;
  sans choix, la rotation reste le repli automatique.

LOT 1 du système complet (15/11) — /profil privé, journal XP, plafond
  quotidien persistant, Éclats, 30 grades célestes, 8 rôles majeurs, /test_reset,
  salons privés #admin et #tests, guide épinglé dans #niveaux.

Désactivation : sans `DISCORD_TOKEN` (ou sans `DISCORD_GUILD_ID`), le module
ne démarre rien et le bot retombe exactement sur son comportement webhooks.

⚠️ Le bot doit avoir été invité avec le scope `applications.commands` :
sinon `tree.sync()` échoue en 403 Missing Access (loggé, jamais bloquant).
"""

import asyncio
import json
import logging
import threading
import time
from datetime import date, datetime, timedelta, timezone

import discord
from discord import app_commands

from sentinelle.core import boutique
from sentinelle.core import daily
from sentinelle.core import etat_gateway as etat_gateway_mod
from sentinelle.core import database as db
from sentinelle.core import evenements
from sentinelle.core.libelles_evenements import titre_evenement_lisible
from sentinelle.core import niveaux
from sentinelle.core import niveaux_activite
from sentinelle.core import niveaux_public
from sentinelle.core import quetes
from sentinelle.core import quetes_public
from sentinelle.core import quiz
from sentinelle.core import saisons
from sentinelle.core import roles_publics
from sentinelle.core import salons_staff
from sentinelle.core.config import config
from sentinelle.utils.time_utils import vers_paris

logger = logging.getLogger("commandes")

#: Anti-martèlement : une commande par utilisateur toutes les N secondes.
THROTTLE_S = 3.0

#: Statuts qui retirent un événement des « à venir ».
STATUTS_EXCLUS = {"annule", "abandonne", "termine"}

#: Libellés lisibles des stations (la sous-catégorie BDD est en ASCII).
NOMS_STATIONS = {"iss": "ISS", "tiangong": "Tiangong"}

#: Libellés affichés dans les choix Discord (max 25 choix côté API).
CATEGORIES_AFFICHEES: dict[str, str] = {
    "lancements": "🚀 Lancements",
    "eclipses": "🌑 Éclipses",
    "meteores": "☄️ Météores",
    "cometes": "🌠 Comètes",
    "aurores": "✨ Aurores",
    "geocroiseurs": "🪨 Géocroiseurs",
    "transits": "🔭 Transits",
    "missions": "🛰️ Missions",
    "exoplanetes": "🪐 Exoplanètes",
    "cosmos_violent": "💥 Cosmos violent",
    "apod": "🌌 Image du jour",
}

_derniers_appels: dict[int, float] = {}


# ══════════════════════════════════════════════════════════════════
# Helpers de lecture (testables sans Discord)
# ══════════════════════════════════════════════════════════════════

def _date_aware(iso) -> datetime | None:
    """ISO → datetime AWARE (UTC si le fuseau manque).

    Piège du projet (§5) : la BDD stocke des ISO parfois naïfs ; comparer
    un naïf à un aware lève TypeError. On normalise ICI, une fois.
    """
    if not iso:
        return None
    try:
        dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _brutes(ev: dict) -> dict:
    """`donnees_brutes` en dict, que la BDD rende déjà un dict ou une str."""
    donnees = ev.get("donnees_brutes")
    if isinstance(donnees, str):
        try:
            donnees = json.loads(donnees)
        except (ValueError, TypeError):
            return {}
    return donnees if isinstance(donnees, dict) else {}


def events_futurs(categorie: str) -> list[tuple[datetime, dict]]:
    """Événements à venir d'une catégorie, triés du plus proche au plus loin.

    Lecture BDD seule (`get_events_par_categorie`) : aucun appel réseau.
    Les événements sans date exploitable sont écartés — un `date_evenement`
    NULL (exoplanètes, missions) ne peut pas répondre à « quand ».
    """
    maintenant = datetime.now(timezone.utc)
    resultat: list[tuple[datetime, dict]] = []
    for ev in db.get_events_par_categorie(categorie):
        if (ev.get("statut") or "").lower() in STATUTS_EXCLUS:
            continue
        dt = _date_aware(ev.get("date_evenement"))
        if dt is not None and dt >= maintenant:
            resultat.append((dt, ev))
    resultat.sort(key=lambda paire: paire[0])
    return resultat


def events_passes(categorie: str, limite: int = 3) -> list[tuple[datetime, dict]]:
    """Derniers événements PASSÉS d'une catégorie, du plus récent au plus ancien."""
    maintenant = datetime.now(timezone.utc)
    resultat: list[tuple[datetime, dict]] = []
    for ev in db.get_events_par_categorie(categorie):
        dt = _date_aware(ev.get("date_evenement"))
        if dt is not None and dt < maintenant:
            resultat.append((dt, ev))
    resultat.sort(key=lambda paire: paire[0], reverse=True)
    return resultat[:limite]


def prochains_evenements(limite: int = 5) -> list[tuple[datetime, dict]]:
    """Les N prochains événements, toutes catégories confondues."""
    tout: list[tuple[datetime, dict]] = []
    for categorie in CATEGORIES_AFFICHEES:
        tout.extend(events_futurs(categorie))
    tout.sort(key=lambda paire: paire[0])
    return tout[:limite]


def rechercher(texte: str, limite: int = 5) -> list[dict]:
    """Recherche plein texte (titre + description) dans les événements publics.

    Aucun index FTS : 700 à 1 000 lignes, un balayage Python est plus simple
    et reste instantané. On exclut les catégories techniques (logs).
    """
    aiguille = (texte or "").strip().casefold()
    if len(aiguille) < 2:
        return []
    trouves: list[dict] = []
    for categorie in CATEGORIES_AFFICHEES:
        for ev in db.get_events_par_categorie(categorie):
            haystack = f"{ev.get('titre') or ''} {ev.get('description') or ''}".casefold()
            if aiguille in haystack:
                trouves.append(ev)
                if len(trouves) >= limite:
                    return trouves
    return trouves


def statistiques() -> dict:
    """Compteurs BDD pour /stats (lecture seule, aucun réseau)."""
    total = len(db.get_ids_evenements())
    par_categorie: list[tuple[str, int]] = []
    conn = db.get_connection()
    try:
        par_categorie = [
            (row[0], row[1])
            for row in conn.execute(
                "SELECT categorie, COUNT(*) FROM events GROUP BY categorie ORDER BY 2 DESC"
            ).fetchall()
        ]
    finally:
        conn.close()

    maintenant = datetime.now(timezone.utc)
    messages_24h = db.get_messages_par_periode(
        (maintenant.replace(hour=0, minute=0, second=0, microsecond=0)).isoformat(),
        maintenant.isoformat(),
    )
    try:
        taille_octets = db.DB_PATH.stat().st_size
    except OSError:
        taille_octets = 0
    return {
        "total_events": total,
        "par_categorie": par_categorie,
        "messages_aujourdhui": len(messages_24h),
        "dernier_message": messages_24h[-1]["date_envoi"] if messages_24h else None,
        "taille_octets": taille_octets,
        "sante_bdd": db.etat_sante_bdd(),
    }


def _age_paris(dt, maintenant: datetime) -> str:
    """« il y a 4 min (16:35, heure de Paris) » — embed de santé."""
    if not isinstance(dt, datetime):
        return "jamais"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    secondes = max(0, int((maintenant - dt).total_seconds()))
    if secondes < 60:
        age = "à l'instant"
    elif secondes < 3600:
        age = f"il y a {secondes // 60} min"
    elif secondes < 172800:
        age = f"il y a {secondes // 3600} h"
    else:
        age = f"il y a {secondes // 86400} j"
    return f"{age} ({vers_paris(dt).strftime('%d/%m %H:%M')}, heure de Paris)"


def _message_court(message: dict | None, maintenant: datetime) -> str:
    """Dernier message d'un pont, tronqué pour rester lisible."""
    if not message:
        return "aucun"
    titre = titre_evenement_lisible(message.get("titre"))[:80]
    salon = message.get("salon")
    suffixe = f" — `{salon}`" if salon else ""
    return f"{_age_paris(message.get('date'), maintenant)} — {titre}{suffixe}"


def guildes_a_synchroniser() -> list[int]:
    """Guildes où publier les commandes : le privé, puis le public s'il existe.

    Un seul bot peut servir plusieurs serveurs : `DISCORD_GUILD_ID` reste
    le serveur historique et `DISCORD_GUILD_ID_PUBLIC` (05/11) ajoute le
    serveur communautaire. Les doublons sont écartés (même id = un sync).
    """
    ids: list[int] = []
    # Décision 05/11 : AUCUNE commande sur le serveur communautaire tant que
    # les rôles ne sont pas en place. Le flag évite de publier l'arbre par
    # erreur au premier redémarrage où DISCORD_GUILD_ID_PUBLIC est renseigné.
    valeurs = [config.DISCORD_GUILD_ID]
    if getattr(config, "COMMANDES_PUBLIQUES", False):
        valeurs.append(getattr(config, "PUBLIC_GUILD_ID", 0))
    for valeur in valeurs:
        identifiant = int(valeur or 0)
        if identifiant > 0 and identifiant not in ids:
            ids.append(identifiant)
    return ids


def _couleur(categorie: str) -> int:
    couleur = config.get_category_config(categorie).get("color")
    return couleur if isinstance(couleur, int) else 0x5DA9E9


def _titre(ev: dict) -> str:
    return titre_evenement_lisible(ev.get("titre"))


def _sous_categorie(ev: dict) -> str:
    return (ev.get("sous_categorie") or "").replace("_", " ").strip()


def _nom_lieu(cle) -> str:
    """Nom humain d'un lieu du config (les fiches héritées 'montpellier'
    désignent le site principal historique). Les clés internes restent
    inchangées en BDD ; seul l'affichage privé est traduit."""
    from sentinelle.core.sites import nom_lieu

    return nom_lieu(cle)


def _description_lisible(ev: dict) -> str:
    """Description d'un événement, sans clé technique brute.

    Les transits anciens stockent encore {"cible": ..., "lieu": "site_alpha"} :
    on le rend lisible pour /quand et /dernier, sans toucher aux données.
    """
    texte = (ev.get("description") or "").strip()
    if not texte:
        return ""
    if ev.get("categorie") == "transits" and texte.startswith("{"):
        try:
            donnees = json.loads(texte)
        except (ValueError, TypeError):
            return texte
        if isinstance(donnees, dict) and donnees.get("lieu"):
            cible = str(donnees.get("cible") or "").strip()
            nom = _nom_lieu(donnees["lieu"])
            if cible:
                return f"Transit devant le {cible} — {nom}"
            return f"Transit — {nom}"
    return texte


def _nom_utilisateur(interaction) -> str:
    """Nom affiché d'un membre, sans dépendre des attributs Discord en test."""
    return (
        getattr(interaction.user, "display_name", None)
        or getattr(interaction.user, "name", None)
        or "Membre"
    )


def _est_staff(interaction) -> bool:
    """Même règle que /test_reset : rôle Admin ou permission administrateur."""
    utilisateur = getattr(interaction, "user", None)
    perms = getattr(utilisateur, "guild_permissions", None)
    role_admin = any(
        getattr(role, "name", None) == roles_publics.ROLE_ADMIN
        for role in getattr(utilisateur, "roles", [])
    )
    return bool(role_admin or getattr(perms, "administrator", False))


async def _refuser_si_pas_staff(interaction) -> bool:
    if _est_staff(interaction):
        return False
    await interaction.response.send_message(
        "⛔ Cette commande est réservée à l'équipe.", ephemeral=True
    )
    return True


async def _verifier_evenement_membre(interaction, nom: str, environnement: str) -> list[dict]:
    """Vérifie l'événement après une action de commande, puis applique le rôle."""
    try:
        recompenses = evenements.verifier_et_recompenser(
            interaction.user.id, nom, environnement=environnement
        )
        for recompense in recompenses:
            await evenements.attribuer_role(
                interaction.user, interaction.guild, recompense
            )
        return recompenses
    except Exception:
        logger.exception("Événement d'interaction non vérifié (non bloquant)")
        return []


async def _annoncer_paliers(
    interaction, etats: list[dict | None], environnement: str
) -> None:
    """Annonce dans #niveaux le palier franchi par une commande.

    Retour 22/11/2026 : Hugo passe du niveau 3 au niveau 4 avec le daily
    (594 → 620 XP, dont 26 XP du `/daily`) et ne reçoit AUCUN message dans
    #niveaux. `/daily`, `/quetes` et les récompenses d'événement créditaient
    l'XP sans jamais appeler l'annonce, contrairement aux messages,
    réactions et au quiz. On annonce UNE fois, avec le plus haut niveau
    atteint et le plus ancien `niveau_avant` des gains du même clic.
    """
    if environnement != "prod":
        return
    gagnants = [
        etat for etat in etats
        if etat and int(etat.get("gagne") or 0) > 0
    ]
    if not gagnants:
        return
    final = max(gagnants, key=lambda etat: int(etat.get("niveau") or 1))
    etat = dict(final)
    etat["niveau_avant"] = min(
        int(gain.get("niveau_avant") or gain.get("niveau") or 1)
        for gain in gagnants
    )
    try:
        await niveaux_activite._annoncer_palier(
            interaction.user, interaction.guild, etat
        )
    except Exception:
        logger.exception(
            "Annonce de palier d'une commande impossible (non bloquant)"
        )


async def _annoncer_quetes_publiques(
    interaction, nom: str | None, recompenses: list[dict], environnement: str
) -> None:
    """Annonce les quêtes APRÈS l'ACK, hors de la boucle asyncio.

    Le POST webhook est synchrone et peut attendre jusqu'à 10 s ; le faire
    dans le callback retardait la réponse de /daily ou /quetes. Les tests
    et le mode #tests ne publient jamais.
    """
    if environnement != "prod" or not recompenses:
        return
    try:
        await asyncio.to_thread(
            niveaux_public.annoncer_quete,
            interaction.user.id,
            nom,
            recompenses,
        )
    except Exception:
        logger.exception("Quête : annonce publique non délivrée (non bloquant)")


def _progression_txt(etat: dict) -> str:
    """Deux lignes lisibles : XP total, puis progression vers le palier."""
    if etat.get("niveau_max") or etat.get("xp_requis", 1) == 0:
        return (
            f"**{etat['xp']} XP** · niveau maximum atteint 🏆\n"
            f"`{niveaux.barre_progression(100)}` 100 %"
        )
    return (
        f"**{etat['xp']} XP** · "
        f"{etat['xp_dans_niveau']}/{etat['xp_requis']} avant le niveau "
        f"{etat['niveau'] + 1}\n"
        f"`{niveaux.barre_progression(etat['pourcentage'])}` "
        f"{etat['pourcentage']} %"
    )


def _sur_serveur_public(interaction) -> bool:
    """Les rôles de niveau n'existent que sur le serveur communautaire.

    Les commandes sont synchronisées sur le privé ET le public : sans ce
    filtre, une montée de niveau sur le privé chercherait des rôles absents
    et afficherait un avertissement inutile.
    """
    public_id = int(getattr(config, "PUBLIC_GUILD_ID", 0) or 0)
    guilde = getattr(interaction, "guild", None)
    return bool(public_id) and int(getattr(guilde, "id", 0) or 0) == public_id


def _role_niveau_visible(interaction, niveau: int) -> str | None:
    """Nom du rôle de niveau à afficher, seulement sur le serveur public."""
    if not _sur_serveur_public(interaction):
        return None
    return roles_publics.role_pour_niveau(niveau)


async def _attribuer_role_niveau(interaction, niveau: int) -> None:
    """Applique le rôle du palier après la réponse (jamais bloquant).

    L'envoi est fait APRÈS `response.send_message` : une modification de
    rôle peut attendre le seau de rate limit Discord, et l'interaction ne
    doit jamais expirer pour autant. Un échec est signalé en followup
    éphémère, sans annuler la progression déjà enregistrée en BDD.
    """
    if not _sur_serveur_public(interaction):
        return
    try:
        nom, ok = await roles_publics.attribuer_role_niveau(
            interaction.user, interaction.guild, niveau
        )
    except Exception:
        logger.exception("Rôle de niveau : attribution impossible (non bloquant)")
        nom, ok = roles_publics.role_pour_niveau(niveau), False
    if not ok and nom:
        try:
            await interaction.followup.send(
                f"⚠️ Ton niveau est bien enregistré, mais je n'ai pas pu "
                f"t'attribuer le rôle **{nom}** pour le moment. "
                f"Réessaie avec `/niveau` dans un instant.",
                ephemeral=True,
            )
        except Exception:
            logger.debug("Followup du rôle de niveau impossible", exc_info=True)


def throttle_autorise(user_id: int, maintenant: float | None = None) -> bool:
    """True si l'utilisateur peut appeler une commande maintenant.

    Mémoire PROCESS : un redémarrage remet les compteurs à zéro, ce qui est
    sans conséquence (le throttle protège d'un martèlement, pas d'un quota).
    """
    instant = time.monotonic() if maintenant is None else maintenant
    dernier = _derniers_appels.get(user_id)
    if dernier is not None and (instant - dernier) < THROTTLE_S:
        return False
    _derniers_appels[user_id] = instant
    return True


def reinitialiser_throttle() -> None:
    """Remet le throttle à zéro (tests)."""
    _derniers_appels.clear()


# ══════════════════════════════════════════════════════════════════
# Garde-fou commun
# ══════════════════════════════════════════════════════════════════

async def _refuser_si_trop_rapide(interaction) -> bool:
    """Répond et retourne True si l'appel doit être abandonné."""
    if throttle_autorise(interaction.user.id):
        return False
    await interaction.response.send_message(
        "⏳ Doucement : une commande toutes les 3 secondes.",
        ephemeral=True,
    )
    return True


async def _erreur_bdd(interaction, contexte: str) -> None:
    logger.exception("Commande %s : lecture BDD impossible", contexte)
    await interaction.response.send_message(
        "❌ Je ne peux pas répondre pour le moment. Réessaie dans un instant.",
        ephemeral=True,
    )


def _ligne(dt: datetime, ev: dict, avec_sous: bool = True) -> str:
    sous = _sous_categorie(ev)
    suffixe = f" · *{sous}*" if avec_sous and sous else ""
    return f"**{discord.utils.format_dt(dt, 'R')}** — {_titre(ev)}{suffixe}"


# ══════════════════════════════════════════════════════════════════
# Commandes génériques
# ══════════════════════════════════════════════════════════════════

async def cmd_quand(interaction, categorie: str):
    """Prochain événement d'une catégorie (lecture BDD seule)."""
    if await _refuser_si_trop_rapide(interaction):
        return

    libelle = CATEGORIES_AFFICHEES.get(categorie, categorie)
    try:
        evenements = events_futurs(categorie)
    except Exception:
        await _erreur_bdd(interaction, "/quand")
        return

    if not evenements:
        await interaction.response.send_message(
            f"Aucun événement à venir dans **{libelle}** pour l'instant.",
            ephemeral=True,
        )
        return

    dt, ev = evenements[0]
    embed = discord.Embed(
        title=_titre(ev),
        color=_couleur(categorie),
        description=_description_lisible(ev)[:400] or None,
    )
    embed.add_field(
        name="Quand",
        value=f"{discord.utils.format_dt(dt, 'R')}\n{discord.utils.format_dt(dt, 'F')}",
        inline=False,
    )
    sous = _sous_categorie(ev)
    embed.set_footer(text=f"{libelle} · {sous}" if sous else libelle)
    await interaction.response.send_message(embed=embed, ephemeral=True)


async def cmd_prochain(interaction, nombre: int = 5):
    """Les N prochains événements, toutes catégories."""
    if await _refuser_si_trop_rapide(interaction):
        return

    nombre = max(1, min(int(nombre or 5), 10))
    try:
        evenements = prochains_evenements(nombre)
    except Exception:
        await _erreur_bdd(interaction, "/prochain")
        return

    if not evenements:
        await interaction.response.send_message(
            "Aucun événement daté à venir pour l'instant.", ephemeral=True
        )
        return

    embed = discord.Embed(
        title=f"🛰️ Les {len(evenements)} prochains rendez-vous",
        description="\n".join(_ligne(dt, ev) for dt, ev in evenements),
        color=0x5DA9E9,
    )
    embed.set_footer(text="Sentinelle Spatiale · agenda spatial")
    await interaction.response.send_message(embed=embed, ephemeral=True)


async def _liste_categorie(interaction, categorie: str, limite: int = 3) -> None:
    """Affiche les N prochains événements d'une catégorie (mutualisé)."""
    libelle = CATEGORIES_AFFICHEES.get(categorie, categorie)
    try:
        evenements = events_futurs(categorie)[:limite]
    except Exception:
        await _erreur_bdd(interaction, categorie)
        return

    if not evenements:
        await interaction.response.send_message(
            f"Aucun événement à venir dans **{libelle}**.", ephemeral=True
        )
        return

    embed = discord.Embed(
        title=f"{libelle} — à venir",
        description="\n".join(_ligne(dt, ev) for dt, ev in evenements),
        color=_couleur(categorie),
    )
    embed.set_footer(text="Sentinelle Spatiale · agenda spatial")
    await interaction.response.send_message(embed=embed, ephemeral=True)


async def cmd_lancements(interaction, nombre: int = 5):
    if await _refuser_si_trop_rapide(interaction):
        return
    await _liste_categorie(interaction, "lancements", max(1, min(int(nombre or 5), 10)))


async def cmd_eclipses(interaction):
    if await _refuser_si_trop_rapide(interaction):
        return
    await _liste_categorie(interaction, "eclipses", 3)


async def cmd_meteores(interaction):
    if await _refuser_si_trop_rapide(interaction):
        return
    await _liste_categorie(interaction, "meteores", 3)


async def cmd_cometes(interaction):
    if await _refuser_si_trop_rapide(interaction):
        return
    await _liste_categorie(interaction, "cometes", 3)


async def cmd_geocroiseurs(interaction):
    if await _refuser_si_trop_rapide(interaction):
        return
    await _liste_categorie(interaction, "geocroiseurs", 5)


# ══════════════════════════════════════════════════════════════════
# Commandes spécifiques
# ══════════════════════════════════════════════════════════════════

async def cmd_apod(interaction, date: str = None):
    """L'APOD du jour, ou d'une date précise (`AAAA-MM-JJ`)."""
    if await _refuser_si_trop_rapide(interaction):
        return

    ev = None
    try:
        if date:
            # Source constatée en base : "nasa", external_id "apod-AAAA-MM-JJ".
            ev = db.get_event_par_source("nasa", f"apod-{date}")
            if ev is None:
                ev = next(
                    (
                        e for e in db.get_events_par_categorie("apod")
                        if (e.get("external_id") or "").endswith(date)
                    ),
                    None,
                )
        else:
            apods = db.get_events_par_categorie("apod")
            if apods:
                ev = max(apods, key=lambda e: e.get("date_evenement") or "")
    except Exception:
        await _erreur_bdd(interaction, "/apod")
        return

    if ev is None:
        await interaction.response.send_message(
            "Aucune image archivée pour cette date." if date
            else "Aucune image du jour pour l'instant.",
            ephemeral=True,
        )
        return

    donnees = _brutes(ev)
    embed = discord.Embed(
        title=_titre(ev),
        description=(donnees.get("explanation") or ev.get("description") or "")[:600] or None,
        color=_couleur("apod"),
    )
    media = donnees.get("media_type")
    if media == "image":
        image = donnees.get("url") or donnees.get("hdurl")
        if image:
            embed.set_image(url=image)
        if donnees.get("hdurl"):
            embed.add_field(name="Haute résolution", value=donnees["hdurl"], inline=False)
    elif donnees.get("hdurl"):
        embed.set_image(url=donnees["hdurl"])
        embed.add_field(name="Type", value="🎬 Vidéo — image fixe affichée", inline=False)

    if donnees.get("permalink"):
        embed.add_field(name="Page NASA", value=donnees["permalink"], inline=False)
    if donnees.get("copyright"):
        embed.set_footer(text=f"© {donnees['copyright'][:80]}")
    await interaction.response.send_message(embed=embed, ephemeral=True)


async def cmd_transit(interaction):
    """Prochains passages ISS / Tiangong (les transits Mercure sont exclus)."""
    if await _refuser_si_trop_rapide(interaction):
        return

    try:
        passages = [
            (dt, ev) for dt, ev in events_futurs("transits")
            if (ev.get("sous_categorie") or "").lower() in {"iss", "tiangong"}
        ][:5]
    except Exception:
        await _erreur_bdd(interaction, "/transit")
        return

    if not passages:
        await interaction.response.send_message(
            "Aucun passage de station à venir pour l'instant.", ephemeral=True
        )
        return

    lignes = []
    for dt, ev in passages:
        donnees = _brutes(ev)
        sous = (ev.get("sous_categorie") or "").lower()
        station = NOMS_STATIONS.get(sous, sous.upper() or "Station")
        details = []
        if donnees.get("lieu"):
            details.append(_nom_lieu(donnees["lieu"]))
        if isinstance(donnees.get("altitude_deg"), (int, float)):
            details.append(f"{donnees['altitude_deg']:.0f}° d'altitude")
        if isinstance(donnees.get("duree_s"), (int, float)):
            details.append(f"{donnees['duree_s']:.0f} s")
        suffixe = f" · {' · '.join(details)}" if details else ""
        lignes.append(f"**{discord.utils.format_dt(dt, 'R')}** — **{station}**{suffixe}")

    embed = discord.Embed(
        title="🔭 Prochains passages de stations",
        description="\n".join(lignes),
        color=_couleur("transits"),
    )
    embed.set_footer(text="Sentinelle Spatiale · ISS et Tiangong")
    await interaction.response.send_message(embed=embed, ephemeral=True)


async def cmd_aurores(interaction):
    """Les dernières alertes d'aurores (épisodes passés)."""
    if await _refuser_si_trop_rapide(interaction):
        return

    try:
        episodes = events_passes("aurores", 3)
    except Exception:
        await _erreur_bdd(interaction, "/aurores")
        return

    if not episodes:
        await interaction.response.send_message(
            "Aucun épisode d'aurores pour l'instant.", ephemeral=True
        )
        return

    embed = discord.Embed(
        title="✨ Dernières aurores",
        description="\n".join(_ligne(dt, ev) for dt, ev in episodes),
        color=_couleur("aurores"),
    )
    embed.set_footer(text="Sentinelle Spatiale · Kp et alertes passées")
    await interaction.response.send_message(embed=embed, ephemeral=True)


async def cmd_dernier(interaction, categorie: str):
    """Le dernier événement PASSÉ d'une catégorie."""
    if await _refuser_si_trop_rapide(interaction):
        return

    libelle = CATEGORIES_AFFICHEES.get(categorie, categorie)
    try:
        passes = events_passes(categorie, 1)
    except Exception:
        await _erreur_bdd(interaction, "/dernier")
        return

    if not passes:
        await interaction.response.send_message(
            f"Aucun événement passé dans **{libelle}**.", ephemeral=True
        )
        return

    dt, ev = passes[0]
    embed = discord.Embed(
        title=_titre(ev),
        description=_description_lisible(ev)[:400] or None,
        color=_couleur(categorie),
    )
    embed.add_field(
        name="Quand", value=discord.utils.format_dt(dt, "F"), inline=False)
    embed.set_footer(text=f"Dernier {libelle} enregistré")
    await interaction.response.send_message(embed=embed, ephemeral=True)


async def cmd_recherche(interaction, texte: str):
    """Recherche un événement par mot-clé (titre + description)."""
    if await _refuser_si_trop_rapide(interaction):
        return
    if len((texte or "").strip()) < 2:
        await interaction.response.send_message(
            "Donne au moins 2 caractères à chercher.", ephemeral=True
        )
        return

    try:
        trouves = rechercher(texte, 5)
    except Exception:
        await _erreur_bdd(interaction, "/recherche")
        return

    if not trouves:
        await interaction.response.send_message(
            f"Aucun événement ne contient « {texte} ».", ephemeral=True
        )
        return

    lignes = []
    for ev in trouves:
        dt = _date_aware(ev.get("date_evenement"))
        prefixe = f"**{discord.utils.format_dt(dt, 'R')}** — " if dt else ""
        lignes.append(f"{prefixe}{_titre(ev)}")
    embed = discord.Embed(
        title=f"🔎 « {texte} » — {len(trouves)} résultat(s)",
        description="\n".join(lignes),
        color=0x5DA9E9,
    )
    embed.set_footer(text="Résultats de la recherche")
    await interaction.response.send_message(embed=embed, ephemeral=True)


async def cmd_stats(interaction):
    """Les chiffres de la Sentinelle (BDD, messages du jour, taille)."""
    if await _refuser_si_trop_rapide(interaction):
        return
    try:
        stats = statistiques()
    except Exception:
        await _erreur_bdd(interaction, "/stats")
        return

    top = "\n".join(
        f"`{categorie:<15}` {nombre:>4}"
        for categorie, nombre in stats["par_categorie"][:8]
    ) or "—"
    taille_mo = stats["taille_octets"] / (1024 * 1024)
    embed = discord.Embed(
        title="📊 Sentinelle en chiffres",
        color=0x5DA9E9,
    )
    embed.add_field(name="Événements en base", value=str(stats["total_events"]), inline=True)
    embed.add_field(name="Messages aujourd'hui", value=str(stats["messages_aujourdhui"]), inline=True)
    embed.add_field(name="Taille BDD", value=f"{taille_mo:.1f} Mo", inline=True)
    embed.add_field(name="Répartition", value=top, inline=False)
    dernier = _date_aware(stats["dernier_message"])
    if dernier:
        embed.set_footer(
            text=(
                "Dernier envoi : "
                f"{vers_paris(dernier).strftime('%d/%m/%Y %H:%M')} "
                "(heure de Paris)"
            )
        )
    await interaction.response.send_message(embed=embed, ephemeral=True)


async def cmd_sante(interaction):
    """Modules + ponts SWPC/public (même collecte locale que la veille 10h/22h)."""
    if await _refuser_si_trop_rapide(interaction):
        return

    try:
        from sentinelle.modules.veille import veille_service

        etat = veille_service.collecter_etat_sante()
    except Exception:
        await _erreur_bdd(interaction, "/sante")
        return

    modules = etat.get("modules") or []
    en_retard = [m for m in modules if m[2]]
    echecs = etat.get("echecs") or {}
    maintenant = datetime.now(timezone.utc)

    lignes = []
    if en_retard:
        lignes = [f"⚠️ `{m[0]}` — dernier passage : {m[1] or 'jamais'}" for m in en_retard[:8]]
    else:
        lignes = ["✅ Tous les modules ont tourné dans les temps."]
    if echecs:
        lignes.append("")
        lignes.append(
            "Échecs consécutifs : "
            + ", ".join(f"`{module}` ×{n}" for module, n in list(echecs.items())[:6])
        )

    embed = discord.Embed(
        title="🩺 Santé de la Sentinelle",
        description="\n".join(lignes),
        color=0xF1C40F if (en_retard or echecs) else 0x2ECC71,
    )
    embed.add_field(
        name="Modules suivis", value=f"{len(modules)} actif(s)", inline=True
    )
    embed.add_field(
        name="En retard", value=str(len(en_retard)), inline=True
    )

    ponts = etat.get("ponts") or {}
    swpc = ponts.get("swpc") or {}
    if swpc:
        prefixe = "⚠️ " if swpc.get("en_retard") else ""
        embed.add_field(
            name="📡 Pont SWPC",
            value=(
                f"**Dernier fetch** : {prefixe}{_age_paris(swpc.get('dernier_fetch'), maintenant)}\n"
                f"**Alertes vues** : {swpc.get('alertes_vues', 0)}\n"
                f"**Dernier message** : {_message_court(swpc.get('dernier_message'), maintenant)}"
            ),
            inline=False,
        )

    public = ponts.get("public") or {}
    if public:
        curseur = int(public.get("curseur", -1))
        dernier_id = int(public.get("dernier_id", 0))
        if curseur < 0:
            curseur_txt = "non amorcé (premier passage à venir)"
        elif public.get("a_jour"):
            curseur_txt = f"{curseur} / {dernier_id} — ✅ à jour"
        else:
            curseur_txt = f"{curseur} / {dernier_id} — {dernier_id - curseur} à examiner"
        brute = public.get("digest_semaine")
        semaine = niveaux.libelle_semaine(brute) if brute else "—"
        if not public.get("digest_configure"):
            digest_txt = f"{semaine} — non configuré (webhook public absent)"
        elif public.get("digest_traite"):
            digest_txt = f"{semaine} — traitée"
        else:
            digest_txt = f"{semaine} — en attente"
            marquee = public.get("digest_semaine_marquee")
            if marquee and marquee != brute:
                digest_txt += f" (dernière traitée : {niveaux.libelle_semaine(marquee)})"
        etat_public = "active" if public.get("configure") else "aucun webhook public"
        embed.add_field(
            name="🌍 Curseur public",
            value=(
                f"**Configuration** : {etat_public}\n"
                f"**Curseur temps réel** : {curseur_txt}\n"
                f"**Dernier message** : {_message_court(public.get('dernier_message'), maintenant)}\n"
                f"**Digest** : {digest_txt}"
            ),
            inline=False,
        )
    embed.set_footer(text="Calcul local, identique au battement de 10h/22h")
    await interaction.response.send_message(embed=embed, ephemeral=True)


def _environnement_interaction(interaction) -> str:
    """#tests → environnement de test ; partout ailleurs → production."""
    salon_id = int(
        getattr(interaction, "channel_id", None)
        or getattr(getattr(interaction, "channel", None), "id", 0)
        or 0
    )
    return salons_staff.environnement_pour_salon(salon_id)


async def cmd_niveau(interaction):
    """Affiche le niveau, la progression et le gain de la semaine."""
    if await _refuser_si_trop_rapide(interaction):
        return
    environnement = _environnement_interaction(interaction)
    try:
        etat = niveaux.stats_membre(
            interaction.user.id,
            _nom_utilisateur(interaction),
            environnement=environnement,
        )
    except Exception:
        await _erreur_bdd(interaction, "/niveau")
        return

    embed = discord.Embed(
        title=f"{etat['titre']} · Niveau {etat['niveau']}",
        description=(
            f"**{etat['xp']} XP** au total · "
            f"**{etat.get('xp_semaine', 0)} XP** cette semaine"
        ),
        color=0x5DA9E9,
    )
    if environnement == "test":
        embed.description = "🧪 **Mode test — ces compteurs ne comptent pas.**\n" + embed.description
    embed.add_field(
        name="Progression", value=_progression_txt(etat), inline=False
    )
    embed.add_field(
        name="✨ Éclats", value=f"**{etat.get('eclats', 0)}**", inline=True
    )
    embed.add_field(
        name="⏳ Aujourd'hui",
        value=(
            f"**{etat.get('xp_jour_plafonne', 0)} / 200 XP** "
            f"({etat.get('plafond_pourcentage', 0)} %)"
        ),
        inline=True,
    )
    if etat.get("rang"):
        embed.add_field(
            name="Classement", value=f"**#{etat['rang']}**", inline=True
        )
    role_nom = _role_niveau_visible(interaction, etat["niveau"])
    if role_nom:
        embed.add_field(name="🎖️ Rôle de niveau", value=role_nom, inline=True)
    embed.set_footer(text="Gagne de l'XP en participant")
    await interaction.response.send_message(embed=embed, ephemeral=True)
    # Resynchronise un membre qui consulte son niveau après une montée
    # ancienne ou un échec d'attribution du rôle. Jamais en mode test.
    if environnement == "prod":
        await _attribuer_role_niveau(interaction, etat["niveau"])


async def cmd_profil(interaction, membre=None):
    """Profil PRIVÉ : niveau, titre, XP, Éclats, rang et progression.

    La réponse est éphémère, pour l'auteur uniquement. Le quota horaire a
    été supprimé (demande 15/11), mais le throttle commun de 3 s continue
    de protéger la commande contre un martèlement. Lecture BDD seule, sans
    effet de bord ni envoi public.
    """
    # Demande 15/11 : plus de quota horaire dédié ; le throttle commun
    # reste la seule protection, comme pour toutes les autres commandes.
    if await _refuser_si_trop_rapide(interaction):
        return
    cible = membre or interaction.user
    if getattr(cible, "bot", False):
        await interaction.response.send_message(
            "Les profils des bots n'ont pas de progression. ", ephemeral=True
        )
        return
    environnement = _environnement_interaction(interaction)
    nom = (
        getattr(cible, "display_name", None)
        or getattr(cible, "global_name", None)
        or getattr(cible, "name", None)
        or "Membre"
    )
    try:
        etat = niveaux.stats_membre(cible.id, nom, environnement=environnement)
    except Exception:
        await _erreur_bdd(interaction, "/profil")
        return

    embed = discord.Embed(
        title=f"👤 Profil de {discord.utils.escape_markdown(str(nom))}",
        description=(
            f"**Niveau {etat['niveau']} — {etat['titre']}**\n"
            f"**{etat['xp']} XP** · **{etat.get('eclats', 0)} ✨**"
        ),
        color=0x5DA9E9,
    )
    if environnement == "test":
        embed.description = "🧪 **Mode test — compteurs isolés.**\n" + embed.description
    embed.add_field(
        name="Progression", value=_progression_txt(etat), inline=False
    )
    if etat.get("rang"):
        embed.add_field(
            name="🏆 Classement général", value=f"**#{etat['rang']}**", inline=True
        )
    embed.add_field(
        name="📈 Cette semaine",
        value=f"**{etat.get('xp_semaine', 0)} XP**",
        inline=True,
    )
    embed.add_field(
        name="⏳ Aujourd'hui",
        value=(
            f"**{etat.get('xp_jour_plafonne', 0)} / 200 XP** "
            f"({etat.get('plafond_pourcentage', 0)} %)"
        ),
        inline=True,
    )
    role_nom = roles_publics.role_pour_niveau(etat["niveau"])
    if role_nom:
        embed.add_field(name="🎖️ Rôle", value=role_nom, inline=True)
    badge = boutique.badge_nom(etat.get("badge"))
    if badge:
        embed.add_field(name="🏅 Badge équipé", value=badge, inline=True)
    embed.set_footer(text="Profil privé · visible uniquement par toi")
    await interaction.response.send_message(embed=embed, ephemeral=True)


async def cmd_test_reset(interaction):
    """Efface l'XP et les Éclats de test. Réservé aux Admins."""
    perms = getattr(getattr(interaction, "user", None), "guild_permissions", None)
    role_admin = any(
        getattr(role, "name", None) == roles_publics.ROLE_ADMIN
        for role in getattr(getattr(interaction, "user", None), "roles", [])
    )
    if not (role_admin or getattr(perms, "administrator", False)):
        await interaction.response.send_message(
            "⛔ Cette commande n'est pas disponible.", ephemeral=True
        )
        return
    if await _refuser_si_trop_rapide(interaction):
        return
    try:
        supprimees = niveaux.reinitialiser_environnement_test()
    except Exception:
        await _erreur_bdd(interaction, "/test_reset")
        return
    await interaction.response.send_message(
        f"🧪 Session de test effacée : **{supprimees}** gain(s) supprimé(s). "
        "Les XP et Éclats de production n'ont pas bougé.",
        ephemeral=True,
    )


async def cmd_classement(interaction):
    """Top 10 des membres par XP."""
    if await _refuser_si_trop_rapide(interaction):
        return
    try:
        top = niveaux.classement(10)
    except Exception:
        await _erreur_bdd(interaction, "/classement")
        return

    if not top:
        await interaction.response.send_message(
            "Personne n'a encore gagné d'XP. Envoie un message ou utilise "
            "une commande pour ouvrir le classement !",
            ephemeral=True,
        )
        return

    medailles = {1: "🥇", 2: "🥈", 3: "🥉"}
    lignes = []
    for etat in top:
        prefixe = medailles.get(etat["rang"], f"`{etat['rang']:>2}.`")
        nom = discord.utils.escape_markdown(str(etat["nom"]))
        lignes.append(
            f"{prefixe} **{nom}** — niveau {etat['niveau']} "
            f"({etat['xp']} XP)"
        )
    embed = discord.Embed(
        title="🏆 Classement de la communauté",
        description="\n".join(lignes),
        color=0xF1C40F,
    )
    embed.set_footer(text="Top 10 de la communauté")
    await interaction.response.send_message(embed=embed, ephemeral=True)


async def cmd_daily(interaction):
    """Récompense quotidienne : XP, Éclats et série."""
    if await _refuser_si_trop_rapide(interaction):
        return
    environnement = _environnement_interaction(interaction)
    nom = _nom_utilisateur(interaction)
    try:
        resultat = daily.reclamer(
            interaction.user.id, nom, environnement=environnement
        )
        # Une quête « daily » peut se terminer avec ce clic.
        recompenses = quetes.verifier_et_recompenser(
            interaction.user.id, nom, environnement=environnement
        )
        recompenses_event = await _verifier_evenement_membre(
            interaction, nom, environnement
        )
        etat = niveaux.stats_membre(
            interaction.user.id, nom, environnement=environnement
        )
    except Exception:
        await _erreur_bdd(interaction, "/daily")
        return

    if resultat["deja"]:
        embed = discord.Embed(
            title="📅 Daily déjà réclamé",
            description=(
                "Tu as déjà pris ta récompense aujourd'hui. "
                "Reviens après minuit, heure de Paris."
            ),
            color=0xF1C40F,
        )
        embed.add_field(
            name="🔥 Série", value=f"**{resultat['serie']} jour(s)**", inline=True
        )
        embed.add_field(
            name="📅 Prochain gain",
            value=f"**+{resultat['prochain_xp']} XP** et **+5 ✨**",
            inline=True,
        )
    else:
        embed = discord.Embed(
            title="📅 Daily réclamé !",
            description=(
                f"**+{resultat['xp_gagne']} XP** et **+{resultat['eclats']} ✨** "
                "viennent d'être ajoutés à ton profil."
            ),
            color=0x2ECC71,
        )
        if resultat.get("plafonne"):
            embed.description += (
                "\n-# Plafond quotidien atteint : le gain XP est réduit, "
                "mais la série et les Éclats sont conservés."
            )
        embed.add_field(
            name="🔥 Série", value=f"**{resultat['serie']} jour(s)**", inline=True
        )
        embed.add_field(
            name="📅 Demain",
            value=f"**+{resultat['prochain_xp']} XP** si tu continues",
            inline=True,
        )
    embed.add_field(
        name="✨ Solde", value=f"**{etat.get('eclats', 0)} Éclats**", inline=True
    )
    if environnement == "test":
        embed.description = "🧪 **Mode test — compteurs isolés.**\n" + (embed.description or "")
    if recompenses:
        embed.add_field(
            name="🎁 Quête terminée",
            value="\n".join(
                f"**{r['quete']['titre']}** — +{r['gagne']} XP, +{r['eclats']} ✨"
                for r in recompenses
            ),
            inline=False,
        )
    evenements_affiches = [
        r for r in recompenses_event if not r.get("reparation")
    ]
    if evenements_affiches:
        embed.add_field(
            name="🎪 Événement terminé",
            value="\n".join(
                f"**{r['evenement']['nom']}** — +{r['gagne']} XP, +{r['eclats']} ✨"
                for r in evenements_affiches
            ),
            inline=False,
        )
    embed.set_footer(text="Réinitialisation à minuit, heure de Paris")
    await interaction.response.send_message(embed=embed, ephemeral=True)
    await _annoncer_quetes_publiques(interaction, nom, recompenses, environnement)
    if environnement == "prod":
        await _annoncer_paliers(
            interaction,
            [resultat.get("etat_gain")]
            + [r.get("etat") for r in recompenses]
            + [r.get("etat") for r in recompenses_event],
            environnement,
        )
        await _attribuer_role_niveau(interaction, etat["niveau"])


async def cmd_quiz(interaction):
    """Affiche les questions personnalisées du jour et les boutons."""
    if await _refuser_si_trop_rapide(interaction):
        return
    environnement = _environnement_interaction(interaction)
    try:
        etat = quiz.etat_quiz(
            interaction.user.id, environnement=environnement
        )
    except Exception:
        await _erreur_bdd(interaction, "/quiz")
        return

    if not etat["total"]:
        suite = (
            "🏆 Tu as maîtrisé toutes les questions disponibles. "
            "De nouvelles questions arriveront avec la banque IA."
        )
    elif not etat["restant"]:
        suite = "✅ Tu as répondu à toutes les questions du jour."
    else:
        suite = f"⏳ Il te reste **{etat['restant']}** question(s)."
    embed = discord.Embed(
        title=f"🧠 Quiz du jour — {etat['score']}/{etat['total']}",
        description=(
            "**5 XP par bonne réponse** et **+5 XP** si tu fais un "
            "sans-faute. Aucune pénalité.\n"
            "Les questions réussies ne reviennent plus ; les questions "
            "ratées reviennent après 3 jours.\n"
            + suite
        ),
        color=0x9B59B6,
    )
    if environnement == "test":
        embed.description = "🧪 **Mode test — compteurs isolés.**\n" + embed.description
    niveaux_difficulte = {
        "decouverte": "🟢 Découverte",
        "intermediaire": "🟡 Intermédiaire",
        "avance": "🔴 Avancé",
    }
    for index, question in enumerate(etat["questions"], start=1):
        lignes = []
        for choix_index, choix in enumerate(question["choix"]):
            marque = "▫️"
            if question["choix_donne"] is not None:
                if choix_index == question["bonne"]:
                    marque = "✅"
                elif choix_index == question["choix_donne"]:
                    marque = "❌"
            lignes.append(
                f"{marque} **{quiz.LETTRES[choix_index]}** {choix}"
            )
        if question.get("explication"):
            lignes.append(f"-# {question['explication']}")
        niveau = niveaux_difficulte.get(question.get("difficulte"))
        titre = f"Q{index}" + (f" · {niveau}" if niveau else "")
        embed.add_field(
            name=f"{titre} · {question['question']}",
            value="\n".join(lignes),
            inline=False,
        )
    embed.set_footer(text="Quiz renouvelé chaque jour à minuit (Paris)")
    vue = quiz.VueQuiz(len(etat["questions"])) if etat["restant"] else None
    await interaction.response.send_message(
        embed=embed, view=vue, ephemeral=True
    )


async def cmd_quetes(interaction):
    """Quêtes hebdomadaire et mensuelle, avec progression et récompenses."""
    if await _refuser_si_trop_rapide(interaction):
        return
    environnement = _environnement_interaction(interaction)
    nom = _nom_utilisateur(interaction)
    try:
        recompenses = quetes.verifier_et_recompenser(
            interaction.user.id, nom, environnement=environnement
        )
        recompenses_event = await _verifier_evenement_membre(
            interaction, nom, environnement
        )
        etat = quetes.etat_quetes(
            interaction.user.id, environnement=environnement
        )
    except Exception:
        await _erreur_bdd(interaction, "/quetes")
        return

    embed = discord.Embed(
        title="🎯 Quêtes de la station",
        description=(
            f"{quetes.libelle_periode(etat)}\n"
            "Une quête hebdomadaire, une mensuelle — et parfois un bonus "
            "extrême. "
            "Les récompenses sont **hors plafond quotidien**."
        ),
        color=0xE67E22,
    )
    if environnement == "test":
        embed.description = "🧪 **Mode test — compteurs isolés.**\n" + embed.description
    for element in etat["quetes"]:
        quete = element["quete"]
        if element["recompensee"]:
            statut = "✅ Récompense déjà reçue"
        elif element["complete"]:
            statut = "🎁 Récompense versée"
        else:
            statut = "⏳ En cours"
        prefixe = quetes.prefixe_portee(element["portee"])
        embed.add_field(
            name=f"{prefixe} · {quetes.titre_avec_difficulte(quete)}",
            value=(
                f"{quetes.description_avec_objectif(quete)}\n"
                f"`{quetes.barre(element['progression'], element['objectif'])}` "
                f"**{min(element['progression'], element['objectif'])}**"
                f"/{element['objectif']}\n"
                f"🎁 **{quete['xp']} XP + {quete['eclats']} ✨** · {statut}"
                + (
                    "\n🛠️ **Sélection de l'équipe**"
                    if element.get("selection_source") == quetes.SOURCE_ADMIN
                    else ""
                )
            ),
            inline=False,
        )
    if recompenses:
        embed.add_field(
            name="🎉 Récompense automatique",
            value="\n".join(
                f"**{r['quete']['titre']}** — +{r['gagne']} XP, +{r['eclats']} ✨"
                for r in recompenses
            ),
            inline=False,
        )
    evenements_affiches = [
        r for r in recompenses_event if not r.get("reparation")
    ]
    if evenements_affiches:
        embed.add_field(
            name="🎪 Événement terminé",
            value="\n".join(
                f"**{r['evenement']['nom']}** — +{r['gagne']} XP, +{r['eclats']} ✨"
                for r in evenements_affiches
            ),
            inline=False,
        )
    embed.set_footer(
        text="Nouvelles quêtes chaque lundi et chaque début de mois · "
             "bonus extrême certains lundis"
    )
    await interaction.response.send_message(embed=embed, ephemeral=True)
    await _annoncer_quetes_publiques(interaction, nom, recompenses, environnement)
    if environnement == "prod":
        etat_final = niveaux.stats_membre(interaction.user.id, nom)
        await _annoncer_paliers(
            interaction,
            [r.get("etat") for r in recompenses]
            + [r.get("etat") for r in recompenses_event],
            environnement,
        )
        await _attribuer_role_niveau(interaction, etat_final["niveau"])


async def cmd_quetes_staff_etat(interaction):
    """Affiche les sélections courante et suivante, et l'échéance du basculement."""
    if await _refuser_si_pas_staff(interaction):
        return
    if await _refuser_si_trop_rapide(interaction):
        return
    environnement = _environnement_interaction(interaction)
    try:
        etat = quetes.etat_staff(environnement=environnement)
    except Exception:
        await _erreur_bdd(interaction, "/quetes_staff etat")
        return
    await interaction.response.send_message(
        embed=quetes.embed_etat_staff(etat), ephemeral=True
    )


async def cmd_quetes_staff_choisir(interaction, portee: str, quete_id: str):
    """Programme une quête pour la période suivante, jusqu'au basculement."""
    if await _refuser_si_pas_staff(interaction):
        return
    if await _refuser_si_trop_rapide(interaction):
        return
    environnement = _environnement_interaction(interaction)
    try:
        resultat = quetes.choisir(
            portee,
            quete_id,
            environnement=environnement,
            choisie_par=_nom_utilisateur(interaction),
        )
    except Exception:
        await _erreur_bdd(interaction, "/quetes_staff choisir")
        return
    if not resultat.get("ok"):
        await interaction.response.send_message(
            f"❌ {resultat.get('erreur', 'Sélection impossible.')}",
            ephemeral=True,
        )
        return
    await interaction.response.send_message(
        f"✅ **{resultat['quete']['titre']}** programmée pour "
        f"{quetes.libelle_cle_periode(portee, resultat['periode'])}.\n"
        f"Échéance de validation : **{quetes.echeance_libelle(resultat['echeance'])}**.",
        ephemeral=True,
    )


async def cmd_quetes_staff_rafraichir(interaction):
    """Force le rafraîchissement du panneau public, sans créer de doublon."""
    if await _refuser_si_pas_staff(interaction):
        return
    if await _refuser_si_trop_rapide(interaction):
        return
    try:
        resultat = await quetes_public.rafraichir(interaction.client)
    except Exception:
        logger.exception("Commande /quetes_staff rafraichir impossible")
        await interaction.response.send_message(
            "❌ Rafraîchissement du tableau impossible (erreur interne).",
            ephemeral=True,
        )
        return
    if not resultat.get("ok"):
        await interaction.response.send_message(
            f"❌ Tableau des quêtes non rafraîchi : {resultat.get('erreur', 'erreur inconnue')}",
            ephemeral=True,
        )
        return
    if resultat.get("cree"):
        action = "publié (aucun panneau existant)"
    elif resultat.get("edite"):
        action = "mis à jour en place"
    else:
        action = "déjà à jour, aucune édition"
    await interaction.response.send_message(
        f"✅ Tableau des quêtes {action}.\n"
        f"Message `{resultat['message_id']}` · "
        f"{quetes.libelle_periode(resultat)}.",
        ephemeral=True,
    )


async def cmd_boutique(interaction):
    """Catalogue des badges achetables en Éclats."""
    if await _refuser_si_trop_rapide(interaction):
        return
    environnement = _environnement_interaction(interaction)
    nom = _nom_utilisateur(interaction)
    try:
        etat = niveaux.stats_membre(
            interaction.user.id, nom, environnement=environnement
        )
    except Exception:
        await _erreur_bdd(interaction, "/boutique")
        return
    embed = discord.Embed(
        title="🛍️ Boutique d'Éclats",
        description=boutique.texte_catalogue(int(etat.get("eclats", 0))),
        color=0xF39C12,
    )
    if environnement == "test":
        embed.description = "🧪 **Mode test — compteurs isolés.**\n" + embed.description
    embed.set_footer(
        text="Un achat par article et par mois · badge permanent · /profil pour l'équiper"
    )
    await interaction.response.send_message(
        embed=embed, view=boutique.VueBoutique(), ephemeral=True
    )


async def cmd_saison(interaction, saison: str = None):
    """Saison active (ou historique) et avancement personnel."""
    if await _refuser_si_trop_rapide(interaction):
        return
    environnement = _environnement_interaction(interaction)
    try:
        saisons.cloturer_expirees(environnement)
        etat = saisons.etat_membre(
            interaction.user.id,
            _nom_utilisateur(interaction),
            saison=saison,
            environnement=environnement,
        )
    except Exception:
        await _erreur_bdd(interaction, "/saison")
        return
    embed = saisons.embed_etat(etat)
    vue = (
        saisons.VueSaison()
        if etat.get("saison") and etat["saison"]["statut"] == "active"
        else None
    )
    await interaction.response.send_message(embed=embed, view=vue, ephemeral=True)


async def cmd_classement_saison(interaction, saison: str = None):
    """Classement d'une saison (active par défaut)."""
    if await _refuser_si_trop_rapide(interaction):
        return
    environnement = _environnement_interaction(interaction)
    try:
        saisons.cloturer_expirees(environnement)
        cible = saisons.trouver(saison, environnement)
        if cible is None:
            await interaction.response.send_message(
                "Aucune saison active. Précise le nom d'une saison passée.",
                ephemeral=True,
            )
            return
        top = saisons.classement_saison(cible, environnement)
    except Exception:
        await _erreur_bdd(interaction, "/classement_saison")
        return
    await interaction.response.send_message(
        embed=saisons.embed_classement(cible, top), ephemeral=True
    )


async def cmd_evenement(interaction, evenement: str = None):
    """Événement actif (ou historique) et progression personnelle."""
    if await _refuser_si_trop_rapide(interaction):
        return
    environnement = _environnement_interaction(interaction)
    nom = _nom_utilisateur(interaction)
    try:
        etat = evenements.etat_membre(
            interaction.user.id, nom,
            evenement=evenement, environnement=environnement,
        )
        if etat.get("evenement") and etat["evenement"]["statut"] == "actif":
            recompenses = await _verifier_evenement_membre(
                interaction, nom, environnement
            )
            if recompenses:
                etat = evenements.etat_membre(
                    interaction.user.id, nom,
                    evenement=etat["evenement"]["id"], environnement=environnement,
                )
    except Exception:
        await _erreur_bdd(interaction, "/evenement")
        return
    embed = evenements.embed_etat(etat)
    vue = (
        evenements.VueEvenement()
        if etat.get("evenement") and etat["evenement"]["statut"] == "actif"
        else None
    )
    await interaction.response.send_message(embed=embed, view=vue, ephemeral=True)


async def cmd_saison_staff_creer(
    interaction,
    nom: str,
    date_debut: str = None,
    date_fin: str = None,
    theme: str = "",
    multiplicateur: float = 1.0,
    badge_nom: str = None,
    badge_emoji: str = "🏅",
):
    if await _refuser_si_pas_staff(interaction):
        return
    if await _refuser_si_trop_rapide(interaction):
        return
    aujourdhui = date.today()
    debut = date_debut or aujourdhui.isoformat()
    fin = date_fin or (aujourdhui + timedelta(days=42)).isoformat()
    resultat = saisons.creer(
        nom, debut, fin,
        theme=theme, multiplicateur=multiplicateur,
        badge_nom=badge_nom, badge_emoji=badge_emoji,
        cree_par=_nom_utilisateur(interaction),
        environnement=_environnement_interaction(interaction),
    )
    if not resultat.get("ok"):
        await interaction.response.send_message(
            f"❌ {resultat.get('erreur', 'Création impossible.')}", ephemeral=True
        )
        return
    await interaction.response.send_message(
        embed=saisons.embed_annonce(resultat["saison"]), ephemeral=True
    )


async def cmd_saison_staff_cloturer(interaction, saison: str = None):
    if await _refuser_si_pas_staff(interaction):
        return
    if await _refuser_si_trop_rapide(interaction):
        return
    environnement = _environnement_interaction(interaction)
    cible = saisons.trouver(saison, environnement)
    if cible is None:
        await interaction.response.send_message("Saison introuvable.", ephemeral=True)
        return
    try:
        resultat = saisons.cloturer(cible["id"], environnement=environnement)
    except Exception:
        await _erreur_bdd(interaction, "saison_staff cloturer")
        return
    if not resultat.get("ok"):
        await interaction.response.send_message(
            f"❌ {resultat.get('erreur', 'Clôture impossible.')}", ephemeral=True
        )
        return
    await interaction.response.send_message(
        f"🏁 **{resultat['saison']['nom']}** clôturée. "
        f"**{resultat['participants']}** participant(s), "
        f"**{resultat['recompenses']}** palier(s) versé(s), "
        f"**{resultat['badges']}** badge(s).",
        ephemeral=True,
    )


async def cmd_saison_staff_liste(interaction):
    if await _refuser_si_pas_staff(interaction):
        return
    if await _refuser_si_trop_rapide(interaction):
        return
    environnement = _environnement_interaction(interaction)
    active = saisons.saison_active(environnement)
    passees = saisons.saisons_passees(environnement)
    lignes = []
    if active:
        lignes.append(
            f"🟢 **{active['nom']}** — {active['date_debut']} → "
            f"{active['date_fin']} · ×{float(active['multiplicateur']):g}"
        )
    else:
        lignes.append("Aucune saison active.")
    if passees:
        lignes.append("\n**Historique**")
        lignes.extend(
            f"• {s['nom']} — {s['date_debut']} → {s['date_fin']}"
            for s in passees[:10]
        )
    await interaction.response.send_message(
        "\n".join(lignes), ephemeral=True
    )


async def _salon_annonce(interaction):
    """Salon public des annonces : #niveaux, sinon le salon courant."""
    salon_id = int(getattr(config, "SALON_NIVEAUX", 0) or 0)
    guilde = getattr(interaction, "guild", None)
    if salon_id and guilde is not None:
        salon = guilde.get_channel(salon_id)
        if salon is not None:
            return salon
    client = getattr(interaction, "client", None)
    if salon_id and client is not None:
        try:
            salon = client.get_channel(salon_id)
            if salon is not None:
                return salon
        except Exception:
            pass
    return getattr(interaction, "channel", None)


async def cmd_saison_staff_annoncer(interaction, saison: str = None):
    if await _refuser_si_pas_staff(interaction):
        return
    if await _refuser_si_trop_rapide(interaction):
        return
    environnement = _environnement_interaction(interaction)
    cible = saisons.trouver(saison, environnement)
    if cible is None:
        await interaction.response.send_message("Saison introuvable.", ephemeral=True)
        return
    salon = await _salon_annonce(interaction)
    if salon is None:
        await interaction.response.send_message(
            "Aucun salon d'annonce disponible.", ephemeral=True
        )
        return
    try:
        await salon.send(
            embed=saisons.embed_annonce(cible), view=saisons.VueSaison()
        )
    except Exception:
        logger.exception("Annonce de saison impossible")
        await interaction.response.send_message(
            "❌ Je ne peux pas publier l'annonce dans ce salon.", ephemeral=True
        )
        return
    await interaction.response.send_message(
        "✅ Annonce de saison publiée.", ephemeral=True
    )


async def cmd_evenement_staff_creer(
    interaction,
    nom: str,
    objectif: str,
    valeur: int,
    date_debut: str = None,
    date_fin: str = None,
    description: str = "",
    recompense_xp: int = 0,
    recompense_eclats: int = 0,
    role: discord.Role | None = None,
    fil: discord.Thread | None = None,
):
    if await _refuser_si_pas_staff(interaction):
        return
    if await _refuser_si_trop_rapide(interaction):
        return
    aujourdhui = date.today()
    debut = date_debut or aujourdhui.isoformat()
    fin = date_fin or (aujourdhui + timedelta(days=7)).isoformat()
    resultat = evenements.creer(
        nom, objectif, valeur, debut, fin,
        description=description,
        recompense_xp=recompense_xp,
        recompense_eclats=recompense_eclats,
        role_id=getattr(role, "id", None),
        role_nom=getattr(role, "name", None),
        fil_id=getattr(fil, "id", None),
        cree_par=_nom_utilisateur(interaction),
        environnement=_environnement_interaction(interaction),
    )
    if not resultat.get("ok"):
        await interaction.response.send_message(
            f"❌ {resultat.get('erreur', 'Création impossible.')}", ephemeral=True
        )
        return
    await interaction.response.send_message(
        embed=evenements.embed_annonce(resultat["evenement"]), ephemeral=True
    )


async def cmd_evenement_staff_demarrer(interaction, nom: str):
    if await _refuser_si_pas_staff(interaction):
        return
    if await _refuser_si_trop_rapide(interaction):
        return
    resultat = evenements.demarrer(
        nom, _environnement_interaction(interaction)
    )
    if not resultat.get("ok"):
        await interaction.response.send_message(
            f"❌ {resultat.get('erreur', 'Démarrage impossible.')}", ephemeral=True
        )
        return
    await interaction.response.send_message(
        f"🟢 **{resultat['evenement']['nom']}** est actif.", ephemeral=True
    )


async def cmd_evenement_staff_cloturer(interaction, nom: str = None):
    if await _refuser_si_pas_staff(interaction):
        return
    if await _refuser_si_trop_rapide(interaction):
        return
    environnement = _environnement_interaction(interaction)
    cible = evenements.trouver(nom, environnement)
    if cible is None:
        await interaction.response.send_message("Événement introuvable.", ephemeral=True)
        return
    try:
        resultat = evenements.cloturer(cible["id"], environnement)
        retires = await evenements.retirer_roles(
            interaction.guild, cible["id"], environnement
        )
    except Exception:
        await _erreur_bdd(interaction, "evenement_staff cloturer")
        return
    if not resultat.get("ok"):
        await interaction.response.send_message(
            f"❌ {resultat.get('erreur', 'Clôture impossible.')}", ephemeral=True
        )
        return
    await interaction.response.send_message(
        f"🏁 **{resultat['evenement']['nom']}** terminé. "
        f"**{resultat['recompenses']}** récompense(s) versée(s), "
        f"**{retires}** rôle(s) retiré(s).",
        ephemeral=True,
    )


async def cmd_evenement_staff_liste(interaction):
    if await _refuser_si_pas_staff(interaction):
        return
    if await _refuser_si_trop_rapide(interaction):
        return
    elements = evenements.liste(_environnement_interaction(interaction))
    if not elements:
        await interaction.response.send_message(
            "Aucun événement enregistré.", ephemeral=True
        )
        return
    lignes = [
        f"• **{e['nom']}** — {e['statut']} — {e['objectif_valeur']} "
        f"{evenements.METRIQUES.get(e['objectif_metric'], e['objectif_metric'])}"
        for e in elements[:15]
    ]
    await interaction.response.send_message("\n".join(lignes), ephemeral=True)


async def cmd_evenement_staff_annoncer(interaction, nom: str = None):
    if await _refuser_si_pas_staff(interaction):
        return
    if await _refuser_si_trop_rapide(interaction):
        return
    cible = evenements.trouver(nom, _environnement_interaction(interaction))
    if cible is None:
        await interaction.response.send_message("Événement introuvable.", ephemeral=True)
        return
    salon = await _salon_annonce(interaction)
    if salon is None:
        await interaction.response.send_message(
            "Aucun salon d'annonce disponible.", ephemeral=True
        )
        return
    try:
        await salon.send(
            embed=evenements.embed_annonce(cible), view=evenements.VueEvenement()
        )
    except Exception:
        logger.exception("Annonce d'événement impossible")
        await interaction.response.send_message(
            "❌ Je ne peux pas publier l'annonce dans ce salon.", ephemeral=True
        )
        return
    await interaction.response.send_message(
        "✅ Annonce d'événement publiée.", ephemeral=True
    )


async def cmd_aide(interaction):
    """Liste les commandes disponibles."""
    if await _refuser_si_trop_rapide(interaction):
        return
    embed = discord.Embed(
        title="🛰️ Commandes de la Sentinelle",
        description=(
            "**Explorer**\n"
            "`/quand <catégorie>` — le prochain événement d'une catégorie\n"
            "`/prochain [nombre]` — les prochains rendez-vous, toutes catégories\n"
            "`/dernier <catégorie>` — le dernier événement passé\n"
            "`/recherche <texte>` — chercher un événement par mot-clé\n\n"
            "**Par thème**\n"
            "`/lancements` · `/eclipses` · `/meteores` · `/cometes`\n"
            "`/geocroiseurs` · `/transit` · `/aurores` · `/apod [date]`\n\n"
            "**Progression**\n"
            "`/profil [membre]` — profil privé : niveau, XP, Éclats, rang\n"
            "`/niveau` — ton niveau, ta progression et ton XP de la semaine\n"
            "`/classement` — le top 10 de la communauté\n"
            "`/daily` — ta récompense du jour et ta série\n"
            "`/quiz` — questions personnalisées, 5 XP par bonne réponse\n"
            "`/quetes` — les quêtes hebdo et mensuelles en cours\n"
            "`/boutique` — dépenser tes Éclats en badges\n"
            "`/saison [nom]` — la saison, tes paliers et ton rang\n"
            "`/classement_saison [nom]` — le classement de la saison\n"
            "`/evenement [nom]` — l'événement actif et ta progression\n\n"
            "**Le bot**\n"
            "`/aide` — ce message\n\n"
            "Les réponses sont **privées**, sauf `/profil` qui est public."
        ),
        color=0x5DA9E9,
    )
    await interaction.response.send_message(embed=embed, ephemeral=True)


# ══════════════════════════════════════════════════════════════════
# Construction de l'arbre (séparée du client → testable sans réseau)
# ══════════════════════════════════════════════════════════════════

def _choix_categories() -> list[app_commands.Choice]:
    return [
        app_commands.Choice(name=libelle, value=cle)
        for cle, libelle in CATEGORIES_AFFICHEES.items()
    ]


def _choix_metriques() -> list[app_commands.Choice]:
    return [
        app_commands.Choice(name=libelle, value=cle)
        for cle, libelle in evenements.METRIQUES.items()
    ]


def _choix_quetes(portee: str) -> list[app_commands.Choice]:
    """Choix slash du catalogue courant — les IDs restent les slots stables.

    Les libellés sont lus au démarrage ; une génération ultérieure ne change
    pas la valeur envoyée par Discord, seulement l'affichage jusqu'au
    prochain redémarrage. `/quetes_staff etat` reste la vue de référence.
    """
    periode = quetes.periode_suivante(portee)["periode"]
    catalogue = quetes.catalogue_pour(portee, periode)
    choix = []
    for quete in catalogue:
        difficulte = quetes.libelle_difficulte(quete)
        prefixe = f"{difficulte} · " if difficulte else ""
        nom = (
            f"{prefixe}{quete['titre']} — {quete['objectif']} "
            f"{quetes.libelle_metrique(quete['metric'])}"
        )
        choix.append(
            app_commands.Choice(name=nom[:100], value=quete["id"])
        )
    return choix


def construire_arbre(client: discord.Client) -> app_commands.CommandTree:
    """Déclare les 29 commandes sur un CommandTree, sans se connecter."""
    arbre = app_commands.CommandTree(client)

    @arbre.command(name="quand", description="Prochain événement d'une catégorie")
    @app_commands.describe(categorie="La catégorie à interroger")
    @app_commands.choices(categorie=_choix_categories())
    async def quand(interaction, categorie: str):
        # `choices` fournit déjà la valeur `str` : discord.py la convertit
        # avant l'appel. Une annotation `Choice[str] | str` est REFUSÉE par
        # `_extract_parameters_from_callback` (TypeError au décorateur).
        await cmd_quand(interaction, categorie)

    @arbre.command(name="prochain", description="Les prochains rendez-vous célestes")
    @app_commands.describe(nombre="Combien d'événements afficher (1 à 10)")
    async def prochain(interaction, nombre: int = 5):
        await cmd_prochain(interaction, nombre)

    @arbre.command(name="apod", description="L'image astronomique du jour (ou d'une date)")
    @app_commands.describe(date="Date au format AAAA-MM-JJ (vide = aujourd'hui)")
    async def apod(interaction, date: str = None):
        await cmd_apod(interaction, date)

    @arbre.command(name="transit", description="Les prochains passages de l'ISS et de Tiangong")
    async def transit(interaction):
        await cmd_transit(interaction)

    @arbre.command(name="lancements", description="Les prochains tirs spatiaux")
    @app_commands.describe(nombre="Combien de lancements afficher (1 à 10)")
    async def lancements(interaction, nombre: int = 5):
        await cmd_lancements(interaction, nombre)

    @arbre.command(name="eclipses", description="Les prochaines éclipses")
    async def eclipses(interaction):
        await cmd_eclipses(interaction)

    @arbre.command(name="meteores", description="Les prochaines pluies de météores")
    async def meteores(interaction):
        await cmd_meteores(interaction)

    @arbre.command(name="cometes", description="Les comètes à venir")
    async def cometes(interaction):
        await cmd_cometes(interaction)

    @arbre.command(name="geocroiseurs", description="Les prochains passages d'astéroïdes")
    async def geocroiseurs(interaction):
        await cmd_geocroiseurs(interaction)

    @arbre.command(name="aurores", description="Les dernières alertes d'aurores")
    async def aurores(interaction):
        await cmd_aurores(interaction)

    @arbre.command(name="dernier", description="Le dernier événement passé d'une catégorie")
    @app_commands.describe(categorie="La catégorie à consulter")
    @app_commands.choices(categorie=_choix_categories())
    async def dernier(interaction, categorie: str):
        await cmd_dernier(interaction, categorie)

    @arbre.command(name="recherche", description="Recherche un événement par mot-clé")
    @app_commands.describe(texte="Un mot ou une expression (2 caractères minimum)")
    async def recherche(interaction, texte: str):
        await cmd_recherche(interaction, texte)

    @arbre.command(name="stats", description="Diagnostic interne")
    @app_commands.default_permissions(administrator=True)
    async def stats(interaction):
        await cmd_stats(interaction)

    @arbre.command(name="sante", description="Diagnostic interne")
    @app_commands.default_permissions(administrator=True)
    async def sante(interaction):
        await cmd_sante(interaction)

    @arbre.command(name="niveau", description="Ton niveau, ta progression et ton XP de la semaine")
    async def niveau(interaction):
        await cmd_niveau(interaction)

    @arbre.command(name="classement", description="Le top 10 des membres par XP")
    async def classement(interaction):
        await cmd_classement(interaction)

    @arbre.command(name="profil", description="Le profil privé d'un membre")
    @app_commands.describe(membre="Membre à consulter (toi par défaut)")
    async def profil(interaction, membre: discord.Member | None = None):
        await cmd_profil(interaction, membre)

    @arbre.command(name="daily", description="Ta récompense quotidienne et ta série")
    async def daily_cmd(interaction):
        await cmd_daily(interaction)

    @arbre.command(name="quiz", description="Questions d'astronomie personnalisées, 5 XP par bonne réponse")
    async def quiz_cmd(interaction):
        await cmd_quiz(interaction)

    @arbre.command(name="quetes", description="Les quêtes hebdomadaire et mensuelle en cours")
    async def quetes_cmd(interaction):
        await cmd_quetes(interaction)

    @arbre.command(name="boutique", description="Dépense tes Éclats en badges permanents")
    async def boutique_cmd(interaction):
        await cmd_boutique(interaction)

    @arbre.command(name="saison", description="La saison en cours et ton avancement")
    @app_commands.describe(saison="Nom d'une saison passée (vide = saison active)")
    async def saison_cmd(interaction, saison: str = None):
        await cmd_saison(interaction, saison)

    @arbre.command(name="classement_saison", description="Le classement de la saison")
    @app_commands.describe(saison="Nom d'une saison (vide = saison active)")
    async def classement_saison_cmd(interaction, saison: str = None):
        await cmd_classement_saison(interaction, saison)

    @arbre.command(name="evenement", description="L'événement actif et ta progression")
    @app_commands.describe(evenement="Nom d'un événement (vide = événement actif)")
    async def evenement_cmd(interaction, evenement: str = None):
        await cmd_evenement(interaction, evenement)

    saison_staff = app_commands.Group(
        name="saison_staff", description="Gestion des saisons (équipe)"
    )
    arbre.add_command(saison_staff)

    @saison_staff.command(name="creer", description="Ouvrir une nouvelle saison")
    @app_commands.describe(
        nom="Nom de la saison",
        date_debut="Début AAAA-MM-JJ (défaut : aujourd'hui)",
        date_fin="Fin AAAA-MM-JJ (défaut : +42 jours)",
        theme="Thème affiché",
        multiplicateur="Multiplicateur d'XP entre 1 et 5",
        badge_nom="Nom du badge du dernier palier",
        badge_emoji="Emoji du badge",
    )
    async def saison_staff_creer(
        interaction,
        nom: str,
        date_debut: str = None,
        date_fin: str = None,
        theme: str = "",
        multiplicateur: float = 1.0,
        badge_nom: str = None,
        badge_emoji: str = "🏅",
    ):
        await cmd_saison_staff_creer(
            interaction, nom, date_debut, date_fin, theme,
            multiplicateur, badge_nom, badge_emoji,
        )

    @saison_staff.command(name="cloturer", description="Clôturer une saison et verser les paliers")
    @app_commands.describe(saison="Nom de la saison (vide = saison active)")
    async def saison_staff_cloturer(interaction, saison: str = None):
        await cmd_saison_staff_cloturer(interaction, saison)

    @saison_staff.command(name="liste", description="Lister la saison active et l'historique")
    async def saison_staff_liste(interaction):
        await cmd_saison_staff_liste(interaction)

    @saison_staff.command(name="annoncer", description="Publier l'annonce d'une saison")
    @app_commands.describe(saison="Nom de la saison (vide = saison active)")
    async def saison_staff_annoncer(interaction, saison: str = None):
        await cmd_saison_staff_annoncer(interaction, saison)

    evenement_staff = app_commands.Group(
        name="evenement_staff", description="Gestion des événements (équipe)"
    )
    arbre.add_command(evenement_staff)

    @evenement_staff.command(name="creer", description="Créer un événement (brouillon)")
    @app_commands.describe(
        nom="Nom de l'événement",
        objectif="Type d'objectif mesurable",
        valeur="Valeur à atteindre",
        date_debut="Début AAAA-MM-JJ (défaut : aujourd'hui)",
        date_fin="Fin AAAA-MM-JJ (défaut : +7 jours)",
        description="Texte affiché dans l'annonce",
        recompense_xp="XP de récompense (hors plafond)",
        recompense_eclats="Éclats de récompense",
        role="Rôle temporaire remis aux membres qui atteignent l'objectif",
        fil="Fil Discord à compter pour l'objectif « fil »",
    )
    @app_commands.choices(objectif=_choix_metriques())
    async def evenement_staff_creer(
        interaction,
        nom: str,
        objectif: str,
        valeur: int,
        date_debut: str = None,
        date_fin: str = None,
        description: str = "",
        recompense_xp: int = 0,
        recompense_eclats: int = 0,
        role: discord.Role | None = None,
        fil: discord.Thread | None = None,
    ):
        await cmd_evenement_staff_creer(
            interaction, nom, objectif, valeur, date_debut, date_fin,
            description, recompense_xp, recompense_eclats, role, fil,
        )

    @evenement_staff.command(name="demarrer", description="Démarrer un événement en brouillon")
    @app_commands.describe(nom="Nom de l'événement")
    async def evenement_staff_demarrer(interaction, nom: str):
        await cmd_evenement_staff_demarrer(interaction, nom)

    @evenement_staff.command(name="cloturer", description="Clôturer et retirer les rôles temporaires")
    @app_commands.describe(nom="Nom de l'événement (vide = événement actif)")
    async def evenement_staff_cloturer(interaction, nom: str = None):
        await cmd_evenement_staff_cloturer(interaction, nom)

    @evenement_staff.command(name="liste", description="Lister les événements")
    async def evenement_staff_liste(interaction):
        await cmd_evenement_staff_liste(interaction)

    @evenement_staff.command(name="annoncer", description="Publier l'annonce d'un événement")
    @app_commands.describe(nom="Nom de l'événement (vide = événement actif)")
    async def evenement_staff_annoncer(interaction, nom: str = None):
        await cmd_evenement_staff_annoncer(interaction, nom)

    quetes_staff = app_commands.Group(
        name="quetes_staff",
        description="Tableau public et sélections de quêtes (équipe)",
    )
    arbre.add_command(quetes_staff)

    @quetes_staff.command(
        name="etat",
        description="Voir les quêtes en cours, la sélection suivante et l'échéance",
    )
    async def quetes_staff_etat(interaction):
        await cmd_quetes_staff_etat(interaction)

    @quetes_staff.command(
        name="choisir_hebdo",
        description="Choisir la quête hebdomadaire de la semaine suivante",
    )
    @app_commands.describe(quete="Quête hebdomadaire à programmer")
    @app_commands.choices(quete=_choix_quetes("hebdo"))
    async def quetes_staff_choisir_hebdo(interaction, quete: str):
        await cmd_quetes_staff_choisir(interaction, "hebdo", quete)

    @quetes_staff.command(
        name="choisir_mensuel",
        description="Choisir la quête mensuelle du mois suivant",
    )
    @app_commands.describe(quete="Quête mensuelle à programmer")
    @app_commands.choices(quete=_choix_quetes("mensuel"))
    async def quetes_staff_choisir_mensuel(interaction, quete: str):
        await cmd_quetes_staff_choisir(interaction, "mensuel", quete)

    @quetes_staff.command(
        name="rafraichir",
        description="Mettre à jour le panneau public des quêtes en place",
    )
    async def quetes_staff_rafraichir(interaction):
        await cmd_quetes_staff_rafraichir(interaction)

    @arbre.command(name="test_reset", description="Outil de maintenance")
    @app_commands.default_permissions(administrator=True)
    async def test_reset(interaction):
        await cmd_test_reset(interaction)

    @arbre.command(name="aide", description="Liste les commandes de la Sentinelle")
    async def aide(interaction):
        await cmd_aide(interaction)

    return arbre


# ══════════════════════════════════════════════════════════════════
# Cycle de vie du bot
# ══════════════════════════════════════════════════════════════════

class BotCommandes:
    """Gateway dédiée aux commandes, dans un thread daemon.

    Pourquoi un thread : `run_scheduler` est SYNCHRONE (boucle `sleep 60`).
    `client.run()` bloque et crée sa propre event loop → il lui faut un
    thread à lui. `daemon=True` : il meurt avec le process, jamais de
    gateway orpheline après un kill systemd.
    """

    def __init__(self):
        self._thread: threading.Thread | None = None
        self._client: discord.Client | None = None
        # `on_ready` est rappelé à CHAQUE reconnexion : sans ce flag, un
        # hoquet réseau re-synchroniserait l'arbre (rate limit Discord).
        self._synchronise = False

    def actif(self) -> bool:
        """Vrai si le token ET l'id du serveur sont configurés."""
        return bool(config.DISCORD_TOKEN) and int(config.DISCORD_GUILD_ID or 0) > 0

    def demarrer(self) -> bool:
        """Lance la gateway en tâche de fond. Jamais bloquant, jamais fatal.

        Retourne True si le démarrage a été tenté.
        """
        if not self.actif():
            etat_gateway_mod.configurer(False)
            logger.info(
                "Commandes slash désactivées (DISCORD_TOKEN ou DISCORD_GUILD_ID absent)"
            )
            return False
        if self._thread is not None and self._thread.is_alive():
            return True

        etat_gateway_mod.configurer(True)
        self._thread = threading.Thread(
            target=self._boucle, name="sentinelle-commandes", daemon=True
        )
        self._thread.start()
        logger.info("🛰️ Commandes slash : gateway de commandes démarrée")
        return True

    def _boucle(self) -> None:
        """Corps du thread : connexion + sync, avec erreurs explicites."""
        # `members` est un intent PRIVILÉGIÉ : on ne le demande que si la
        # bienvenue est configurée, et on se replie SANS lui si le portail
        # ne l'a pas activé. Sans ce repli, un oubli dans le Developer
        # Portal tuerait la gateway des commandes slash.
        tentatives = (True, False) if config.SALON_BIENVENUE else (False,)
        for avec_membres in tentatives:
            try:
                self._connecter(avec_membres)
                return
            except discord.PrivilegedIntentsRequired:
                logger.error(
                    "Intent SERVER MEMBERS absent du Developer Portal : "
                    "bienvenue désactivée, commandes maintenues. Coche "
                    "« Server Members Intent » puis redémarre."
                )
            except Exception:
                etat_gateway_mod.deconnectee("thread de commandes arrêté")
                logger.exception(
                    "Commandes slash : gateway interrompue (non bloquant)"
                )
                return

    def _connecter(self, avec_membres: bool) -> None:
        """Une connexion complète (bloque). Lève si Discord refuse."""
        # `Intents.none()` reste la règle : AUCUN CONTENU de message lu.
        # `guilds` est indispensable pour retrouver le serveur public et
        # y créer les rôles ; il n'est pas privilégié et ne donne accès
        # ni aux messages ni aux membres.
        intents = discord.Intents.none()
        intents.guilds = True
        # `guild_messages` est NON privilégié : il faut les ÉVÉNEMENTS de
        # message pour compter l'XP d'activité, mais pas `message_content`.
        # Le contenu reste donc vide et n'est jamais lu.
        intents.guild_messages = True
        # Réactions et vocal (15/11) : deux sources d'XP validées. Aucun
        # contenu n'est lu, aucune présence n'est demandée.
        intents.reactions = True
        intents.voice_states = True
        if avec_membres:
            # Uniquement pour `on_member_join` : le CONTENU des messages
            # n'est toujours pas lu, et aucune présence n'est demandée.
            intents.members = True
        client = discord.Client(intents=intents)
        arbre = construire_arbre(client)

        # UNE SEULE VOIE DE ROUTAGE (07/11) : `on_interaction`, ci-dessous.
        #
        # Mesuré le 07/11 : la vue persistante ET le secours pouvaient traiter
        # le même clic (callback en double → 40060, 18 PUT de rôles pour
        # `abo:tout`, 429 « Retrying in 5.77 s ») ; en attendant ensuite
        # l'acquittement de la vue, les clics étaient servis avec ~1 s de
        # retard (journal 10:08 : « Routage direct » une seconde après chaque
        # interaction). Aucun `client.add_view()` n'est fait ; tous les
        # boutons persistants dérivent de `BoutonPersistant`, qui désactive
        # aussi le stockage automatique par `send_message(view=...)` :
        # `on_interaction` reste l'unique route.
        vues = vues_persistantes()
        composants = composants_persistants(vues)
        logger.info(
            "✅ %d composant(s) routable(s) : %s",
            len(composants),
            ", ".join(sorted(custom for _, custom in composants)),
        )

        @client.event
        async def on_interaction(interaction: discord.Interaction) -> None:
            """Trace CHAQUE interaction reçue, AVANT tout routage (07/11).

            Incident du 07/11 : « SentinelleSpatiale n'a pas répondu à
            temps » sur « 🎫 Ouvrir un ticket », sans AUCUNE ligne de log.
            Impossible de trancher entre un clic jamais reçu et un clic
            reçu mais non apparié à une vue : discord.py ignore en silence
            un `custom_id` inconnu, et Discord n'attend que 3 s avant
            d'afficher l'expiration. Cette trace, posée avant tout
            routage, répond à la question au prochain clic.
            """
            try:
                donnees = interaction.data or {}
                logger.info(
                    "🎫 Interaction reçue : type=%s custom_id=%s user=%s "
                    "guilde=%s deja_acquittee=%s",
                    getattr(interaction.type, "name", interaction.type),
                    donnees.get("custom_id", "—"),
                    getattr(interaction.user, "id", "—"),
                    getattr(getattr(interaction, "guild", None), "id", "—"),
                    interaction.response.is_done(),
                )
            except Exception:
                logger.debug("Trace d'interaction impossible", exc_info=True)

            # XP d'interaction : calculé en tâche de fond pour ne jamais
            # retarder l'ACK d'un composant ou la réponse d'une commande.
            try:
                asyncio.create_task(
                    niveaux_activite.recompenser_interaction(interaction)
                )
            except Exception:
                logger.debug("XP interaction non planifiée", exc_info=True)

            try:
                await router_composant(interaction, composants)
            except Exception:
                logger.exception("Composant : callback en échec", exc_info=True)
                if not interaction.response.is_done():
                    try:
                        await interaction.response.defer(ephemeral=True)
                    except Exception:
                        logger.debug("ACK de secours impossible", exc_info=True)

        @client.event
        async def on_disconnect() -> None:
            # Sans cette ligne, une gateway tombée se manifeste UNIQUEMENT
            # par « n'a pas répondu à temps » côté Discord : le bot ignore
            # qu'il n'écoute plus (les webhooks, eux, continuent de partir).
            etat_gateway_mod.deconnectee("déconnexion signalée par discord.py")
            logger.warning(
                "🔌 Commandes : gateway déconnectée — les clics expireront "
                "tant qu'elle n'est pas rétablie"
            )

        @client.event
        async def on_resumed() -> None:
            etat_gateway_mod.connectee()
            logger.info("🔌 Commandes : gateway rétablie (session reprise)")

        @client.event
        async def on_ready():
            etat_gateway_mod.connectee()
            logger.info("🛰️ Commandes : connecté en tant que %s", client.user)
            # Boucle vocale unique (1 XP / 5 min, 2 humains minimum).
            niveaux_activite.demarrer_boucle_vocale(client)
            if self._synchronise:
                return
            for identifiant in guildes_a_synchroniser():
                guilde = discord.Object(id=identifiant)
                try:
                    arbre.copy_global_to(guild=guilde)
                    synchronisees = await arbre.sync(guild=guilde)
                    logger.info(
                        "✅ %d commande(s) synchronisée(s) sur le serveur %s",
                        len(synchronisees), identifiant,
                    )
                except Exception as exc:
                    # 403 Missing Access = bot invité sans applications.commands.
                    # On ne tue PAS la gateway : les commandes déjà publiées
                    # continuent de fonctionner, et le log dit quoi corriger.
                    logger.error(
                        "❌ Synchronisation des commandes impossible sur %s : %s "
                        "(le bot a-t-il le scope 'applications.commands' ?)",
                        identifiant, exc,
                    )
            self._synchronise = True

            # Rôles + panneau du serveur public (05/11), puis panneau de
            # tickets (07/11) — après la sync, mais EN TÂCHE DE FOND.
            #
            # Pourquoi (incident du 07/11) : ces deux installateurs enchaînent
            # des dizaines d'appels HTTP (rôles, permissions, panneaux). Les
            # attendre dans `on_ready` gelait le traitement des interactions
            # pendant les premières secondes du boot. Mesuré ce jour-là :
            # panneau tickets publié à 08:28:11, premier clic expiré en
            # « SentinelleSpatiale n'a pas répondu à temps », puis le clic de
            # 08:28:29 a créé le salon normalement — le routage était bon,
            # seule l'attente bloquait l'accusé de réception (3 s).
            async def _installer_serveur_public() -> None:
                try:
                    # Accueil NATIF (15/11) : Discord gère le screening des
                    # règles et le choix des rôles. On ne publie plus les
                    # panneaux provisoires de #rules/#roles.
                    from sentinelle.core.roles_publics import installer_natif

                    await installer_natif(client)
                except Exception:
                    logger.exception("Installation du serveur public ignorée")
                try:
                    # Les essais ne doivent jamais survivre à un redémarrage :
                    # on repart d'un environnement de test propre à chaque boot.
                    niveaux.reinitialiser_environnement_test()
                except Exception:
                    logger.exception("Purge de l'environnement de test ignorée")
                try:
                    from sentinelle.core.salons_staff import installer as installer_salons

                    await installer_salons(client)
                except Exception:
                    logger.exception("Installation des salons staff ignorée")
                try:
                    # Les salons communautaires doivent exister AVANT le
                    # guide XP et les tickets, qui lisent leurs IDs dans
                    # `config`. Réutilise un salon existant par son nom ;
                    # aucun doublon après un redémarrage.
                    from sentinelle.core.salons_publics import installer as installer_publics

                    await installer_publics(client)
                except Exception:
                    logger.exception("Installation des salons communautaires ignorée")
                try:
                    # #sondages et le vocal ne s'ouvrent qu'après les règles.
                    # Les rôles viennent d'être créés/synchronisés ci-dessus.
                    from sentinelle.core.salons_publics import (
                        installer_acces_apres_regles,
                    )

                    await installer_acces_apres_regles(client)
                except Exception:
                    logger.exception("Verrou des salons après règles ignoré")
                try:
                    from sentinelle.core.guide_niveaux import installer as installer_guide

                    await installer_guide(client)
                except Exception:
                    logger.exception("Installation du guide XP ignorée")
                try:
                    from sentinelle.core.tickets import installer as installer_tickets

                    await installer_tickets(client)
                except Exception:
                    logger.exception("Installation des tickets ignorée")
                try:
                    # Le panneau des quêtes est durable : il est rafraîchi au
                    # boot puis chaque jour à 00:05 Paris. Le boot est explicite
                    # car `tasks.loop(time=...)` attend la prochaine occurrence.
                    await quetes_public.installer(client)
                except Exception:
                    logger.exception("Rafraîchissement du tableau des quêtes ignoré")
                try:
                    # La sélection de la saison suivante suit le même modèle :
                    # un message durable dans #admin, rafraîchi au boot puis
                    # chaque jour à 00:02 Paris.
                    from sentinelle.core import saisons_public

                    await saisons_public.installer(client)
                except Exception:
                    logger.exception("Sélection de la saison suivante ignorée")

            asyncio.create_task(_installer_serveur_public())

        @client.event
        async def on_message(message):
            # XP d'activité : événement de message, SANS contenu (l'intent
            # privilégié `message_content` n'est pas demandé). Les messages
            # des bots et du salon d'annonces sont filtrés dans le module.
            try:
                await niveaux_activite.recompenser_message(message)
            except Exception:
                logger.exception("XP message : erreur ignorée")

        @client.event
        async def on_raw_reaction_add(payload):
            # Réaction reçue : +1 XP à l'auteur, 1 fois par personne et par
            # jour, plafond 10/jour. Aucun contenu de message n'est lu.
            try:
                await niveaux_activite.recompenser_reaction(client, payload)
            except Exception:
                logger.exception("XP réaction : erreur ignorée")

        @client.event
        async def on_raw_message_delete(payload):
            # Trace minimale des suppressions communautaires (P10-B). Aucun
            # contenu n'est lu : uniquement les identifiants fournis par
            # Discord, pour permettre une enquête sur BUG-002.
            try:
                from sentinelle.core import journal_suppressions

                journal_suppressions.enregistrer_suppression_gateway(payload)
            except Exception:
                logger.exception("Trace de suppression : erreur ignorée")

        @client.event
        async def on_raw_bulk_message_delete(payload):
            try:
                from sentinelle.core import journal_suppressions

                journal_suppressions.enregistrer_suppressions_groupees(payload)
            except Exception:
                logger.exception("Trace de suppression groupée : erreur ignorée")

        @client.event
        async def on_member_update(before, after):
            # Acceptation du screening natif : Discord passe `pending` à
            # False sans attribuer de rôle. On pose `✅ Membre` pour ouvrir
            # #sondages et le vocal (17/11/2026), sans bloquer la gateway.
            if getattr(after, "pending", None) is not False:
                return
            try:
                from sentinelle.core.roles_publics import attribuer_role_membre

                await attribuer_role_membre(after)
            except Exception:
                logger.exception("Rôle après acceptation des règles ignoré")

        @client.event
        async def on_member_join(member):
            # Bienvenue discrète dans #on-discute (05/11). Jamais
            # bloquant : une erreur ici ne doit pas couper la gateway.
            try:
                from sentinelle.core.bienvenue import souhaiter_bienvenue

                await souhaiter_bienvenue(member)
            except Exception:
                logger.exception("Bienvenue : erreur ignorée")

        self._client = client
        client.run(config.DISCORD_TOKEN)

    def etat_connexion(self, maintenant=None) -> dict:
        """État de la gateway pour le watchdog, sans secret ni URL.

        Les événements discord.py restent la source principale. La lecture
        de `is_ready()`/`is_closed()` couvre le cas où un callback aurait
        été manqué (thread mort, client fermé) : elle ne déclenche aucune
        reconnexion et ne remplace pas la boucle native de discord.py.
        """
        if not self.actif():
            return {
                "configuree": False,
                "connectee": False,
                "durable": False,
                "deconnectee_depuis_s": 0,
            }

        client = self._client
        try:
            if client is not None:
                if client.is_closed():
                    etat_gateway_mod.deconnectee("client fermé")
                elif client.is_ready() and not etat_gateway_mod.etat(maintenant)["connectee"]:
                    etat_gateway_mod.connectee(maintenant)
        except Exception:
            logger.debug("Lecture de l'état gateway impossible", exc_info=True)
        return etat_gateway_mod.etat(maintenant)

    def arreter(self) -> None:
        """Ferme la gateway si elle tourne (arrêt propre / tests)."""
        etat_gateway_mod.deconnectee("arrêt demandé")
        client = self._client
        if client is not None and not client.is_closed():
            try:
                import asyncio

                asyncio.run(client.close())
            except Exception:
                logger.debug("Fermeture de la gateway de commandes ignorée", exc_info=True)
        self._client = None


async def router_composant(interaction, composants) -> bool:
    """Route un composant une seule fois, via le registre direct.

    Les vues ne sont pas enregistrées avec `client.add_view()` ; en plus,
    les boutons persistants désactivent leur dispatch automatique. Ce
    routeur est donc leur SEUL chemin. Il ne saute jamais un quiz sous
    prétexte que l'interaction est déjà acquittée : `BoutonQuiz.callback()`
    annonce d'abord le palier, puis évite simplement un second ACK.

    Retourne True si un callback a été appelé.
    """
    if getattr(interaction.type, "value", interaction.type) != (
        discord.InteractionType.component.value
    ):
        return False
    custom_id = (interaction.data or {}).get("custom_id")
    cle = (2, custom_id)
    item = composants.get(cle)
    if item is None:
        return False

    est_quiz = str(custom_id or "").startswith("quiz:")
    deja_acquittee = interaction.response.is_done()
    if deja_acquittee and not est_quiz:
        return False
    logger.info(
        "🎫 Routage unique : %s%s",
        custom_id,
        " (déjà acquittée)" if deja_acquittee else "",
    )
    await item.callback(interaction)
    return True


def vues_persistantes() -> list:
    """Instancie les vues persistantes (`timeout=None`) de la gateway.

    Source UNIQUE du registre `composants_persistants()` : ces vues fournissent
    les `custom_id` routés par `on_interaction`. Les panneaux d'abonnements
    (#roles) et de règles (#rules) ont été restaurés le 15/11/2026 à la
    demande de l'utilisateur : leurs boutons doivent rester routés, sinon les
    messages restaurés seraient visuellement présents mais morts.
    """
    vues = []
    try:
        from sentinelle.core.tickets import PanneauTickets, VueTicket

        vues.extend((PanneauTickets(), VueTicket()))
        logger.info("✅ Vues tickets enregistrées (ouverture + clôture)")
    except Exception:
        logger.exception("Tickets : vues non enregistrées")
    try:
        from sentinelle.core.roles_publics import PanneauAbonnements, PanneauRegles

        vues.extend((PanneauAbonnements(), PanneauRegles()))
        logger.info("✅ Vues abonnements + règles enregistrées")
    except Exception:
        logger.exception("Panneaux rôles/règles : vues non enregistrées")
    try:
        vues.extend((quiz.VueQuiz(), boutique.VueBoutique()))
        logger.info("✅ Vues quiz + boutique prêtes (quiz en routage direct)")
    except Exception:
        logger.exception("Quiz/boutique : vues non enregistrées")
    try:
        vues.extend((saisons.VueSaison(), evenements.VueEvenement()))
        logger.info("✅ Vues saison + événement enregistrées")
    except Exception:
        logger.exception("Saison/événement : vues non enregistrées")
    try:
        from sentinelle.core.quetes_public import VueSelectionQuetes

        vues.append(VueSelectionQuetes())
        logger.info("✅ Vue sélection des quêtes enregistrée")
    except Exception:
        logger.exception("Quêtes : vue de sélection non enregistrée")
    try:
        from sentinelle.core.saisons_public import VueSelectionSaison

        vues.append(VueSelectionSaison())
        logger.info("✅ Vue sélection des saisons enregistrée")
    except Exception:
        logger.exception("Saisons : vue de sélection non enregistrée")
    return vues


def composants_persistants(vues) -> dict:
    """Registre `(type de composant, custom_id) → item` du routage de secours."""
    return {
        (item.type.value, item.custom_id): item
        for vue in vues
        for item in vue.walk_children()
        if getattr(item, "custom_id", None)
    }


# Instance unique importable : `from sentinelle.core.commandes import bot_commandes`
bot_commandes = BotCommandes()
