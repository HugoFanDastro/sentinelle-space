"""
📋 SENTINELLE SPATIALE — Module CIEL DU JOUR (3.6)

Le récap quotidien (specs 3.6, ancien 5.1 fusionné ici) : chaque nuit à
00h00 (heure de Paris), un message dans #ciel-du-jour résume les alertes
du serveur PRIVÉ postées durant la journée qui vient de s'écouler
(J-1 00h00 → 00h00), au format :

    Résumé du jour :
    16h10 — Alerte J-1 : Crew-13 (SpaceX)
    21h02 — Image du jour (APOD)
    ...

Sources : table posted_messages (joint events) — tout message envoyé
par la Sentinelle y est enregistré avec son heure d'envoi. Les messages
publics (`webhook_utilise` = `public:*`) et techniques (`logs`) sont
EXCLUS : le récap privé ne doit pas rejouer les alertes du public.
Anti-doublon via source_state (un récap = une journée ; jamais renvoyé).
"""

import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sentinelle.core import database as db
from sentinelle.core.discord_sender import discord_sender
from sentinelle.core.embed_templates import recap_embed
from sentinelle.core.libelles_evenements import titre_evenement_lisible

logger = logging.getLogger(__name__)

PARIS = ZoneInfo("Europe/Paris")

# Libellés FR (le strftime %A/%B suit la locale du système — et la VM
# Ubuntu est en anglais) : "Mardi 29 septembre" quel que soit l'OS.
JOURS_FR = {
    0: "Lundi", 1: "Mardi", 2: "Mercredi", 3: "Jeudi",
    4: "Vendredi", 5: "Samedi", 6: "Dimanche",
}
MOIS_FR = {
    1: "janvier", 2: "février", 3: "mars", 4: "avril", 5: "mai",
    6: "juin", 7: "juillet", 8: "août", 9: "septembre",
    10: "octobre", 11: "novembre", 12: "décembre",
}

TITRES_CATEGORIES = {
    "lancements": "Lancement",
    "missions": "Missions",
    "exoplanetes": "Exoplanète",
    "cosmos_violent": "Cosmos violent",
    "cometes": "Comète",
    "meteores": "Météores",
    "eclipses": "Éclipse",
    "transits": "Transit",
    "aurores": "Aurores",
    "geocroiseurs": "Géocroiseur",
    "apod": "Image du jour",
    "anecdotes": "Transmission cosmique",
    "logs": "Log",
}


def fenetre_du_jour(now_utc: datetime | None = None) -> tuple[datetime, datetime, str]:
    """La journée Paris écoulée : (début, fin, libellé du jour).

    À 00h05 le 30/10 → résume le 29/10 (00h00 → minuit).
    """
    now_utc = now_utc or datetime.now(timezone.utc)
    maintenant_paris = now_utc.astimezone(PARIS)
    minuit = maintenant_paris.replace(hour=0, minute=0, second=0, microsecond=0)
    debut = minuit - timedelta(days=1)
    # "Mardi 29 septembre" — en FR via tables fixes (jamais dépendant de
    # la locale de la VM, qui est en anglais).
    libelle = (
        f"{JOURS_FR[debut.weekday()]} {debut.day} "
        f"{MOIS_FR[debut.month]}"
    )
    return (
        debut.astimezone(timezone.utc),
        minuit.astimezone(timezone.utc),
        libelle,
    )


def lignes_du_jour(messages: list[dict]) -> list[str]:
    """Convertit les rows BDD en lignes 'HHhMM — titre' (heure de Paris),
    TRIÉES chronologiquement (contrat de la fonction, peu importe
    l'ordre d'entrée)."""
    entrees = []
    for m in messages:
        env = datetime.fromisoformat(m["date_envoi"])
        if env.tzinfo is None:
            env = env.replace(tzinfo=timezone.utc)  # datetime('now') = UTC naïf
        categorie = TITRES_CATEGORIES.get(m["categorie"], m["categorie"].capitalize())
        titre = titre_evenement_lisible(m["titre"])
        # Titre déjà parlant → tel quel ; sinon préfixe par la catégorie
        entrees.append((env, f"{titre if m['titre'] else categorie}"))

    entrees.sort(key=lambda e: e[0])
    return [
        f"{env.astimezone(PARIS).hour}h{env.astimezone(PARIS).minute:02d} — {texte}"
        for env, texte in entrees
    ]


def _deja_envoye(jour: str) -> bool:
    etat = db.charger_state("ciel_du_jour")
    return bool(etat and etat.get("donnees_etat", {}).get("jour") == jour)


def _marquer_envoye(jour: str) -> None:
    db.sauvegarder_state(
        module="ciel_du_jour",
        dernier_id_traite=jour,
        donnees_etat={"jour": jour},
    )


def _est_message_prive(message: dict) -> bool:
    """Un message du récap privé : ni logs techniques, ni copie publique.

    Retour 13/11 : le récap du 12/11 affichait 29 alertes alors que 8
    étaient les copies `public:*` du serveur communautaire (mêmes
    lancements, missions et exoplanètes que le privé). Le salon privé
    doit résumer SES alertes, pas le flux public.
    """
    webhook = str(message.get("webhook_utilise") or "")
    return webhook != "logs" and not webhook.startswith("public:")


def run_ciel_du_jour(dry_run: bool = False) -> int:
    """Le récap de la journée écoulée, à minuit (cron 0 0 * * *)."""
    debut, fin, libelle = fenetre_du_jour()
    jour_cle = debut.strftime("%Y-%m-%d")

    if _deja_envoye(jour_cle):
        logger.info("Récap du %s déjà envoyé — rien à faire", jour_cle)
        return 0

    messages = db.get_messages_par_periode(
        debut.isoformat(), fin.isoformat()
    )
    # Exclut les messages du salon logs (techniques) ET les copies
    # envoyées au serveur public : le récap privé reste privé.
    messages = [m for m in messages if _est_message_prive(m)]

    lignes = lignes_du_jour(messages)
    total = len(lignes)

    # Retour test 48 h (30/09) : pas de récap "Aucune alerte" les jours
    # calmes — le canal ne se remplit pas de messages vides. Le compteur
    # repart à zéro chaque jour (état journalier, pas de pollution).
    if total == 0:
        logger.info("Récap %s : journée sans alerte — rien envoyé", jour_cle)
        if not dry_run:  # un dry-run ne grave jamais d'état
            _marquer_envoye(jour_cle)
        return 0

    builder = recap_embed(
        entries=lignes,
        timestamp_text=f"Journée du {libelle}",
    )
    payload = builder.to_dict()

    if dry_run:
        logger.info(
            "[DRY-RUN] Récap du %s — %d alerte(s) : %s",
            jour_cle, total, " | ".join(lignes[:5]) if lignes else "(aucune)",
        )
        return 1 if lignes else 0

    import asyncio

    message_id = asyncio.run(
        discord_sender.send_embed("ciel_du_jour", payload, subcategory=None)
    )
    if message_id:
        _marquer_envoye(jour_cle)
        logger.info(
            "Récap du %s envoyé (%d alerte(s))", jour_cle, total
        )
        return 1
    logger.error("Échec envoi récap (retry au prochain cycle)")
    return 0
