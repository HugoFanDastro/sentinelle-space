"""Amorçage idempotent du premier cycle de progression.

La base était prête (migration 010) mais aucune saison ni aucun événement
n'était actif : `/saison` et `/evenement` répondaient « rien d'actif ».
Ce module crée le premier cycle sur le serveur public, une seule fois.

Il est appelé au démarrage du scheduler, après l'autocheck (donc après
les migrations) et avant le lancement des jobs. Un redémarrage retrouve
la saison/l'événement actifs et ne crée rien. Les quêtes, elles, n'ont
pas besoin d'amorçage : leur rotation est calculée depuis la date.
"""

from __future__ import annotations

import logging
from datetime import date, timedelta

from sentinelle.core import evenements, niveaux, saisons
from sentinelle.core.config import config

logger = logging.getLogger(__name__)

NOM_SAISON = "Saison 1 — Cap sur les confins"
THEME_SAISON = (
    "42 jours pour explorer les confins du système solaire : "
    "gagne de l'XP, gravis les paliers et décroche le badge de pionnier."
)
BADGE_SAISON = "Pionnier des confins"
EMOJI_SAISON = "🌌"
MULTIPLICATEUR_SAISON = 1.0
DUREE_SAISON_JOURS = 42

NOM_EVENEMENT = "La Grande Veillée"
DESCRIPTION_EVENEMENT = (
    "Pendant une semaine, gagne de l'XP en participant à la vie du serveur. "
    "L'objectif est personnel : chaque membre qui l'atteint reçoit sa récompense."
)
OBJECTIF_EVENEMENT = 150
RECOMPENSE_XP_EVENEMENT = 60
RECOMPENSE_ECLATS_EVENEMENT = 25
DUREE_EVENEMENT_JOURS = 7


def _jour(jour: str | None) -> str:
    return str(jour or niveaux.jour_paris())


def _plus_tard(jour: str, jours: int) -> str:
    return (date.fromisoformat(jour) + timedelta(days=jours)).isoformat()


def _creer_saison(jour: str, environnement: str) -> tuple[dict | None, dict]:
    resultat = saisons.creer(
        NOM_SAISON,
        jour,
        _plus_tard(jour, DUREE_SAISON_JOURS),
        theme=THEME_SAISON,
        multiplicateur=MULTIPLICATEUR_SAISON,
        badge_nom=BADGE_SAISON,
        badge_emoji=EMOJI_SAISON,
        cree_par="amorçage automatique",
        environnement=environnement,
    )
    if resultat.get("ok"):
        return resultat["saison"], resultat

    # Si une saison close porte déjà ce nom (relance après clôture), on
    # ouvre une nouvelle saison datée plutôt que de rester sans saison.
    existante = saisons.trouver(NOM_SAISON, environnement)
    if existante is not None and existante.get("statut") == "close":
        nom_relance = f"{NOM_SAISON} ({jour})"
        resultat = saisons.creer(
            nom_relance,
            jour,
            _plus_tard(jour, DUREE_SAISON_JOURS),
            theme=THEME_SAISON,
            multiplicateur=MULTIPLICATEUR_SAISON,
            badge_nom=f"{BADGE_SAISON} {jour}",
            badge_emoji=EMOJI_SAISON,
            cree_par="amorçage automatique",
            environnement=environnement,
        )
        if resultat.get("ok"):
            return resultat["saison"], resultat
    return None, resultat


def _creer_evenement(jour: str, environnement: str) -> tuple[dict | None, dict]:
    resultat = evenements.creer(
        NOM_EVENEMENT,
        "xp",
        OBJECTIF_EVENEMENT,
        jour,
        _plus_tard(jour, DUREE_EVENEMENT_JOURS),
        description=DESCRIPTION_EVENEMENT,
        recompense_xp=RECOMPENSE_XP_EVENEMENT,
        recompense_eclats=RECOMPENSE_ECLATS_EVENEMENT,
        cree_par="amorçage automatique",
        environnement=environnement,
    )
    if resultat.get("ok"):
        return resultat["evenement"], resultat

    existant = evenements.trouver(NOM_EVENEMENT, environnement)
    if existant is not None:
        nom_relance = f"{NOM_EVENEMENT} ({jour})"
        resultat = evenements.creer(
            nom_relance,
            "xp",
            OBJECTIF_EVENEMENT,
            jour,
            _plus_tard(jour, DUREE_EVENEMENT_JOURS),
            description=DESCRIPTION_EVENEMENT,
            recompense_xp=RECOMPENSE_XP_EVENEMENT,
            recompense_eclats=RECOMPENSE_ECLATS_EVENEMENT,
            cree_par="amorçage automatique",
            environnement=environnement,
        )
        if resultat.get("ok"):
            return resultat["evenement"], resultat
    return None, resultat


def amorcer_cycle_initial(
    *,
    environnement: str = "prod",
    jour: str | None = None,
) -> dict:
    """Garantit une saison active et un événement actif.

    Ne fait rien sur une instance sans serveur public (sauf en `test`, où
    les tests peuvent appeler la fonction directement).
    """
    env = "test" if environnement == "test" else "prod"
    if env == "prod" and not int(getattr(config, "PUBLIC_GUILD_ID", 0) or 0):
        return {
            "ok": True,
            "ignore": "aucun serveur public configuré",
            "saison_creee": False,
            "evenement_cree": False,
        }
    jour = _jour(jour)
    erreurs: list[str] = []
    saison_creee = False
    evenement_cree = False
    evenement_demarre = False

    try:
        saisons.cloturer_expirees(env, jour=jour)
    except Exception as exc:
        erreurs.append(f"clôture des saisons expirées : {exc}")
        logger.exception("Amorçage : clôture des saisons expirées impossible")

    saison = saisons.saison_active(env)
    if saison is None:
        # Une sélection IA peut avoir été verrouillée avant le redémarrage :
        # elle prime sur la saison statique historique.
        try:
            from sentinelle.core import saisons_selection

            activation = saisons_selection.activer_saison_suivante(
                environnement=env, jour=jour
            )
            if activation.get("ok") and activation.get("saison") is not None:
                saison = activation["saison"]
                saison_creee = bool(activation.get("creee"))
        except Exception as exc:
            erreurs.append(f"saison sélectionnée : {exc}")
            logger.exception(
                "Amorçage : ouverture de la saison sélectionnée impossible"
            )

    if saison is None:
        saison, resultat = _creer_saison(jour, env)
        if saison is None:
            erreurs.append(
                "saison : " + str(resultat.get("erreur") or "création impossible")
            )
        else:
            saison_creee = True
            logger.info("🌌 Saison amorcée : %s (%s → %s)",
                        saison["nom"], saison["date_debut"], saison["date_fin"])
    elif saison_creee:
        logger.info("🌌 Saison ouverte depuis la sélection : %s (%s → %s)",
                    saison["nom"], saison["date_debut"], saison["date_fin"])
    else:
        logger.info("🌌 Saison déjà active : %s", saison["nom"])

    evenement = evenements.evenement_actif(env)
    if evenement is None:
        candidat = evenements.trouver(NOM_EVENEMENT, env)
        if (
            candidat is not None
            and candidat.get("statut") == "brouillon"
            and str(candidat.get("date_fin") or "") >= jour
        ):
            demarrage = evenements.demarrer(candidat["id"], env)
            if demarrage.get("ok"):
                evenement = demarrage["evenement"]
                evenement_demarre = True
            else:
                erreurs.append(
                    "événement : " + str(demarrage.get("erreur") or "démarrage impossible")
                )
        else:
            evenement, resultat = _creer_evenement(jour, env)
            if evenement is None:
                erreurs.append(
                    "événement : " + str(resultat.get("erreur") or "création impossible")
                )
            else:
                evenement_cree = True
                demarrage = evenements.demarrer(evenement["id"], env)
                if demarrage.get("ok"):
                    evenement = demarrage["evenement"]
                    evenement_demarre = True
                else:
                    erreurs.append(
                        "événement : "
                        + str(demarrage.get("erreur") or "démarrage impossible")
                    )
        if evenement is not None and evenement.get("statut") == "actif":
            logger.info(
                "🎪 Événement actif : %s (%s → %s, objectif %s XP)",
                evenement["nom"], evenement["date_debut"],
                evenement["date_fin"], evenement["objectif_valeur"],
            )
    else:
        logger.info("🎪 Événement déjà actif : %s", evenement["nom"])

    return {
        "ok": not erreurs,
        "saison": saison,
        "evenement": evenement,
        "saison_creee": saison_creee,
        "evenement_cree": evenement_cree,
        "evenement_demarre": evenement_demarre,
        "erreurs": erreurs,
    }