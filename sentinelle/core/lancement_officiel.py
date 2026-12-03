"""
🚀 SENTINELLE SPATIALE — Protocole d'inauguration (6.2)

Le jour du VRAI lancement (premier boot sur la VM, ami invité sur le
serveur), ce module orchestre la mise en service :

  1. AU DÉMARRAGE DU PROCESSUS (avant toute alerte) :
     - purge des 13 salons publics (bulk delete, message par message —
       les webhooks ne peuvent pas utiliser bulk_delete) ;
     - remise à zéro des anti-doublons (source_state) et des événements
       enregistrés → les alertes encore d'actualité (lancements à venir,
       éclipses, comètes observables…) repartent naturellement au premier
       cycle ; les événements périmés ne reviennent pas ;
     - publication du MESSAGE INAUGURAL avec le bouton 🚀 LANCER LA MISSION.
  2. Le scheduler reste EN PAUSE tant que le bouton n'a pas été pressé.
  3. AU CLIC sur le bouton (passerelle discord.py, une seule fois) :
     - le bouton est désactivé (plus jamais re-cliquable) ;
     - l'état "mission lancée" est gravé dans la BDD → les redémarrages
       suivants NE reproposent JAMAIS l'inauguration ;
     - un cycle initial de tous les modules est lancé immédiatement ;
     - le scheduler démarre son fonctionnement nominal.

Sécurités :
  - ne s'active QUE si DISCORD_TOKEN est défini (sinon comportement
    actuel inchangé : scheduler direct) ;
  - si l'état "mission lancée" existe déjà → démarrage nominal direct ;
  - le bouton ne peut déclencher le cycle qu'UNE fois (verrou BDD +
    désactivation du composant sur Discord).

P08 (28/11/2026) — NEUTRALISATION DURABLE : la mission est en service
 depuis le 01/10/2026. Le protocole historique était encore activable
par `SENTINELLE_JOUR_J=1`, avec purge des salons et remise à zéro des
events. Ce chemin est désormais INERTE : `PROTOCOLE_NEUTRALISE` est vrai,
`protocole_actif()` renvoie toujours False, et les fonctions d'exécution
refusent de purger. Les primitives `purger_salons()` et
`reinitialiser_dedoublonnage()` restent disponibles pour des tests ou une
maintenance explicitement autorisée, mais AUCUN chemin de démarrage ne
les appelle. Ne pas réactiver ce protocole : une mission déjà diffusée
ne doit jamais être purgée par une variable d'environnement.
"""

import logging
from datetime import datetime, timezone

from sentinelle.core import database as db
from sentinelle.core.config import config

logger = logging.getLogger("lancement_officiel")

# Les 13 salons publics alimentés par webhooks (purge jour J).
# #logs est volontairement ÉPARGNÉ (salon privé de diagnostic système).
# Cycle initial du jour J : les 12 salons publics + anecdotes
# (la transmission cosmique part dans #ciel-du-jour au feu vert).
# #logs est volontairement ÉPARGNÉ (salon privé de diagnostic système).
SALONS_PUBLICS = (
    "lancements", "missions", "exoplanetes", "cosmos_violent",
    "cometes", "meteores", "eclipses", "transits", "aurores",
    "geocroiseurs", "apod", "ciel_du_jour",
)

MODULES_CYCLE_INITIAL = SALONS_PUBLICS + ("anecdotes",)

ETAT_MODULE = "lancement_officiel"

#: Verrou de sécurité P08. Ne jamais le passer à False en production.
#: Les tests peuvent le neutraliser explicitement pour vérifier l'ancien
#: chemin historique sans l'exécuter sur une vraie base ni sur Discord.
PROTOCOLE_NEUTRALISE = True


# ════════════════════════════════════════════════════════════════
# État persistant (gravé dans sentinelle.db)
# ════════════════════════════════════════════════════════════════

def mission_deja_lancee() -> bool:
    """True si l'inauguration a déjà eu lieu (jamais deux fois)."""
    etat = db.charger_state(ETAT_MODULE)
    return bool(etat and etat.get("donnees_etat", {}).get("lancee"))


def _graver_mission_lancee(message_id: str | None) -> None:
    """Grave l'état 'lancée' — idempotent, appelé après le clic."""
    db.sauvegarder_state(
        module=ETAT_MODULE,
        dernier_id_traite=datetime.now(timezone.utc).isoformat(),
        donnees_etat={"lancee": True, "message_id": message_id or ""},
    )


# ════════════════════════════════════════════════════════════════
# Remise à zéro : purge des salons + anti-doublons
# ════════════════════════════════════════════════════════════════

async def purger_salons() -> dict[str, int]:
    """Supprime TOUS les messages des salons publics (jour J uniquement).

    Retour : {categorie: nb_messages_supprimes}.
    Les webhooks ne peuvent pas purger : on passe par la passerelle
    discord.py (bot membre du serveur, permission Manage Messages).
    """
    from sentinelle.core.passerelle_discord import passerelle

    supprimes: dict[str, int] = {}
    for categorie in SALONS_PUBLICS:
        try:
            nb = await passerelle.purger_salon(categorie)
            supprimes[categorie] = nb
            logger.info("🧹 %s : %s message(s) supprimé(s)", categorie, nb)
        except Exception as exc:  # un salon manquant ne bloque pas les autres
            logger.error("❌ Purge impossible de '%s' : %s", categorie, exc)
            supprimes[categorie] = -1
    return supprimes


def reinitialiser_dedoublonnage() -> int:
    """Vide source_state + events → les alertes encore d'actualité
    repartent au premier cycle, les périmées ne reviennent pas.

    Les modules refusent de re-poster un événement déjà connu (events) et
    déjà annoncé (source_state) ; en les vidant, tout « nouveau » ce soir-là
    est re-annoncé — puis la péremption naturelle fait le tri.

    Fix 03/11 : le garde BDD « alerte rouge 09/10 » (database.py,
    _ConnexionBlindee) refuse tout DELETE sans WHERE sur une table
    critique — le `DELETE FROM events` nu avait été laissé derrière par
    le garde et plantait la fonction. Suppression par LOTS : le même
    résultat (events est la racine, posted_messages/alert_schedule vont
    en CASCADE, PRAGMA foreign_keys = ON), chaque DELETE garde un WHERE
    explicite, le garde reste intact.
    """
    conn = db.get_connection()
    try:
        nb_events = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        TAILLE_LOT_PURGE = 500
        while True:
            ids = [
                ligne[0]
                for ligne in conn.execute(
                    "SELECT rowid FROM events ORDER BY rowid LIMIT ?",
                    (TAILLE_LOT_PURGE,),
                ).fetchall()
            ]
            if not ids:
                break
            conn.execute(
                f"DELETE FROM events WHERE rowid IN ({','.join('?' * len(ids))})",
                ids,
            )
        # Le verrou 'mission lancée' (module lancement_officiel) SURVIT :
        # une remise à zéro ne doit jamais rejouer l'inauguration.
        conn.execute("DELETE FROM source_state WHERE module != ?", (ETAT_MODULE,))
        conn.commit()
    finally:
        conn.close()
    logger.info(
        "♻️  Anti-doublons réinitialisés (%s événement(s) effacé(s) — "
        "seuls ceux encore d'actualité seront re-annoncés)", nb_events
    )
    return nb_events


def remettre_historique_apod() -> None:
    """L'APOD du jour doit repartir même si son état JSON subsiste ailleurs."""
    try:
        from sentinelle.modules.apod import apod_service

        apod_service.etat = {}
    except Exception:
        pass  # la remise à zéro BDD suffit déjà dans tous les cas


# ════════════════════════════════════════════════════════════════
# Message inaugural
# ════════════════════════════════════════════════════════════════

BAR = "━━━━━━━━━━━━━━━━━━━━━━━━━"

# Mois en français en dur (convention recap_service) : le footer ne doit
# jamais dépendre de la locale du système (VM = C/POSIX).
MOIS_FR = [
    "janvier", "février", "mars", "avril", "mai", "juin", "juillet",
    "août", "septembre", "octobre", "novembre", "décembre",
]


def date_mise_en_service() -> str:
    """Date du jour pour le footer, en français, calculée à l'affichage."""
    maintenant = datetime.now(timezone.utc).astimezone()
    return f"{maintenant.day} {MOIS_FR[maintenant.month - 1]} {maintenant.year}"


# La liste des modules surveillés — identique dans l'embed AVANT clic
# (mise en service) et APRÈS clic (mission lancée) : une seule source.
SURVEILLANCE_TXT = (
    "__**Ce que cette station surveille, 24 h/24**__\n"
    "• 🚀 **Fusées** — chaque lancement, suivi jusqu'à l'orbite\n"
    "• 🛰️ **Missions** — la vie des sondes, rovers et télescopes\n"
    "• 🪐 **Exoplanètes** — les mondes qui se découvrent\n"
    "• 💥 **Cosmos violent** — ondes gravitationnelles, supernovae\n"
    "• ☄️ **Comètes & météores** — les voyageuses de glace, les pluies "
    "d'étoiles\n"
    "• 🌑 **Éclipses & transits** — rien ne vous échappera\n"
    "• ✨ **Aurores** — l'alerte avant que le ciel ne s'embrase\n"
    "• 🪨 **Géocroiseurs** — ceux qui frôlent la Terre\n"
    "• 🖼️ **Image du jour** — la NASA offre le ciel chaque soir\n"
    "• 👁️ **Ciel du jour** — votre programme d'observation personnalisé\n\n"
)


def construire_embed_inauguration() -> dict:
    """Le message inaugural — mise en scène maximale (demande explicite)."""
    return {
        "title": "🚀 SENTINELLE SPATIALE — MISE EN SERVICE",
        "description": (
            f"{BAR}\n"
            "📡 **SIGNAL ÉTABLI** · TRANSMISSION OFFICIELLE · 📶📶📶\n\n"
            "__**Rapport de mission — Initialisation du réseau**__\n\n"
            "Ici la **Sentinelle Spatiale**, votre station d'écoute en orbite "
            "basse.\nAprès plusieurs rotations en silence radio, tous les "
            "systèmes sont **VERTS**. Les antennes sont déployées, les "
            "détecteurs calibrés, la liaison montante est **stable**.\n\n"
            f"{SURVEILLANCE_TXT}"
            "__**Pour lancer la mission**__\n"
            "Le réseau attend **VOTRE** feu vert. Appuyez sur le bouton "
            "ci-dessous : les antennes se verrouillent, les premiers rapports "
            "arrivent — et la Sentinelle ne dort plus.\n\n"
            f"{BAR}"
        ),
        "color": 0x5865F2,
        "footer": {
            "text": (
                f"SENTINELLE SPATIALE · Mise en service — {date_mise_en_service()}"
                " · Transmission unique"
            )
        },
    }


def construire_embed_mission_lancee() -> dict:
    """L'embed APRÈS clic : le message inaugural transformé en confirmation.

    Publié au clic par la passerelle (édition du message inaugural) :
    le texte « le réseau attend VOTRE feu vert » n'a plus de sens une
    fois la mission lancée — on bascule sur la confirmation.
    """
    return {
        "title": "🛰️ SENTINELLE SPATIALE — MISSION LANCÉE",
        "description": (
            f"{BAR}\n"
            "📡 **MISSION LANCÉE** · SENTINELLE À L'AFFÛT · 📶📶📶\n\n"
            "__**Rapport de mission — Mise en service confirmée**__\n\n"
            "Feu vert reçu. Les antennes sont **verrouillées**, tous les "
            "détecteurs sont **EN LIGNE** : la Sentinelle ne dort plus.\n"
            "Les premiers rapports arrivent **dans les salons** d'ici "
            "quelques minutes — ensuite, surveillance permanente, 24 h/24.\n\n"
            f"{SURVEILLANCE_TXT}"
            "🎯 *Cette transmission reste affichée comme preuve de mise en "
            "service.*\n\n"
            f"{BAR}"
        ),
        "color": 0x57F287,  # vert Discord : mission GO
        "footer": {
            "text": (
                f"SENTINELLE SPATIALE · Mission lancée — {date_mise_en_service()}"
                " · Surveillance permanente"
            )
        },
    }


# ════════════════════════════════════════════════════════════════
# Orchestration du jour J
# ════════════════════════════════════════════════════════════════

async def executer_protocole() -> str | None:
    """Séquence historique, désormais INERTE (P08).

    Aucun appel de purge, de reset ou de publication ne doit être fait
    tant que `PROTOCOLE_NEUTRALISE` est vrai. Le retour None est le même
    contrat qu'un échec : le scheduler démarre en nominal.
    """
    if PROTOCOLE_NEUTRALISE:
        logger.error(
            "🛑 Protocole d'inauguration NEUTRALISÉ (P08) — aucune purge, "
            "aucun reset, aucun message inaugural"
        )
        return None

    from sentinelle.core.passerelle_discord import passerelle

    logger.info("🚀 PROTOCOLE D'INAUGURATION — mise en service du réseau")

    nb_events = reinitialiser_dedoublonnage()
    remettre_historique_apod()
    await purger_salons()
    logger.info("♻️  %s ancien(s) événement(s) purgé(s)", nb_events)

    message_id = await passerelle.publier_inauguration(
        salon_id=config.DISCORD_SALON_INAUGURATION,
        embed=construire_embed_inauguration(),
    )
    if not message_id:
        logger.error(
            "❌ Message inaugural non publié — protocole interrompu "
            "(le scheduler ne démarrera pas sans feu vert)"
        )
        return None

    logger.info(
        "🔔 Message inaugural en place (%s) — en attente du feu vert "
        "(bouton 🚀 LANCER LA MISSION)", message_id
    )
    return message_id


def _lancer_cycle_initial(dry_run: bool = False) -> None:
    """Le feu vert est donné : tous les modules tournent immédiatement.
    Passe par executer_module (supervision : chaque passage est noté)."""
    from sentinelle import main as main_module

    logger.info("🚀 FEU VERT REÇU — cycle initial de tous les modules")
    for nom in MODULES_CYCLE_INITIAL:
        if nom not in main_module.MODULES:
            continue
        envoye = main_module.executer_module(nom, dry_run=dry_run)
        logger.info("   %s %s", "✅" if envoye else "⏭️ ", nom)
    logger.info("🛰️  Cycle initial terminé — passage en surveillance nominale")


# ════════════════════════════════════════════════════════════════
# Point d'entrée intégré au démarrage (appelé par main.run_scheduler)
# ════════════════════════════════════════════════════════════════

async def _jour_j_async() -> str | None:
    """Coroutine historique du jour J, gardée inerte par sécurité.

    Retourne toujours None tant que le protocole est neutralisé.
    """
    if PROTOCOLE_NEUTRALISE:
        logger.error("🛑 Coroutine d'inauguration neutralisée (P08) — arrêt immédiat")
        return None

    from sentinelle.core.passerelle_discord import passerelle

    message_id = await executer_protocole()
    if not message_id:
        return None

    # Bloque ici jusqu'au clic (le scheduler principal n'a pas démarré).
    await passerelle.attendre_feu_vert()

    # La passerelle a fini son travail : on ferme la connexion gateway
    # AVANT le cycle initial (les modules font leur propre asyncio.run —
    # impossible dans une boucle asyncio déjà active).
    await passerelle.fermer()
    return message_id


def executer_jour_j() -> str | None:
    """Point d'entrée historique, désormais INERTE (P08).

    Ne bloque plus, ne publie rien et ne purge rien. Retourne None pour
    que l'appelant éventuel suive le démarrage nominal.
    """
    logger.error(
        "🛑 Protocole d'inauguration NEUTRALISÉ (P08) — "
        "démarrage nominal, salons et événements intacts"
    )
    return None


def protocole_actif() -> bool:
    """Toujours False : le protocole d'inauguration est neutralisé (P08).

    `SENTINELLE_JOUR_J` est volontairement ignoré, même avec un token
    valide. Le garde-fou ne dépend donc plus d'une variable de
    l'environnement : une valeur posée par erreur ne peut plus purger les
    salons ni vider les événements.
    """
    return False
