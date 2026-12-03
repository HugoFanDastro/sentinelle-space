"""
🔄 SENTINELLE SPATIALE — Mise à jour générique d'une donnée déjà annoncée

Demande utilisateur (29/09/2026) : quand une source affine une info déjà
postée (distance, magnitude, caractéristiques trouvées après coup…), le
bot doit :
  1. PATCHER le message original Discord (avec le NOUVEL embed complet)
  2. Poster un PETIT MESSAGE d'annonce de la rectification

Retrouver le message original même vieux de 6 mois : facile — chaque
message envoyé est enregistré dans `posted_messages` (event_id →
message_id_discord + webhook_utilise) au moment de l'envoi. Pas de
fouille du salon : la base rend la pagination instantanée.

Anti-spam intégré :
  - MAX_MAJ_PAR_EVENT : au-delà, la MAJ est purement silencieuse (PATCH
    sans annonce) — un objet très surveillé ne floode pas le salon
  - ANNONCE_MIN_INTERVAL_MIN : pas deux annonces < 30 min pour un même
    event (les mises à jour successives sont regroupées dans le PATCH)

Le message d'annonce est UN PETIT EMBED sobre dans le salon de l'event,
avec un lien de saut mentionné via la référence d'event dans le footer.
"""

import hashlib
import logging
from datetime import datetime, timedelta, timezone

from sentinelle.core import continuite_discord as continuite
from sentinelle.core import database as db
from sentinelle.core.config import config
from sentinelle.core.discord_sender import discord_sender
from sentinelle.core.embed_builder import EmbedBuilder
from sentinelle.core.libelles_publics import libelle_salon_public

logger = logging.getLogger(__name__)

MAX_MAJ_PAR_EVENT = 3            # après 3 annonces, mises à jour silencieuses
ANNONCE_MIN_INTERVAL_MIN = 30    # pas deux annonces à moins de 30 min

#: Mémoire des rectifications publiées pour un message devenu non éditable
#: (ancien webhook). Clé = event_id, valeur = empreinte de la correction.
RECTIFICATIONS_MODULE = "rectifications_messages"
RECTIFICATIONS_MAX = 200
# Note : PAS de limite d'âge sur le PATCH — posted_messages garde l'ID
# Discord du message original, le retrouver à 6 mois est instantané.


def _nb_maj_event(event_id: int) -> int:
    """Nombre de mises à jour déjà annoncées pour cet event (palier='maj')."""
    return len([
        m for m in db.get_messages_par_event(event_id)
        if m.get("palier") == "maj"
    ])


def _derniere_annonce(event_id: int) -> datetime | None:
    """Date d'envoi de la dernière annonce 'maj' de l'event (UTC)."""
    dates = [
        m.get("date_envoi")
        for m in db.get_messages_par_event(event_id)
        if m.get("palier") == "maj" and m.get("date_envoi")
    ]
    if not dates:
        return None
    derniere = max(dates)
    try:
        dt = datetime.fromisoformat(derniere)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)  # datetime('now') SQLite = UTC naïf
    return dt


def _trouver_message_original(event_id: int) -> dict | None:
    """Le message principal à PATCHER : le plus récent de l'event qui
    n'est PAS une annonce ('maj' ou 'rectification') — priorité au palier
    'detection'. Sans cette exclusion, une rectification publiée après
    coup deviendrait elle-même la « publication d'origine » et serait
    patchée à son tour (G02-B3)."""
    messages = [
        m for m in db.get_messages_par_event(event_id)
        if m.get("palier") not in ("maj", "rectification")
    ]
    if not messages:
        return None
    return messages[-1]  # get_messages_par_event trie par date_envoi


def _embed_annonce(objet: str | None, categorie: str, sous_categorie: str | None,
                   resume: str, details: str | None, ref_id: str | None) -> dict:
    """Le petit embed d'annonce de rectification.

    Retour utilisateur 29/09 : il faut répondre aux questions QUEL message
    a été modifié (référence) et QUOI a changé — d'où le champ dédié.
    """
    titre = f"🔄 DONNÉES RECTIFIÉES — {objet}" if objet else "🔄 DONNÉES RECTIFIÉES"
    fields = [(
        "📦", "Message rectifié",
        (f"Réf. **{ref_id}** — le message d'origine, juste au-dessus, "
         "vient d'être mis à jour avec les données les plus récentes.")
        if ref_id else
        "Le message d'origine, juste au-dessus, vient d'être mis à jour.",
    )]
    if details:
        fields.append(("🔍", "Ce qui change", details))
    return EmbedBuilder(
        category=categorie,
        subcategory=sous_categorie,
        signal_label="MISE À JOUR",
        event_title=titre,
        narrative=resume,
        fields=fields,
        signal_level="📶📶",
        timestamp_text="Mise à jour automatique — les données sources ont été affinées",
        ref_id=ref_id,
    ).to_dict()


def _embed_rectification(
    objet: str | None,
    categorie: str,
    sous_categorie: str | None,
    resume: str,
    details: str | None,
    ref_id: str | None,
    lien: str | None,
) -> dict:
    """Rectification HONNÊTE d'un message qu'on ne peut plus modifier.

    G02-B3 : après une rotation de webhook, le message d'origine appartient
    à l'ancien webhook — il n'est plus éditable, mais il reste en ligne.
    Annoncer « message rectifié » serait faux : cette carte dit ce qui
    change, pointe la publication d'origine et précise qu'elle n'a pas été
    modifiée.
    """
    titre = f"🔄 RECTIFICATION — {objet}" if objet else "🔄 RECTIFICATION"
    texte = resume
    if details:
        texte += f"\n\n**Ce qui change** : {details}"
    texte += (
        "\n\n⚠️ La publication d'origine n'a pas pu être modifiée : "
        "elle reste en ligne telle quelle. Cette rectification la complète."
    )
    fields: list[tuple[str, str, str]] = []
    if lien:
        fields.append(("🔗", "Publication d'origine", f"[Voir le message]({lien})"))
    elif ref_id:
        fields.append(("📦", "Référence", f"Réf. **{ref_id}**"))
    return EmbedBuilder(
        category=categorie,
        subcategory=sous_categorie,
        signal_label="RECTIFICATION",
        event_title=titre,
        narrative=texte,
        fields=fields,
        signal_level="📶📶",
        timestamp_text=(
            "Rectification publiée séparément — le message d'origine est inchangé"
        ),
        ref_id=ref_id,
    ).to_dict()


def _etat_rectifications() -> dict:
    """Rectifications déjà publiées (source_state, sans migration)."""
    try:
        etat = db.charger_state(RECTIFICATIONS_MODULE) or {}
    except Exception:
        return {}
    donnees = etat.get("donnees_etat") or {}
    return donnees if isinstance(donnees, dict) else {}


def _empreinte_rectification(
    objet: str | None, resume: str, details: str | None
) -> str:
    return hashlib.sha256(
        f"{objet or ''}|{resume or ''}|{details or ''}".encode("utf-8")
    ).hexdigest()


def _rectification_deja_publiee(event_id: int, empreinte: str) -> bool:
    entree = _etat_rectifications().get(str(event_id)) or {}
    return isinstance(entree, dict) and entree.get("empreinte") == empreinte


def _memoriser_rectification(event_id: int, empreinte: str, message_id: str) -> None:
    """Retient la rectification : elle ne repartira jamais à chaque cycle."""
    donnees = _etat_rectifications()
    donnees[str(event_id)] = {
        "empreinte": empreinte,
        "message_id": str(message_id),
        "at": datetime.now(timezone.utc).isoformat(),
    }
    if len(donnees) > RECTIFICATIONS_MAX:
        ordonnees = sorted(
            donnees.items(), key=lambda kv: (kv[1] or {}).get("at") or ""
        )
        donnees = dict(ordonnees[-RECTIFICATIONS_MAX:])
    try:
        db.sauvegarder_state(RECTIFICATIONS_MODULE, donnees_etat=donnees)
    except Exception:
        logger.warning(
            "Rectification event %s : mémorisation impossible", event_id,
            exc_info=True,
        )


def _lien_du_message(webhook: str, message_id: str) -> str | None:
    """Lien de saut vers le message d'origine, sans lire l'historique."""
    import asyncio

    url = config.get_webhook(webhook)
    if not url:
        return None
    try:
        salon = asyncio.run(continuite.salon_du_webhook(url))
    except Exception:
        return None
    guild = getattr(config, "DISCORD_GUILD_ID", 0) or None
    return continuite.lien_message(guild, salon, message_id)


def _rectifier_publication(
    *,
    event_id: int,
    webhook: str,
    message_id: str,
    objet: str | None,
    categorie: str,
    sous_categorie: str | None,
    resume: str,
    details: str | None,
    ref_id: str | None,
    detail: dict,
) -> bool:
    """Publie UNE rectification séparée pour un message devenu non éditable."""
    import asyncio

    empreinte = _empreinte_rectification(objet, resume, details)
    if _rectification_deja_publiee(event_id, empreinte):
        logger.info(
            "MAJ event %s : rectification déjà publiée — aucune répétition",
            event_id,
        )
        detail["rectification"] = True
        return False
    embed = _embed_rectification(
        objet, categorie, sous_categorie, resume, details, ref_id,
        _lien_du_message(webhook, message_id),
    )
    id_rectif = asyncio.run(
        discord_sender.send_embed(
            webhook,
            embed,
            subcategory=sous_categorie,
            identite_rejeu=f"rectification:{event_id}:{empreinte[:16]}",
        )
    )
    if not id_rectif:
        logger.error(
            "MAJ event %s : rectification non confirmée (retry au prochain cycle)",
            event_id,
        )
        return False
    db.enregistrer_message_discord(event_id, "rectification", id_rectif, webhook)
    _memoriser_rectification(event_id, empreinte, id_rectif)
    detail["rectification"] = True
    logger.warning(
        "MAJ event %s : message %s appartient à un ancien webhook — "
        "rectification publiée séparément (%s)",
        event_id, message_id, id_rectif,
    )
    return True


def notifier_mise_a_jour(
    event_id: int,
    resume: str,
    categorie: str,
    objet: str | None = None,
    sous_categorie: str | None = None,
    nouvel_embed: dict | None = None,
    details: str | None = None,
    ref_id: str | None = None,
    dry_run: bool = False,
    detail: dict | None = None,
) -> bool:
    """PATCH du message original + petite annonce de rectification.

    Args:
        event_id: l'event BDD concerné (posted_messages donne le message).
        resume: une phrase "ce qui a changé" pour l'annonce.
        categorie: webhook/salon (ex "cometes") — celui du message original.
        objet: le nom de l'objet concerné (ex "C/2026 A1", "S260928a")
            — mis dans le TITRE de l'annonce pour être explicite.
        sous_categorie: identité Discord (ex "gw").
        nouvel_embed: le NOUVEL embed complet (le PATCH remplace tout).
        details: optionnel, champ "Ce qui change" de l'annonce.
        ref_id: la référence du message rectifié (celle du footer du
            message original) → l'annonce pointe dessus explicitement.

    `detail` (optionnel, G02-B3) distingue explicitement les deux
    réussites, que le booléen de retour confond volontairement :
    `edition` (le message d'origine a été PATCHé) et `rectification`
    (une carte séparée a été publiée parce que l'original n'était plus
    éditable). `etat` reprend la qualification `continuite_discord`.

    Returns:
        True si le PATCH a abouti, ou si une rectification séparée a été
        publiée ; False sinon (et jamais une annonce mensongère).
    """
    original = _trouver_message_original(event_id)
    if not original:
        logger.info("MAJ event %s : aucun message original enregistré — ignoré", event_id)
        return False

    message_id = str(original["message_id_discord"])
    webhook = original["webhook_utilise"] or categorie

    if dry_run:
        logger.info(
            "[DRY-RUN] MAJ event %s : PATCH de %s sur '%s' + annonce (%s)",
            event_id, message_id, libelle_salon_public(webhook), resume[:60],
        )
        return True

    import asyncio

    detail = detail if detail is not None else {}
    detail.clear()
    detail.update({"edition": False, "rectification": False, "etat": "inconnu"})

    # ── 1. PATCH du message original (toujours, même vieux) ──
    diag: dict = {}
    if nouvel_embed is not None:
        try:
            ok_patch = asyncio.run(
                discord_sender.edit_embed(
                    webhook, message_id, nouvel_embed, diagnostic=diag,
                )
            )
        except Exception as exc:
            logger.error("PATCH impossible (event %s, message %s) : %s", event_id, message_id, exc)
            ok_patch = False
        detail["edition"] = bool(ok_patch)
        if ok_patch:
            detail["etat"] = continuite.EDITE
        else:
            # 404 = message supprimé OU message d'un ancien webhook.
            detail["etat"] = asyncio.run(
                continuite.qualifier_echec(
                    message_id,
                    config.get_webhook(webhook) or "",
                    statut=diag.get("statut"),
                    code=diag.get("code"),
                )
            )
    else:
        ok_patch = True  # pas d'embed fourni : annonce seule

    # ── 1 bis. Original non éditable : rectification séparée, jamais un
    # mensonge « le message d'origine vient d'être mis à jour ». ──
    if nouvel_embed is not None and not ok_patch:
        if detail["etat"] != continuite.ANCIEN_PROPRIETAIRE:
            logger.error(
                "MAJ event %s : message %s non modifiable (%s, HTTP %s, "
                "code %s) — aucune annonce",
                event_id, message_id, detail["etat"], diag.get("statut"),
                diag.get("code"),
            )
            return False
        return _rectifier_publication(
            event_id=event_id,
            webhook=webhook,
            message_id=message_id,
            objet=objet,
            categorie=categorie,
            sous_categorie=sous_categorie,
            resume=resume,
            details=details,
            ref_id=ref_id,
            detail=detail,
        )

    # ── 2. Annonce de rectification (throttlée) ──
    nb_maj = _nb_maj_event(event_id)
    derniere = _derniere_annonce(event_id)
    trop_recente = (
        derniere is not None
        and datetime.now(timezone.utc) - derniere < timedelta(minutes=ANNONCE_MIN_INTERVAL_MIN)
    )
    trop_annonces = nb_maj >= MAX_MAJ_PAR_EVENT

    if trop_recente or trop_annonces:
        motif = "annonce < 30 min" if trop_recente else f"{nb_maj} annonces déjà postées"
        logger.info("MAJ event %s : PATCH seul (pas d'annonce — %s)", event_id, motif)
        return ok_patch

    embed_annonce = _embed_annonce(objet, categorie, sous_categorie, resume, details, ref_id)
    try:
        id_annonce = asyncio.run(
            discord_sender.send_embed(webhook, embed_annonce, subcategory=sous_categorie)
        )
    except Exception as exc:
        logger.error("Annonce MAJ impossible (event %s) : %s", event_id, exc)
        id_annonce = None

    if id_annonce:
        db.enregistrer_message_discord(event_id, "maj", id_annonce, webhook)
        logger.info("MAJ annoncée (event %s) : %s", event_id, resume[:60])
    elif not ok_patch:
        return False

    return ok_patch or bool(id_annonce)
