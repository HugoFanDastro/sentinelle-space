"""
🌠 SENTINELLE SPATIALE — Notation des anecdotes (demande 30/09)

Les deux lecteurs notent chaque transmission du matin sur 5 en réagissant
au message dans #ciel-du-jour :

    ⭐1⭐ = 1/5  …  ⭐5⭐ = 5/5

Les réactions sont lues par une mini-connexion gateway (même mécanisme
que la passerelle du jour J, mais PERMANENTE et muette : intents none,
aucun on_message, lecture seule des réactions via l'API REST).

Boucle d'apprentissage :
  1. 6h45 (job anecdotes_notes, AVANT le cron 7h) : les réactions de la
     veille sont converties en notes en BDD (1 note par personne, la
     dernière gagne) et un RAPPORT quotidien part dans #logs (demande
     02/10 : une preuve chaque matin ; le cycle 7h ne récolte en
     secours que si ce créneau n'a pas tourné) ;
  2. à chaque cycle : si le stock d'anecdotes INÉDITES tombe à ≤ 7,
     UNE requête Gemini est faite pour un lot de 7 nouvelles anecdotes ;
     le prompt contient TOUTES les anecdotes déjà parues avec leur
     moyenne, pour que l'IA s'adapte aux goûts des lecteurs ;
  3. succès/échec signalés dans #logs (sans jamais révéler le contenu
     des anecdotes à venir).

Réinitialisation mémoire : UNE SEULE fois, à l'installation (état absent
en BDD) — retour à 0/42 et effacement des notes laissées pendant la
phase test. Ensuite les notes et l'historique sont conservés pour
toujours (demande explicite 30/09).
"""

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from sentinelle.core import database as db
from sentinelle.core.config import config
from sentinelle.core.discord_log_handler import send_error_to_discord

logger = logging.getLogger(__name__)

ETAT_MODULE = "anecdotes"
SEUIL_HEBDO = 7          # stock neuf ≤ 7 → on regénère
TAILLE_LOT = 7           # la requête demande 7 anecdotes (1/semaine)
REACTIONS_VERS_NOTES = {  # emoji Discord → note
    "1️⃣": 1, "2️⃣": 2, "3️⃣": 3, "4️⃣": 4, "5️⃣": 5,
    # tolérance : étoiles simples utilisables aussi
    "⭐": 5,
}
# Retour 02/10 : la transmission part à 7h00:XX et la cueillette tourne
# AUSSI à 7h00 (jitter passerelle) — une fenêtre de 24 h pile ratait la
# veille dès que le cycle démarrait quelques secondes plus tard que la
# veille. 26 h : la transmission de la veille est toujours dans la
# fenêtre, et l'upsert (1 note/perso, la dernière gagne) rend la
# récolte IDEMPOTENTE (réaction déjà comptée = réécrite, jamais doublée).
FENETRE_RECOLTE_H = 26
AUTEURS_AUTORISES: set[str] | None = None  # None = tout le monde note


# ════════════════════════════════════════════════════════════════
# Réinitialisation mémoire (UNE fois, à l'installation)
# ════════════════════════════════════════════════════════════════

def reinitialiser_memoire_si_premier_lancement() -> bool:
    """Premier lancement (état 'anecdotes' absent en BDD) : repartir de
    0/42 — historique vide ET notes de la phase test effacées. Ensuite
    JAMAIS plus (le flag 'memoire_init' est gravé dans l'état).

    Retourne True si une réinitialisation a eu lieu.
    """
    etat = db.charger_state(ETAT_MODULE)
    if etat and (etat.get("donnees_etat") or {}).get("memoire_init"):
        return False  # déjà fait — on garde tout, pour toujours

    nb_notes = db.reinitialiser_notes_anecdotes()
    # vues = [] : les 42 graines redeviennent inédites (0/42)
    db.sauvegarder_state(
        module=ETAT_MODULE,
        dernier_id_traite=datetime.now(timezone.utc).isoformat(),
        donnees_etat={"vues": [], "generes": [], "memoire_init": True},
    )
    logger.info(
        "🧠 Mémoire anecdotes initialisée (une seule fois) — 0/42, "
        "%d note(s) de la phase test effacée(s)", nb_notes,
    )
    return True


# ════════════════════════════════════════════════════════════════
# Cueillette des réactions Discord → notes
# ════════════════════════════════════════════════════════════════

async def _recuperer_reactions_hier(client) -> list[tuple[str, int, int, str]]:
    """Scanne #ciel-du-jour et retourne [(message_id, index, note, auteur)]
    pour chaque réaction de notation sur les transmissions d'hier.

    L'index d'anecdote est retrouvé via posted_messages (message → event →
    external_id 'anecdote-<index>-<date>').
    """
    import discord

    # Même routage que les envois (retour 07/10) : les transmissions
    # vivent dans leur propre salon → la récolte des réactions y suit.
    # Repli #ciel-du-jour si WEBHOOK_ANECDOTES n'est pas défini.
    url = config.get_webhook("anecdotes") or config.get_webhook("ciel_du_jour")
    if not url:
        return []
    webhook_id = int(url.rstrip("/").split("/")[-2])
    webhook = await client.fetch_webhook(webhook_id)
    salon = client.get_channel(webhook.channel_id)
    if salon is None:
        salon = await client.fetch_channel(webhook.channel_id)

    depuis = datetime.now(timezone.utc) - timedelta(hours=FENETRE_RECOLTE_H)
    resultats: list[tuple[str, int, int, str]] = []

    async for message in salon.history(limit=50, after=depuis):
        # ⚠️ PAS de filtre sur message.embeds (retour du 02/10) : les
        # transmissions partent par WEBHOOK et discord.py renvoie alors
        # `embeds` VIDE en history (embeds: 0 sur des messages pourtant
        # rendus avec leur encadré côté Discord) → le filtre écartait
        # toutes les transmissions et la récolte tombait à 0.
        # La trace BDD ci-dessous suffit : seuls les messages réellement
        # postés par la Sentinelle y figurent, et _index_depuis_external_id
        # exige un external_id 'anecdote-<n>-<date>' (aucun autre module
        # tracé ne peut être compté par erreur).
        trace = db.get_message_par_id_discord(str(message.id))
        if not trace:
            continue  # pas une transmission (récap, APOD…)
        for reaction in message.reactions:
            note = REACTIONS_VERS_NOTES.get(str(reaction.emoji))
            if note is None:
                continue
            async for user in reaction.users():
                if user.bot:
                    continue
                if AUTEURS_AUTORISES is not None and str(user.id) not in AUTEURS_AUTORISES:
                    continue
                index = _index_depuis_external_id(trace["event_id"])
                if index is not None:
                    resultats.append((str(message.id), index, note, str(user.id)))
    return resultats


def _index_depuis_external_id(event_id: int) -> int | None:
    """'anecdote-12-20261004' → 12 (l'index du pool)."""
    event = db.get_event(event_id)
    if not event:
        return None
    external = event.get("external_id") or ""
    if not external.startswith("anecdote-"):
        return None
    try:
        return int(external.split("-")[1])
    except (IndexError, ValueError):
        return None


def cueillir_reactions(dry_run: bool = False) -> int:
    """Convertit les réactions d'hier en notes (retourne le nb de notes)."""
    from sentinelle.core.passerelle_discord import PasserelleDiscord

    if not config.DISCORD_TOKEN:
        logger.info("Pas de DISCORD_TOKEN — notation par réactions inactive")
        return 0

    passerelle = PasserelleDiscord()

    async def _travail():
        client = await passerelle._demarrer_client()
        try:
            return await _recuperer_reactions_hier(client)
        finally:
            await passerelle.fermer()

    try:
        reactions = asyncio.run(_travail())
    except Exception as exc:
        logger.error("Cueillette des réactions impossible : %s", exc)
        return 0

    nb = 0
    for message_id, index, note, auteur in reactions:
        if not dry_run:
            db.enregistrer_note_anecdote(index, note, auteur, message_id)
        nb += 1
    if nb:
        logger.info("⭐ %d note(s) d'anecdote(s) enregistrée(s)", nb)
    return nb


# ════════════════════════════════════════════════════════════════
# Créneau dédié 6h45 + rapport quotidien #logs (demande 02/10)
# ════════════════════════════════════════════════════════════════

ETAT_CUEILLETTE = "anecdotes_notes"


def _date_du_jour() -> str:
    from sentinelle.utils.time_utils import vers_paris

    return vers_paris(datetime.now(timezone.utc)).strftime("%Y-%m-%d")


def cueillette_deja_faite_aujourdhui() -> bool:
    """Vrai si la cueillette a déjà tourné CE matin (marker gravé par le
    job 6h45) — le cycle 7h ne doit alors ni la refaire ni redoubler le
    rapport #logs."""
    etat = db.charger_state(ETAT_CUEILLETTE) or {}
    return (etat.get("donnees_etat") or {}).get("derniere_cueillette") == _date_du_jour()


def rapport_logs(nb_nouvelles: int, secours: bool = False) -> None:
    """La preuve quotidienne dans #logs (demande 02/10 : TOUS les matins,
    un message montrant que la boucle des notes tourne). Comptes
    uniquement — jamais le contenu des anecdotes à venir."""
    try:
        from sentinelle.core.discord_sender import discord_sender as sender
        import asyncio as aio

        from sentinelle.core.embed_templates import log_embed

        notes = db.notes_anecdotes()
        total = sum(len(v) for v in notes.values())
        transmissions = len(notes)
        if nb_nouvelles:
            message = (
                f"⭐ Notes d'anecdotes : **{nb_nouvelles} réaction(s) cueillie(s)** ce matin "
                f"→ total {total} note(s) sur {transmissions} transmission(s) notée(s). "
                "Prochaine cueillette demain 6h45."
            )
        else:
            message = (
                "⭐ Notes d'anecdotes : cueillette effectuée — aucune nouvelle note "
                "(les ⭐1-5 posés sous la transmission du jour compteront demain). "
                f"Total : {total} note(s) sur {transmissions} transmission(s)."
            )
        if secours:
            message += " *(récolte de secours au cycle 7h — créneau 6h45 raté)*"
        payload = log_embed("INFO", "anecdotes", message).to_dict()
        aio.run(sender.send_embed("logs", payload, subcategory=None))
        logger.info("⭐ Rapport #logs posté (%d note(s) cueillie(s))", nb_nouvelles)
    except Exception as exc:
        logger.error("Rapport #logs de cueillette impossible : %s", exc)


def run_anecdotes_notes(dry_run: bool = False) -> int:
    """Job 6h45 (cron anecdotes_notes) : récolte des réactions de la
    veille → notes en BDD, puis RAPPORT quotidien dans #logs.

    Idempotent dans la journée : si la cueillette a déjà été gravée ce
    matin (relance manuelle, double feu), ne rien refaire — le cycle 7h,
    lui, ne récolte en secours QUE si ce créneau n'a pas tourné.
    Retour : 1 si la cueillette a tourné, 0 si skip."""
    if cueillette_deja_faite_aujourdhui():
        logger.info("Notes anecdotes : cueillette déjà faite ce matin — rien à refaire")
        return 0
    nb = cueillir_reactions(dry_run)
    if dry_run:
        return nb
    db.sauvegarder_state(
        module=ETAT_CUEILLETTE,
        donnees_etat={"derniere_cueillette": _date_du_jour(), "nb_notes": nb},
    )
    rapport_logs(nb)
    return 1


# ════════════════════════════════════════════════════════════════
# Réappro hebdo : le prompt inclut anecdotes parues + notes
# ════════════════════════════════════════════════════════════════

def bilan_notes(pool: list[dict], vues: list[int]) -> list[dict]:
    """[{"titre", "texte", "moyenne"|None, "nb_notes"}] pour chaque anecdote
    DÉJÀ PARUE (seules celles-là ont pu être notées)."""
    notes = db.notes_anecdotes()
    bilan = []
    for i in vues:
        if i >= len(pool):
            continue
        notes_i = sorted(notes.get(i, []))
        bilan.append({
            "titre": pool[i]["titre"],
            "texte": pool[i]["texte"],
            "moyenne": (round(sum(notes_i) / len(notes_i), 2) if notes_i else None),
            "nb_notes": len(notes_i),
        })
    return bilan


def _note_txt(moyenne: float | None, nb: int) -> str:
    """'note moyenne 4.5/5 (2 vote(s))' ou 'pas encore notée' — sans
    décimale inutile (5.0 → 5)."""
    if moyenne is None:
        return "pas encore notée"
    val = int(moyenne) if float(moyenne).is_integer() else moyenne
    return f"note moyenne {val}/5 ({nb} vote(s))"


def _prompt_reappro(bilan: list[dict], nb: int) -> str:
    """Le prompt clé : l'IA voit tout ce qui a plu (ou non)."""
    lignes = []
    for b in bilan:
        lignes.append(
            f"- « {b['titre']} » — {_note_txt(b['moyenne'], b['nb_notes'])}"
            f"\n  {b['texte'][:200]}"
        )
    historique = "\n".join(lignes) if lignes else "(aucune pour l'instant)"
    return f"""Voici les anecdotes spatiales déjà envoyées à nos abonnés, avec la
note qu'ils leur ont donnée sur 5 (moyenne des votes) :

{historique}

Objectif : écrire {nb} NOUVELLES anecdotes (faits RÉELS et précis sur
l'astronomie ou l'exploration spatiale, ton « rapport de mission »
poétique, 2 à 4 phrases, 150 à 450 caractères chacune) en visant la
note 5/5 : garde le style qui a plu, évite les thèmes des anecdotes
mal notées, innove sur ceux qui ont enthousiasmé.

Réponds UNIQUEMENT en JSON valide : [{{"titre": "...", "texte": "..."}}]"""


def generer_lot_avec_notes(nb: int = TAILLE_LOT) -> list[dict]:
    """Lot hebdo : notes + faits déjà sourcés, jamais une source inventée."""
    from sentinelle.modules.anecdotes import anecdotes_service as svc

    pool = svc.toutes_les_anecdotes()
    vues = svc.charger_historique()
    bilan = bilan_notes(pool, vues)
    return svc.generer_lot_gemini(nb, bilan_notes=bilan)


def reappro_hebdo_si_besoin(dry_run: bool = False) -> int:
    """Règle de la demande : UNE requête/semaine — déclenchée uniquement
    quand le stock neuf tombe à ≤ 7, et demande d'un lot de 7.
    Retourne le nombre d'anecdotes ajoutées."""
    from sentinelle.modules.anecdotes import anecdotes_service as svc

    pool = svc.toutes_les_anecdotes()
    vues = svc.charger_historique()
    vus = set(vues)
    stock_neuf = sum(1 for i in range(len(pool)) if i not in vus)
    if stock_neuf > SEUIL_HEBDO:
        return 0  # encore du stock : pas de requête cette semaine

    logger.info(
        "Stock neuf %d ≤ %d → génération hebdo d'un lot de %d (avec notes)",
        stock_neuf, SEUIL_HEBDO, TAILLE_LOT,
    )
    nouvelles = generer_lot_avec_notes(TAILLE_LOT)

    # Défense en profondeur : même un générateur remplacé ou une réponse
    # ancienne ne peut pas faire entrer une anecdote sans provenance.
    from sentinelle.core import scientific_sources as ss

    pool_titres = svc._titres_existants(pool)
    validees = []
    for entree in nouvelles:
        if not isinstance(entree, dict):
            continue
        fait = next(
            (f for f in ss.FAITS if f["fait_id"] == entree.get("fait_id")),
            None,
        )
        if fait is None or not entree.get("source"):
            continue
        if svc.valider_anecdote_generee(
            entree,
            pool_titres,
            source=entree["source"],
            fait=fait,
            aujourdhui=ss.date_consultation(),
        ):
            validees.append(entree)
            pool_titres.add(str(entree["titre"]).strip().lower())
    nouvelles = validees

    if not nouvelles:
        # ÉCHEC → #logs (sans contenu), retry au prochain cycle (jamais bloquant)
        logger.error("Génération hebdo ÉCHOUÉE (retry au prochain cycle)")
        try:
            send_error_to_discord(
                "anecdotes",
                "✍️ Génération hebdo des anecdotes ÉCHOUÉE (Gemini) — "
                "rotation classique assurée en attendant, nouvelle tentative "
                "au prochain cycle.",
            )
        except Exception as exc:
            logger.error("Signal d'échec #logs impossible : %s", exc)
        return 0

    if dry_run:
        return len(nouvelles)

    generes = svc._generes() + nouvelles
    svc._sauver_etat(vues, generes=generes)
    logger.info(
        "✍️ %d nouvelles anecdotes ajoutées aux archives (pool %d → %d)",
        len(nouvelles), len(pool), len(pool) + len(nouvelles),
    )
    # SUCCÈS → #logs (sans contenu, demande explicite)
    try:
        from sentinelle.core.discord_sender import discord_sender as sender
        import asyncio as aio

        from sentinelle.core.embed_templates import log_embed

        payload = log_embed(
            "INFO", "anecdotes",
            f"✍️ Archives réapprovisionnées : {len(nouvelles)} nouvelles "
            f"transmissions ajoutées (pool {len(pool)} → {len(pool) + len(nouvelles)}). "
            "Contenu secret jusqu'à leur transmission 🌠",
        ).to_dict()
        aio.run(sender.send_embed("logs", payload, subcategory=None))
    except Exception:
        pass
    return len(nouvelles)
