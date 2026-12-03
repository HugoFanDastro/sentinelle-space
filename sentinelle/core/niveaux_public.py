"""Messages XP du serveur public : félicitations et récap hebdomadaire.

Tout part dans le salon `🏅-niveaux` de la catégorie « arrivants », via
`WEBHOOK_PUBLIC_NIVEAUX` : le bot n'a pas besoin d'être connecté à la
gateway pour publier le récap du lundi, et les annonces restent au même
endroit que les commandes `/niveau` et `/classement`.

Les mentions sont limitées aux utilisateurs : jamais un rôle, jamais
`@everyone`. Les classements affichent les pseudos sans les pinger.
"""

import logging

import discord
import requests

from sentinelle.core import niveaux
from sentinelle.core import public_style
from sentinelle.core import quetes
from sentinelle.core.avatars import avatar_manager
from sentinelle.core.config import config

logger = logging.getLogger(__name__)

#: PP du bot pour le webhook public des niveaux. Elle est posée sur le
#: webhook ET renvoyée dans chaque payload : un webhook recréé garde ainsi
#: la même identité, et les messages restent cohérents avec le logo.
AVATAR_NIVEAUX = avatar_manager.get_avatar_url("niveaux") or ""


def webhook() -> str | None:
    """URL du webhook du salon des niveaux, ou None si non configuré.

    Une URL identique à un webhook privé est refusée : même en cas de
    copie malencontreuse dans le .env, un message public de niveaux ne
    peut pas atterrir dans un salon privé.
    """
    url = getattr(config, "WEBHOOK_PUBLIC_NIVEAUX", None) or None
    if url and config.est_webhook_prive(url):
        logger.error("WEBHOOK_PUBLIC_NIVEAUX identique à un webhook privé — ignoré")
        return None
    return url


def _publier_niveaux(payload: dict) -> bool:
    """Ajoute la PP du bot au payload, puis publie sur le webhook niveaux."""
    if AVATAR_NIVEAUX:
        payload["avatar_url"] = AVATAR_NIVEAUX
    return _publier(payload)


#: Résultats d'un envoi, alignés sur les états de `annonces_niveaux`.
ENVOI_ENVOYEE = "envoyee"
ENVOI_INCERTAINE = "incertaine"
ENVOI_ECHEC = "echec"


def _publier(payload: dict) -> bool:
    statut, _, _ = _publier_statut(payload)
    return statut == ENVOI_ENVOYEE


def _url_attente(url: str) -> str:
    """Demande `wait=true` pour recevoir l'identifiant du message livré."""
    if "wait=" in url:
        return url
    return url + ("&" if "?" in url else "?") + "wait=true"


def _retry_apres(reponse) -> float | None:
    """Délai imposé par Discord, en secondes, sans jamais lever."""
    valeur = None
    try:
        donnees = reponse.json()
        if isinstance(donnees, dict):
            valeur = donnees.get("retry_after")
    except Exception:
        valeur = None
    if valeur is None:
        try:
            valeur = (getattr(reponse, "headers", {}) or {}).get("Retry-After")
        except Exception:
            valeur = None
    try:
        return max(0.0, float(valeur)) if valeur is not None else None
    except (TypeError, ValueError):
        return None


def _publier_statut(payload: dict) -> tuple[str, str | None, float | None]:
    """Publie et qualifie le résultat, sans transformer un doute en échec.

    - 200/204 : livré, avec l'identifiant quand Discord le renvoie ;
    - 400/401/403/404 : refus définitif, aucune reprise automatique ;
    - 408/429/5xx, timeout, réseau ou corps illisible : incertain. Le
      message est peut-être parti : l'appelant ne doit jamais republier
      immédiatement. Pour un 429, le `Retry-After` est renvoyé afin que le
      marqueur ne retente pas avant l'échéance imposée.
    """
    url = webhook()
    if not url:
        logger.info("WEBHOOK_PUBLIC_NIVEAUX absent — message de niveau ignoré")
        return ENVOI_ECHEC, None, None
    try:
        reponse = requests.post(_url_attente(url), json=payload, timeout=10)
    except Exception as exc:
        logger.error("Message de niveau impossible : %s", exc)
        return ENVOI_INCERTAINE, None, None
    if reponse.status_code in (200, 204):
        identifiant = None
        try:
            donnees = reponse.json()
            if isinstance(donnees, dict):
                identifiant = str(donnees.get("id") or "") or None
        except Exception:
            pass
        return ENVOI_ENVOYEE, identifiant, None
    if 400 <= reponse.status_code < 500 and reponse.status_code not in (408, 429):
        logger.error(
            "Message de niveau refusé par Discord (HTTP %s)",
            reponse.status_code,
        )
        return ENVOI_ECHEC, None, None
    attente = _retry_apres(reponse) if reponse.status_code == 429 else None
    logger.error(
        "Message de niveau incertain (HTTP %s, retry_after=%s) — aucune "
        "republication immédiate",
        reponse.status_code, attente,
    )
    return ENVOI_INCERTAINE, None, attente


def _publier_niveaux_statut(payload: dict) -> tuple[str, str | None, float | None]:
    """Ajoute la PP du bot au payload, puis publie avec qualification."""
    if AVATAR_NIVEAUX:
        payload["avatar_url"] = AVATAR_NIVEAUX
    return _publier_statut(payload)


def _contenu_niveau(
    identifiant: str,
    niveau: int,
    titre: str | None,
    role: str | None,
    role_change: bool,
) -> str:
    titre = titre or niveaux.titre_pour_niveau(niveau)
    if role and role_change:
        role_txt = f" et tu obtiens le rôle **{role}**"
    elif role:
        role_txt = f" et ton rôle reste **{role}**"
    else:
        role_txt = ""
    return (
        f"🎉 Félicitations <@{identifiant}> ! Tu passes au **niveau "
        f"{niveau} — {titre}**{role_txt}. Continue à participer pour "
        f"atteindre le palier suivant."
    )


def annoncer_niveau_statut(
    user_id: str | int,
    nom: str | None,
    niveau: int,
    titre: str | None = None,
    role: str | None = None,
    role_change: bool = True,
) -> tuple[str, str | None, float | None]:
    """Félicite un membre et retourne `(statut, message_id, retry_after)`.

    Le statut permet à l'appelant de distinguer une livraison confirmée
    d'une livraison incertaine : une réponse ambiguë ne doit jamais être
    traitée comme un échec autorisant une republication immédiate. Le
    troisième élément porte le `Retry-After` d'un 429, sinon `None`.
    """
    identifiant = str(user_id)
    return _publier_niveaux_statut({
        "content": _contenu_niveau(identifiant, niveau, titre, role, role_change),
        "username": "🛰️ Sentinelle · niveaux",
        "allowed_mentions": {"parse": ["users"]},
    })


def annoncer_niveau(user_id: str | int, nom: str | None, niveau: int,
                    titre: str | None = None,
                    role: str | None = None,
                    role_change: bool = True) -> bool:
    """Félicite publiquement un membre qui change de palier ou de rôle.

    `role` est le rôle Discord réellement attribué (ou None si l'attribution
    a échoué) : l'annonce doit le nommer, pas seulement le titre du palier.

    `role_change=False` signifie que le membre avait déjà ce rôle (les grades
    d'une même catégorie partagent le rôle) : on dit « ton rôle reste » au
    lieu de faire croire à une nouvelle attribution (retour 16/11).

    Conservée pour les appelants qui n'ont besoin que d'un booléen ; le
    chemin des paliers utilise `annoncer_niveau_statut`.
    """
    statut, _, _ = annoncer_niveau_statut(
        user_id, nom, niveau, titre, role=role, role_change=role_change
    )
    return statut == ENVOI_ENVOYEE


def annoncer_quete(
    user_id: str | int,
    nom: str | None,
    recompenses: list[dict],
) -> bool:
    """Annonce dans #niveaux les quêtes nouvellement terminées.

    Les récompenses sont versées par `quetes.verifier_et_recompenser` ;
    cette fonction ne reçoit que les lignes réellement créées, donc un
    second passage ne reposte pas. Le webhook est celui des niveaux :
    même salon public, même garde-fou contre un webhook privé.
    """
    if not recompenses:
        return False
    identifiant = str(user_id)
    auteur = (
        f"<@{identifiant}>" if identifiant.isdigit()
        else f"**{nom or 'Un membre'}**"
    )
    lignes = []
    for recompense in recompenses:
        quete = recompense.get("quete") or {}
        portee = quetes.PORTEE_LIBELLES.get(
            str(recompense.get("portee") or ""), "Quête"
        )
        lignes.append(
            f"**{quete.get('titre', 'Quête')}** ({portee}) — "
            f"+{recompense.get('gagne', quete.get('xp', 0))} XP, "
            f"+{recompense.get('eclats', quete.get('eclats', 0))} ✨"
        )
    if len(lignes) == 1:
        contenu = f"🎯 **Quête accomplie !** {auteur} a terminé {lignes[0]}."
    else:
        contenu = (
            f"🎯 **Quêtes accomplies !** {auteur} a terminé :\n"
            + "\n".join(f"• {ligne}" for ligne in lignes)
        )
    return _publier_niveaux({
        "content": contenu,
        "username": "🛰️ Sentinelle · quêtes",
        "allowed_mentions": {"parse": ["users"]},
    })


def annoncer_saison(saison: dict) -> bool:
    """Dépose dans #niveaux l'annonce d'une saison qui vient d'ouvrir.

    Pas de mention : un changement de saison est une information. Le
    webhook public est celui des niveaux, avec la même garde contre un
    webhook privé. L'appelant est responsable de l'idempotence (une
    annonce par saison).
    """
    from sentinelle.core.saisons import embed_annonce

    return _publier_niveaux({
        "content": "",
        "username": "🛰️ Sentinelle · saisons",
        "embeds": [embed_annonce(saison).to_dict()],
        "allowed_mentions": {"parse": []},
    })


def annoncer_nouvelle_quete(
    portee: str,
    periode: str,
    quete: dict,
    extreme: dict | None = None,
) -> bool:
    """Droppe dans #niveaux l'annonce de la quête qui vient de commencer.

    Pas de mention : une nouvelle quête est une information, pas un ping
    général. Le webhook public est celui des niveaux, avec la même garde
    contre un webhook privé que les quêtes accomplies. L'appelant est
    responsable de l'idempotence (une annonce par période).
    """
    libelle = "hebdomadaire" if portee == "hebdo" else "mensuelle"
    lignes = [
        f"🎯 **Nouvelle quête {libelle} — "
        f"{quetes.libelle_cle_periode(portee, periode)}**",
        f"**{quetes.titre_avec_difficulte(quete)}** — "
        f"{quetes.description_avec_objectif(quete)}",
        f"🎁 **{quete['xp']} XP + {quete['eclats']} ✨** · "
        "/quetes pour ta progression",
    ]
    if extreme is not None:
        lignes.extend([
            "",
            "🔥 **Bonus extrême de la semaine** — "
            f"**{quetes.titre_avec_difficulte(extreme)}**",
            f"{quetes.description_avec_objectif(extreme)}",
            f"🎁 **{extreme['xp']} XP + {extreme['eclats']} ✨** · facultatif",
        ])
    return _publier_niveaux({
        "content": "\n".join(lignes),
        "username": "🛰️ Sentinelle · quêtes",
        "allowed_mentions": {"parse": []},
    })


def _ligne_general(etat: dict) -> str:
    nom = discord.utils.escape_markdown(str(etat.get("nom") or "Membre"))
    return f"**{etat['rang']}.** {nom} — niveau {etat['niveau']} ({etat['xp']} XP)"


def _ligne_hebdo(etat: dict) -> str:
    nom = discord.utils.escape_markdown(str(etat.get("nom") or "Membre"))
    return f"**{etat['rang']}.** {nom} — +{etat['xp_gagne']} XP cette semaine"


def construire_embed_recap(semaine: str | None = None) -> tuple[discord.Embed, str]:
    """Embed du récap : top 10 général + top 5 des gains de la semaine.

    Le radar `recap` ouvre la description ; le titre et les noms de champs
    restent en Unicode, Discord n'y rendant pas les custom emojis.
    """
    cle = semaine or niveaux.semaine_precedente()
    general = niveaux.classement(10)
    hebdo = niveaux.classement_hebdo(5, cle)

    description = (
        "Classement de la communauté — "
        f"**{niveaux.libelle_semaine(cle)}**"
    )
    emoji = public_style.emoji_public("recap")
    if emoji:
        description = f"{emoji} {description}"

    embed = discord.Embed(
        title="🏆 Récapitulatif de la semaine",
        description=description,
        color=0xF1C40F,
    )
    if general:
        embed.add_field(
            name="🏅 Top 10 général",
            value="\n".join(_ligne_general(etat) for etat in general),
            inline=False,
        )
    else:
        embed.add_field(
            name="🏅 Top 10 général",
            value="Aucun membre n'a encore gagné d'XP.",
            inline=False,
        )
    if hebdo:
        embed.add_field(
            name="📈 Top 5 de la semaine",
            value="\n".join(_ligne_hebdo(etat) for etat in hebdo),
            inline=False,
        )
    else:
        embed.add_field(
            name="📈 Top 5 de la semaine",
            value="Aucune XP gagnée sur cette semaine.",
            inline=False,
        )
    embed.set_footer(text="Classement de la communauté")
    return embed, cle


def envoyer_recap_hebdo(semaine: str | None = None) -> bool:
    """Publie le récap dans le salon des niveaux. Jamais bloquant."""
    embed, cle = construire_embed_recap(semaine)
    ok = _publier_niveaux({
        "embeds": [embed.to_dict()],
        "username": "🛰️ Sentinelle · niveaux",
    })
    if ok:
        logger.info("Récap hebdomadaire des niveaux envoyé (%s)", cle)
    return ok
