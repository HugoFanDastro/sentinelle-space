"""Quêtes hebdomadaires et mensuelles, calculées depuis le journal XP.

Une quête active par période. La rotation reste déterministe (semaine ISO
pour l'hebdo, mois pour la mensuelle), mais depuis le 16/11/2026 les admins
peuvent choisir la quête de la période suivante. La sélection est persistée
dans `quetes_selections`, ouverte pendant les 24 h qui précèdent le
basculement et verrouillée à l'instant du basculement, puis lue par
`/quetes`, le panneau public et les récompenses. Sans choix, la ligne
`rotation` sert de repli explicite.

Depuis le 22/11/2026, chaque période récente reçoit un catalogue de TROIS
quêtes (facile, moyen, difficile) aux métriques distinctes. Gemini propose
le thème et l'objectif à l'approche de la fenêtre ; le code valide les
bornes, fixe les récompenses et FIGE le catalogue dans `quetes_catalogues`.
Les identifiants des slots restent les IDs historiques, pour que les
boutons persistants et les sélections déjà enregistrées survivent à une
régénération. En cas d'échec Gemini, un repli statique diversifié prend le
relais ; la rotation sans choix utilise le slot moyen.

Les objectifs ont été RELEVÉS le 22/11/2026 (retour « les quêtes sont trop
faciles, on a 7 jours pour les faire ») : une quête hebdo moyenne demande
désormais une présence quasi quotidienne, pas quelques messages. Un
catalogue figé dont les objectifs ne respectent plus les bornes est
recalculé avant le début de sa période, jamais pendant.

Toutes les 4 semaines ISO, un BONUS « extrême » tombe en plus des deux
quêtes : objectif très élevé, récompense à la hauteur, et jamais imposé au
staff (il n'apparaît pas dans les boutons de sélection).

La progression est relue dans `xp_journal` et `quiz_reponses` ; une
récompense n'est versée qu'une fois par membre, quête et période.

Les récompenses de quête sont **exemptées du plafond quotidien** (comme
les récompenses de niveau) : elles ne doivent pas être perdues parce que
le membre a déjà beaucoup joué ce jour-là.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import discord

from sentinelle.core import database as db
from sentinelle.core import niveaux

logger = logging.getLogger(__name__)

TZ_PARIS = ZoneInfo("Europe/Paris")
PORTEES = ("hebdo", "mensuel")
PORTEE_LIBELLES = {
    "hebdo": "Hebdo", "mensuel": "Mensuel", "extreme": "Extrême",
}
STATUT_EN_ATTENTE = "en_attente"
STATUT_VERROUILLEE = "verrouillee"
SOURCE_ADMIN = "admin"
SOURCE_ROTATION = "rotation"
SOURCE_DROP = "drop"

#: Slots STABLES des boutons persistants et des lignes `quetes_selections`.
#: Les identifiants gardent leur nom historique même quand la métrique
#: change : Discord route les boutons par `custom_id` et une sélection
#: enregistrée ne doit jamais devenir orpheline après une régénération.
SLOTS = {
    "hebdo": ("hebdo_xp_120", "hebdo_vocal_20", "hebdo_quiz_3"),
    "mensuel": ("mois_xp_500", "mois_messages_30", "mois_daily_10"),
}

DIFFICULTES = ("facile", "moyen", "difficile")
DIFFICULTE_EXTREME = "extreme"
DIFFICULTE_LIBELLES = {
    "facile": "Facile",
    "moyen": "Moyen",
    "difficile": "Difficile",
    DIFFICULTE_EXTREME: "Extrême",
}
DIFFICULTE_BADGES = {
    "facile": "🟢",
    "moyen": "🟠",
    "difficile": "🔴",
    DIFFICULTE_EXTREME: "🔥",
}

#: Préfixes lisibles des éléments de `etat_quetes` (`extreme` est un bonus
#: qui tombe en plus des quêtes choisies, il n'est jamais un slot de bouton).
PORTEE_PREFIXES = {
    "hebdo": "🗓️ Hebdo",
    "mensuel": "📆 Mensuel",
    "extreme": "🌠 Bonus",
}
METRIQUES = {
    "xp": "XP gagnés",
    "vocal": "XP vocal",
    "quiz": "bonnes réponses",
    "messages": "messages",
    "daily": "dailies",
}

#: Bornes que l'IA ne peut PAS dépasser. Le code garde le dernier mot sur
#: l'équilibre du jeu : Gemini choisit le thème, la métrique et l'objectif
#: dans ces intervalles, jamais la récompense.
OBJECTIFS = {
    "hebdo": {
        "facile": {
            "xp": (150, 250),
            "vocal": (30, 60),
            "quiz": (3, 5),
            "messages": (40, 70),
            "daily": (3, 4),
        },
        "moyen": {
            "xp": (400, 650),
            "vocal": (100, 160),
            "quiz": (8, 11),
            "messages": (100, 160),
            "daily": (5, 6),
        },
        "difficile": {
            "xp": (800, 1200),
            "vocal": (200, 300),
            "quiz": (14, 18),
            "messages": (200, 280),
            "daily": (6, 7),
        },
    },
    "mensuel": {
        "facile": {
            "xp": (700, 1000),
            "vocal": (150, 250),
            "quiz": (10, 14),
            "messages": (150, 250),
            "daily": (10, 14),
        },
        "moyen": {
            "xp": (1800, 2600),
            "vocal": (400, 600),
            "quiz": (28, 40),
            "messages": (400, 650),
            "daily": (16, 20),
        },
        "difficile": {
            "xp": (3500, 5000),
            "vocal": (900, 1300),
            "quiz": (55, 70),
            "messages": (800, 1100),
            "daily": (24, 28),
        },
    },
}

#: (XP, Éclats) par difficulté — fixés par le code, pas par l'IA.
#: Retour 22/11 : les objectifs avaient été durcis (240 messages pour la
#: quête difficile) sans toucher aux récompenses ; 35 XP ne représentaient
#: que 7 % des 480 XP gagnés en envoyant ces 240 messages. Le barème est
#: désormais lisible : la difficulté paie vraiment, et l'extrême reste
#: au-dessus. Les Éclats progressent moins vite que l'XP pour ne pas vider
#: la boutique (badges 40 → 150 ✨).
#: Second passage du 22/11 : l'utilisateur veut être « vraiment alléché »
#: par l'XP → ×2 sur le barème ci-dessus (60 / 120 / 240 XP hebdo,
#: 160 / 320 / 600 XP mensuel). Les Éclats restent inchangés : ils ne sont
#: pas la carotte demandée et la boutique doit garder ses prix.
RECOMPENSES = {
    "hebdo": {
        "facile": (60, 10),
        "moyen": (120, 18),
        "difficile": (240, 30),
    },
    "mensuel": {
        "facile": (160, 25),
        "moyen": (320, 45),
        "difficile": (600, 80),
    },
}

#: Bonus extrême hebdomadaire : objectifs fixes (pas de génération IA) et
#: récompense fixée par le code. Il tombe toutes les 4 semaines ISO.
RECOMPENSE_EXTREME_HEBDO = (400, 60)
EXTREME_TOUTES_LES_SEMAINES = 4
EXTREMES_HEBDO = (
    {
        "metric": "xp",
        "objectif": 1200,
        "titre": "Saut interstellaire",
        "description": (
            "Gagne {objectif} XP cette semaine (hors quêtes) et fais passer "
            "ton profil en distorsion."
        ),
    },
    {
        "metric": "messages",
        "objectif": 300,
        "titre": "Relais permanent",
        "description": (
            "Envoie {objectif} messages cette semaine pour maintenir la "
            "liaison avec la station, sans interruption."
        ),
    },
    {
        "metric": "vocal",
        "objectif": 300,
        "titre": "Quart de veille prolongé",
        "description": (
            "Gagne {objectif} XP en vocal cette semaine, en restant en "
            "orbite avec l'équipage."
        ),
    },
    {
        "metric": "quiz",
        "objectif": 18,
        "titre": "Carte du ciel complète",
        "description": (
            "Donne {objectif} bonnes réponses au quiz cette semaine pour "
            "cartographier tout le secteur."
        ),
    },
)

#: Origine d'un catalogue stocké. `legacy` n'est jamais écrit en base :
#: c'est le repli des périodes antérieures à la migration 016.
ORIGINE_GEMINI = "gemini"
ORIGINE_FALLBACK = "fallback"
ORIGINE_LEGACY = "legacy"

#: Génération IA : au plus deux appels par jour (un catalogue par portée
#: dont la fenêtre approche), puis cache permanent dans `quetes_catalogues`.
#: Même hôte Gemini que `anecdotes` et `quiz` ; aucun cron dédié.

QUETES_HEBDO = (
    {
        "id": "hebdo_xp_120",
        "titre": "Cap vers l'orbite",
        "description": "Gagne 120 XP cette semaine (hors quêtes).",
        "metric": "xp",
        "objectif": 120,
        "xp": 20,
        "eclats": 10,
    },
    {
        "id": "hebdo_vocal_20",
        "titre": "Veille de nuit",
        "description": "Gagne 20 XP en vocal cette semaine.",
        "metric": "vocal",
        "objectif": 20,
        "xp": 20,
        "eclats": 10,
    },
    {
        "id": "hebdo_quiz_3",
        "titre": "Esprit d'équipage",
        "description": "Donne 3 bonnes réponses au quiz cette semaine.",
        "metric": "quiz",
        "objectif": 3,
        "xp": 25,
        "eclats": 10,
    },
)

QUETES_MENSUEL = (
    {
        "id": "mois_xp_500",
        "titre": "Marathon orbital",
        "description": "Gagne 500 XP ce mois-ci (hors quêtes).",
        "metric": "xp",
        "objectif": 500,
        "xp": 60,
        "eclats": 30,
    },
    {
        "id": "mois_messages_30",
        "titre": "Relais de la station",
        "description": "Envoie 30 messages ce mois-ci.",
        "metric": "messages",
        "objectif": 30,
        "xp": 50,
        "eclats": 25,
    },
    {
        "id": "mois_daily_10",
        "titre": "Série cosmique",
        "description": "Réclame ton daily 10 jours ce mois-ci.",
        "metric": "daily",
        "objectif": 10,
        "xp": 60,
        "eclats": 30,
    },
)


def _env(environnement: str | None) -> str:
    return "test" if environnement == "test" else "prod"


def _moment(jour: str) -> datetime:
    return datetime.fromisoformat(f"{jour}T12:00:00")


def _periodes(jour: str) -> tuple[str, str]:
    moment = _moment(jour)
    return niveaux.semaine_iso(moment), niveaux.mois_iso(moment)


def _quete_active(catalogue: tuple, index: int) -> dict:
    return dict(catalogue[index % len(catalogue)])


def _catalogue_legacy(portee: str) -> tuple:
    return QUETES_HEBDO if portee == "hebdo" else QUETES_MENSUEL


def badge_difficulte(quete: dict) -> str:
    """Pastille de difficulté, vide pour une quête historique."""
    return DIFFICULTE_BADGES.get(
        str(quete.get("difficulte") or "").strip().lower(), ""
    )


def libelle_difficulte(quete: dict) -> str:
    """Libellé capitalisé de la difficulté, vide pour le catalogue legacy."""
    return DIFFICULTE_LIBELLES.get(
        str(quete.get("difficulte") or "").strip().lower(), ""
    )


def libelle_metrique(metric: str) -> str:
    return METRIQUES.get(str(metric or ""), str(metric or ""))


def prefixe_portee(portee: str) -> str:
    """Préfixe lisible d'un élément de `etat_quetes` (hebdo/mensuel/extrême)."""
    return PORTEE_PREFIXES.get(str(portee or ""), PORTEE_PREFIXES["mensuel"])


def titre_avec_difficulte(quete: dict) -> str:
    """Titre précédé de sa difficulté quand elle existe (catalogue généré)."""
    badge = badge_difficulte(quete)
    if not badge:
        return str(quete.get("titre") or "")
    return f"{badge} {libelle_difficulte(quete)} · {quete.get('titre', '')}"


def _lire_catalogue(
    portee: str, periode: str, environnement: str = "prod"
) -> tuple[tuple[dict, ...], str] | None:
    """Lit et vérifie le catalogue figé d'une période, ou None.

    Une ligne corrompue est signalée puis ignorée : le repli legacy garde le
    bot utilisable, et `garantir_catalogue` pourra la remplacer.
    """
    if portee not in PORTEES:
        return None
    env = _env(environnement)
    try:
        conn = db.get_connection()
    except Exception:
        logger.warning(
            "Quêtes : lecture du catalogue %s/%s impossible — repli legacy",
            portee, periode, exc_info=True,
        )
        return None
    try:
        ligne = conn.execute(
            """
            SELECT quetes, source FROM quetes_catalogues
            WHERE portee = ? AND periode = ? AND environnement = ?
            """,
            (portee, str(periode), env),
        ).fetchone()
    except Exception:
        logger.warning(
            "Quêtes : catalogue %s/%s illisible — repli legacy",
            portee, periode, exc_info=True,
        )
        return None
    finally:
        conn.close()

    if ligne is None:
        return None
    try:
        quetes = json.loads(ligne["quetes"])
    except (TypeError, ValueError):
        logger.warning(
            "Quêtes : catalogue %s/%s n'est pas du JSON valide — repli legacy",
            portee, periode,
        )
        return None
    if not isinstance(quetes, list) or len(quetes) != len(DIFFICULTES):
        logger.warning(
            "Quêtes : catalogue %s/%s n'a pas trois quêtes — repli legacy",
            portee, periode,
        )
        return None

    resultat = []
    for index, difficulte in enumerate(DIFFICULTES):
        quete = quetes[index]
        if not isinstance(quete, dict):
            logger.warning(
                "Quêtes : catalogue %s/%s corrompu (slot %s) — repli legacy",
                portee, periode, index,
            )
            return None
        if (
            str(quete.get("id") or "") != SLOTS[portee][index]
            or str(quete.get("difficulte") or "") != difficulte
            or str(quete.get("metric") or "") not in METRIQUES
            or not isinstance(quete.get("objectif"), int)
        ):
            logger.warning(
                "Quêtes : catalogue %s/%s invalide (slot %s) — repli legacy",
                portee, periode, index,
            )
            return None
        # Les récompenses sont un barème du CODE, pas une donnée du
        # catalogue : une semaine déjà figée avant un rééquilibrage doit
        # afficher et verser le barème actuel (retour 22/11 : 35 XP pour
        # 240 messages), tout en conservant ses objectifs et son thème.
        xp, eclats = RECOMPENSES[portee][difficulte]
        resultat.append({**quete, "xp": xp, "eclats": eclats})
    return tuple(resultat), str(ligne["source"] or ORIGINE_LEGACY)


def catalogue_avec_source(
    portee: str, periode: str, environnement: str = "prod"
) -> tuple[tuple[dict, ...], str]:
    """Catalogue d'une période et son origine (`gemini`, `fallback`, `legacy`)."""
    if portee not in PORTEES:
        raise ValueError(f"portée inconnue : {portee}")
    stocke = _lire_catalogue(portee, periode, environnement)
    if stocke is not None:
        return stocke
    return _catalogue_legacy(portee), ORIGINE_LEGACY


def catalogue_pour(
    portee: str, periode: str, environnement: str = "prod"
) -> tuple[dict, ...]:
    """Catalogue applicable à une période (généré, sinon legacy)."""
    return catalogue_avec_source(portee, periode, environnement)[0]


def _texte_propre(valeur, minimum: int, maximum: int) -> str | None:
    """Nettoie un champ IA : pas de saut de ligne ni de markdown Discord."""
    texte = " ".join(str(valeur or "").split())
    for caractere in ("*", "_", "`", "~", "|"):
        texte = texte.replace(caractere, "")
    if len(texte) < minimum or len(texte) > maximum:
        return None
    return texte


def _entier(valeur) -> int | None:
    if isinstance(valeur, bool):
        return None
    try:
        return int(valeur)
    except (TypeError, ValueError):
        return None


def _prompt_catalogue(portee: str, periode: str) -> str:
    """Prompt strict : l'IA propose, le code valide et fixe les récompenses."""
    libelle = libelle_cle_periode(portee, periode)
    bornes = "\n".join(
        f"- {difficulte} : " + ", ".join(
            f"{metric} entre {minimum} et {maximum}"
            for metric, (minimum, maximum) in OBJECTIFS[portee][difficulte].items()
        )
        for difficulte in DIFFICULTES
    )
    return (
        "Tu conçois le catalogue de quêtes d'une communauté francophone "
        "d'astronomie et d'espace (Sentinelle Spatiale).\n"
        f"Portée : {portee} ({libelle}).\n"
        "Retourne UNIQUEMENT un tableau JSON de 3 objets, dans cet ordre : "
        "facile, moyen, difficile. Aucun texte avant ou après.\n"
        "Chaque objet contient exactement : difficulte, metric, objectif, "
        "titre, description.\n"
        'Exemple de forme : {"difficulte":"facile","metric":"messages",'
        '"objectif":45,"titre":"Silence radio","description":'
        '"Envoie {objectif} messages cette semaine pour garder le contact."}\n'
        "Contraintes :\n"
        "- les trois métriques doivent être DIFFÉRENTES ;\n"
        "- 'facile' = rythme léger mais régulier sur toute la semaine, "
        "'moyen' = présence quasi quotidienne, 'difficile' = très assidu et "
        "proche du plafond d'activité ; les objectifs sont des DÉFIS, pas "
        "des formalités ;\n"
        "- titre de 3 à 60 caractères, unique, thème spatial/astronomique ;\n"
        "- description de 20 à 180 caractères, ton chaleureux et concret, "
        "avec le marqueur {objectif} UNE SEULE FOIS (il sera remplacé par "
        "le nombre) ;\n"
        "- aucune mention Discord, aucun lien, aucune publicité, aucun "
        "markdown ;\n"
        "- ne propose NI récompense NI difficulté supplémentaire : le code "
        "les fixe.\n"
        "Bornes d'objectif à respecter strictement :\n"
        f"{bornes}\n"
        "Métriques autorisées : xp (XP gagnés hors quêtes), vocal (XP en "
        "vocal), quiz (bonnes réponses), messages (messages envoyés), "
        "daily (dailies réclamés)."
    )


def _assembler_catalogue(
    portee: str, par_difficulte: dict[str, dict]
) -> tuple[dict, ...]:
    """Ajoute les slots stables et les récompenses fixées par le code."""
    resultat = []
    for index, difficulte in enumerate(DIFFICULTES):
        quete = par_difficulte[difficulte]
        xp, eclats = RECOMPENSES[portee][difficulte]
        resultat.append({
            "id": SLOTS[portee][index],
            "slot": index,
            "difficulte": difficulte,
            "metric": quete["metric"],
            "objectif": int(quete["objectif"]),
            "titre": quete["titre"],
            "description": quete["description"],
            "xp": xp,
            "eclats": eclats,
        })
    return tuple(resultat)


def _valider_catalogue(
    portee: str, reponse
) -> tuple[tuple[dict, ...] | None, str]:
    """Valide le JSON Gemini ; toute anomalie rejette le lot entier."""
    if not isinstance(reponse, list) or len(reponse) != len(DIFFICULTES):
        return None, "trois quêtes attendues"

    par_difficulte: dict[str, dict] = {}
    metriques: set[str] = set()
    titres: set[str] = set()
    for item in reponse:
        if not isinstance(item, dict):
            return None, "objet de quête attendu"
        difficulte = str(item.get("difficulte") or "").strip().lower()
        metric = str(item.get("metric") or "").strip().lower()
        if difficulte not in DIFFICULTES:
            return None, f"difficulté inconnue ({difficulte})"
        if difficulte in par_difficulte:
            return None, f"difficulté en double ({difficulte})"
        if metric not in METRIQUES:
            return None, f"métrique inconnue ({metric})"

        objectif = _entier(item.get("objectif"))
        if objectif is None:
            return None, "objectif non entier"
        minimum, maximum = OBJECTIFS[portee][difficulte][metric]
        if not minimum <= objectif <= maximum:
            return None, (
                f"objectif {objectif} hors bornes pour {difficulte}/{metric} "
                f"({minimum}-{maximum})"
            )

        titre = _texte_propre(item.get("titre"), 3, 60)
        if not titre:
            return None, "titre absent ou hors longueur"
        if any(
            interdit in titre.lower()
            for interdit in ("@everyone", "@here", "<@", "<#", "http://", "https://")
        ):
            return None, "titre avec mention ou lien"
        if titre.casefold() in titres:
            return None, f"titre en double ({titre})"

        description = _texte_propre(item.get("description"), 20, 180)
        if not description:
            return None, "description absente ou hors longueur"
        if description.count("{objectif}") != 1:
            return None, "marqueur {objectif} absent ou en double"
        sans_marqueur = description.replace("{objectif}", "")
        if "{" in sans_marqueur or "}" in sans_marqueur:
            return None, "accolade non autorisée dans la description"
        if any(
            interdit in description.lower()
            for interdit in ("@everyone", "@here", "<@", "<#", "http://", "https://")
        ):
            return None, "description avec mention ou lien"

        par_difficulte[difficulte] = {
            "metric": metric,
            "objectif": objectif,
            "titre": titre,
            "description": description.replace("{objectif}", str(objectif)),
        }
        metriques.add(metric)
        titres.add(titre.casefold())

    if set(par_difficulte) != set(DIFFICULTES):
        return None, "les trois difficultés ne sont pas présentes"
    if len(metriques) != len(DIFFICULTES):
        return None, "les trois métriques ne sont pas distinctes"
    return _assembler_catalogue(portee, par_difficulte), ""


def catalogue_statique_diversifie(portee: str) -> tuple[dict, ...]:
    """Repli local : trois difficultés, trois métriques, aucun appel réseau."""
    if portee == "hebdo":
        par_difficulte = {
            "facile": {
                "metric": "messages",
                "objectif": 45,
                "titre": "Silence radio",
                "description": (
                    "Envoie {objectif} messages cette semaine pour garder "
                    "le contact avec l'équipage."
                ),
            },
            "moyen": {
                "metric": "vocal",
                "objectif": 120,
                "titre": "Veille de nuit",
                "description": (
                    "Gagne {objectif} XP en vocal cette semaine, en restant "
                    "à l'écoute de la station."
                ),
            },
            "difficile": {
                "metric": "xp",
                "objectif": 900,
                "titre": "Cap vers l'orbite",
                "description": (
                    "Gagne {objectif} XP cette semaine (hors quêtes) et fais "
                    "décoller ton profil."
                ),
            },
        }
    elif portee == "mensuel":
        par_difficulte = {
            "facile": {
                "metric": "messages",
                "objectif": 180,
                "titre": "Journal de bord",
                "description": (
                    "Envoie {objectif} messages ce mois-ci pour animer la "
                    "station."
                ),
            },
            "moyen": {
                "metric": "daily",
                "objectif": 18,
                "titre": "Série cosmique",
                "description": (
                    "Réclame ton daily {objectif} jours ce mois-ci pour "
                    "entretenir la routine."
                ),
            },
            "difficile": {
                "metric": "xp",
                "objectif": 4200,
                "titre": "Marathon orbital",
                "description": (
                    "Gagne {objectif} XP ce mois-ci (hors quêtes) et boucle "
                    "un tour complet."
                ),
            },
        }
    else:
        raise ValueError(f"portée inconnue : {portee}")

    for quete in par_difficulte.values():
        quete["description"] = quete["description"].replace(
            "{objectif}", str(quete["objectif"])
        )
    return _assembler_catalogue(portee, par_difficulte)


_SERVICE_GEMINI = None


def _service_gemini():
    """Client Gemini borné pour les quêtes (jamais le client partagé APOD)."""
    global _SERVICE_GEMINI
    if _SERVICE_GEMINI is not None:
        return _SERVICE_GEMINI
    if not os.getenv("GEMINI_API_KEY"):
        return None
    try:
        from sentinelle.modules.apod.translation_service import (
            APODTranslationService,
        )

        # Un prompt de catalogue est plus long qu'un simple titre APOD :
        # mesuré le 22/11, 8 s ne laissent pas le temps au modèle de finir
        # (tous les replis échouent), alors que 20 s renvoient un JSON valide.
        _SERVICE_GEMINI = APODTranslationService(timeout_ms=20000)
        return _SERVICE_GEMINI
    except Exception as exc:
        logger.warning("Quêtes : client Gemini indisponible (%s)", exc)
        return None


def _demander_json(prompt: str):
    service = _service_gemini()
    if service is None:
        return None
    from sentinelle.core import gemini_utils

    return gemini_utils.demander_json(service, prompt, type_attendu=list)


def generer_catalogue(
    portee: str, periode: str, *, demander_json=None
) -> tuple[tuple[dict, ...], str]:
    """Génère et valide un catalogue ; retombe sur le lot statique diversifié."""
    if portee not in PORTEES:
        raise ValueError(f"portée inconnue : {portee}")
    demandeur = demander_json or _demander_json
    try:
        reponse = demandeur(_prompt_catalogue(portee, periode))
    except Exception:
        logger.warning(
            "Quêtes : Gemini indisponible pour %s/%s — repli statique diversifié",
            portee, periode, exc_info=True,
        )
        return catalogue_statique_diversifie(portee), ORIGINE_FALLBACK

    if not reponse:
        logger.warning(
            "Quêtes : Gemini n'a pas renvoyé de catalogue pour %s/%s — "
            "repli statique diversifié",
            portee, periode,
        )
        return catalogue_statique_diversifie(portee), ORIGINE_FALLBACK

    catalogue, motif = _valider_catalogue(portee, reponse)
    if catalogue is None:
        logger.warning(
            "Quêtes : catalogue Gemini refusé pour %s/%s (%s) — "
            "repli statique diversifié",
            portee, periode, motif,
        )
        return catalogue_statique_diversifie(portee), ORIGINE_FALLBACK

    logger.info(
        "🎯 Quêtes : catalogue Gemini %s/%s — %s",
        portee,
        periode,
        " · ".join(
            f"{quete['difficulte']}/{quete['metric']} {quete['objectif']}"
            for quete in catalogue
        ),
    )
    return catalogue, ORIGINE_GEMINI


def enregistrer_catalogue(
    portee: str,
    periode: str,
    quetes_catalogue: tuple[dict, ...],
    source: str,
    *,
    environnement: str = "prod",
    maintenant: datetime | None = None,
) -> None:
    """Écrit le catalogue de la période (une seule version, immuable)."""
    env = _env(environnement)
    genere_le = _maintenant(maintenant).astimezone(timezone.utc).isoformat(
        timespec="seconds"
    )
    conn = db.get_connection()
    try:
        conn.execute(
            """
            INSERT INTO quetes_catalogues
                (portee, periode, environnement, quetes, source, genere_le)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(portee, periode, environnement) DO UPDATE SET
                quetes = excluded.quetes,
                source = excluded.source,
                genere_le = excluded.genere_le
            """,
            (
                portee,
                str(periode),
                env,
                json.dumps([dict(q) for q in quetes_catalogue], ensure_ascii=False),
                str(source),
                genere_le,
            ),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _normaliser_rotation(
    portee: str, periode: str, environnement: str = "prod"
) -> bool:
    """Ramène une rotation en attente sur le slot MOYEN du nouveau catalogue.

    La ligne W48 de production avait été créée avant la migration avec
    `hebdo_xp_120` (ancien slot 1). Sans cette normalisation, le repli
    automatique resterait sur la quête facile alors que le nouveau contrat
    veut le niveau moyen. Un choix admin ou une ligne verrouillée n'est
    jamais touché.
    """
    env = _env(environnement)
    conn = db.get_connection()
    try:
        ligne = _ligne_selection(conn, portee, periode, env)
        if (
            ligne is None
            or ligne["source"] != SOURCE_ROTATION
            or ligne["statut"] != STATUT_EN_ATTENTE
        ):
            return False
        moyenne = _quete_rotation(portee, periode, env)
        if str(ligne["quete_id"]) == str(moyenne["id"]):
            return False
        conn.execute(
            "UPDATE quetes_selections SET quete_id = ? WHERE id = ?",
            (moyenne["id"], ligne["id"]),
        )
        conn.commit()
        logger.info(
            "Quêtes : rotation %s/%s normalisée sur le slot moyen (%s)",
            portee, periode, moyenne["id"],
        )
        return True
    except Exception:
        conn.rollback()
        logger.exception(
            "Quêtes : normalisation de la rotation %s/%s impossible",
            portee, periode,
        )
        return False
    finally:
        conn.close()


def _catalogue_hors_bornes(portee: str, catalogue: tuple[dict, ...]) -> bool:
    """Vrai si un objectif figé ne respecte plus les bornes d'équilibrage.

    Un relèvement de difficulté (22/11/2026) ne doit pas laisser la période
    suivante sur les anciens chiffres : le catalogue est recalculé AVANT
    son début, jamais pendant. Une ligne corrompue est aussi considérée
    hors bornes et remplacée.
    """
    for quete in catalogue:
        difficulte = str(quete.get("difficulte") or "")
        metric = str(quete.get("metric") or "")
        objectif = quete.get("objectif")
        bornes = OBJECTIFS.get(portee, {}).get(difficulte, {}).get(metric)
        if bornes is None or not isinstance(objectif, int):
            return True
        if not bornes[0] <= objectif <= bornes[1]:
            return True
    return False


def garantir_catalogue(
    portee: str,
    periode: str,
    *,
    environnement: str = "prod",
    maintenant: datetime | None = None,
    demander_json=None,
) -> dict:
    """Garantit un catalogue figé pour la période, sans écraser un choix.

    - catalogue déjà stocké et dans les bornes : il est conservé
      (immuabilité de la période) ;
    - catalogue hors bornes (rééquilibrage) ou repli statique : recalculé
      avant le début de la période, sans écraser un choix verrouillé ;
    - choix admin ou sélection verrouillée : aucune génération, le legacy
      reste la référence de cette période ;
    - rotation en attente : génération puis normalisation sur le slot moyen.
    """
    if portee not in PORTEES:
        raise ValueError(f"portée inconnue : {portee}")
    env = _env(environnement)
    stocke = _lire_catalogue(portee, periode, env)
    if stocke is not None:
        # Un repli statique n'est PAS définitif : tant que la période n'a pas
        # de choix admin et n'est pas verrouillée, un prochain cycle peut
        # retenter Gemini et remplacer le lot statique par un vrai catalogue.
        # Même logique pour un catalogue dont les objectifs sont sortis des
        # bornes après un rééquilibrage : il est recalculé avant le début.
        if stocke[1] == ORIGINE_FALLBACK or _catalogue_hors_bornes(
            portee, stocke[0]
        ):
            conn = db.get_connection()
            try:
                ligne = _ligne_selection(conn, portee, periode, env)
            finally:
                conn.close()
            if ligne is None or (
                ligne["source"] == SOURCE_ROTATION
                and ligne["statut"] == STATUT_EN_ATTENTE
            ):
                catalogue, nouvelle_source = generer_catalogue(
                    portee, periode, demander_json=demander_json
                )
                # Un catalogue hors bornes est INVALIDE, même si Gemini est
                # indisponible : le repli statique (lui aussi recalibré) doit
                # le remplacer. Un simple repli statique déjà conforme, lui,
                # reste en place jusqu'au retour de Gemini.
                if (
                    nouvelle_source == ORIGINE_GEMINI
                    or _catalogue_hors_bornes(portee, stocke[0])
                ):
                    try:
                        enregistrer_catalogue(
                            portee, periode, catalogue, nouvelle_source,
                            environnement=env, maintenant=maintenant,
                        )
                    except Exception:
                        logger.exception(
                            "Quêtes : catalogue de secours non enregistré "
                            "pour %s/%s",
                            portee, periode,
                        )
                    else:
                        normalisee = _normaliser_rotation(
                            portee, periode, env
                        )
                        logger.info(
                            "Quêtes : catalogue %s/%s recalibré (%s)",
                            portee, periode, nouvelle_source,
                        )
                        return {
                            "portee": portee,
                            "periode": str(periode),
                            "generee": True,
                            "stockee": True,
                            "source": nouvelle_source,
                            "normalisee": normalisee,
                        }
                else:
                    logger.info(
                        "Quêtes : repli %s/%s conservé (Gemini toujours "
                        "indisponible)",
                        portee, periode,
                    )
        normalisee = _normaliser_rotation(portee, periode, env)
        return {
            "portee": portee,
            "periode": str(periode),
            "generee": False,
            "stockee": True,
            "source": stocke[1],
            "normalisee": normalisee,
        }

    conn = db.get_connection()
    try:
        ligne = _ligne_selection(conn, portee, periode, env)
    finally:
        conn.close()
    if ligne is not None and (
        ligne["source"] == SOURCE_ADMIN
        or ligne["statut"] == STATUT_VERROUILLEE
    ):
        raison = (
            "selection_admin"
            if ligne["source"] == SOURCE_ADMIN
            else "selection_verrouillee"
        )
        logger.info(
            "Quêtes : catalogue %s/%s non généré (%s) — legacy conservé",
            portee, periode, raison,
        )
        return {
            "portee": portee,
            "periode": str(periode),
            "generee": False,
            "stockee": False,
            "source": ORIGINE_LEGACY,
            "raison": raison,
            "normalisee": False,
        }

    catalogue, source = generer_catalogue(
        portee, periode, demander_json=demander_json
    )
    try:
        enregistrer_catalogue(
            portee, periode, catalogue, source,
            environnement=env, maintenant=maintenant,
        )
        stockee = True
    except Exception:
        logger.exception(
            "Quêtes : catalogue %s/%s non enregistré — le cycle continue",
            portee, periode,
        )
        stockee = False
    normalisee = _normaliser_rotation(portee, periode, env) if stockee else False
    return {
        "portee": portee,
        "periode": str(periode),
        "generee": True,
        "stockee": stockee,
        "source": source,
        "normalisee": normalisee,
    }


def generer_catalogues_si_besoin(
    *, maintenant: datetime | None = None, demander_json=None
) -> dict:
    """Génère les catalogues des portées dont la fenêtre approche (48 h).

    On ne touche jamais à la période EN COURS : le panneau public et les
    objectifs d'une semaine commencée restent stables. Le catalogue de la
    période suivante est créé avant l'ouverture de la sélection, puis figé.
    """
    now = _maintenant(maintenant)
    resultats = {}
    for portee in PORTEES:
        cible = periode_suivante(portee, now)
        if now < cible["ouverture"] - timedelta(hours=48):
            # Juste après le basculement, la période COURANTE peut encore
            # porter un catalogue hors bornes (déploiement du lundi matin,
            # après minuit). On ne regarde que les 24 premières heures, et
            # `garantir_catalogue` ne touche jamais un choix verrouillé.
            courante = periode_courante(portee, now)
            if now < courante["debut"] + timedelta(hours=24):
                catalogue_courant, source_courant = catalogue_avec_source(
                    portee, courante["periode"]
                )
                # Ne pas relancer Gemini pour un catalogue DÉJÀ conforme :
                # au basculement de lundi, l'annonce publique ne doit pas
                # attendre une rafale 429/503. Seuls le legacy et un
                # catalogue hors bornes déclenchent le recalibrage.
                if source_courant == ORIGINE_LEGACY or _catalogue_hors_bornes(
                    portee, catalogue_courant
                ):
                    resultats[portee] = garantir_catalogue(
                        portee,
                        courante["periode"],
                        maintenant=now,
                        demander_json=demander_json,
                    )
            continue
        resultats[portee] = garantir_catalogue(
            portee,
            cible["periode"],
            maintenant=now,
            demander_json=demander_json,
        )
    return resultats


def _maintenant(moment: datetime | None = None) -> datetime:
    """Instant Paris aware, sans jamais comparer naïf et aware."""
    moment = moment or datetime.now(TZ_PARIS)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=TZ_PARIS)
    return moment.astimezone(TZ_PARIS)


def _minuit(jour: date) -> datetime:
    return datetime.combine(jour, time.min, tzinfo=TZ_PARIS)


def _debut_periode(portee: str, moment: datetime | None = None) -> datetime:
    """Lundi 00:00 ou 1er du mois 00:00 de la période contenant `moment`."""
    if portee not in PORTEES:
        raise ValueError(f"portée inconnue : {portee}")
    jour = _maintenant(moment).date()
    if portee == "hebdo":
        return _minuit(jour - timedelta(days=jour.weekday()))
    return _minuit(date(jour.year, jour.month, 1))


def _debut_suivante(portee: str, moment: datetime | None = None) -> datetime:
    """Début de la période qui commence après `moment`."""
    debut = _debut_periode(portee, moment)
    if portee == "hebdo":
        return debut + timedelta(days=7)
    jour = debut.date()
    if jour.month == 12:
        return _minuit(date(jour.year + 1, 1, 1))
    return _minuit(date(jour.year, jour.month + 1, 1))


def _cle_periode(portee: str, debut: datetime) -> str:
    return niveaux.semaine_iso(debut) if portee == "hebdo" else niveaux.mois_iso(debut)


def _paquet_periode(portee: str, debut: datetime) -> dict:
    ouverture = debut - timedelta(hours=24)
    return {
        "portee": portee,
        "periode": _cle_periode(portee, debut),
        "debut": debut,
        "ouverture": ouverture,
        "echeance": debut,
        "debut_iso": debut.astimezone(timezone.utc).isoformat(timespec="seconds"),
        "ouverture_iso": ouverture.astimezone(timezone.utc).isoformat(timespec="seconds"),
        "echeance_iso": debut.astimezone(timezone.utc).isoformat(timespec="seconds"),
    }


def periode_courante(portee: str, moment: datetime | None = None) -> dict:
    """Période en cours, avec l'ouverture de la sélection et son échéance."""
    return _paquet_periode(portee, _debut_periode(portee, moment))


def periode_suivante(portee: str, moment: datetime | None = None) -> dict:
    """Période que les admins peuvent encore choisir (la suivante)."""
    return _paquet_periode(portee, _debut_suivante(portee, moment))


def libelle_cle_periode(portee: str, periode: str) -> str:
    """Libellé lisible d'une clé `2026-W46` ou `2026-11`."""
    if portee == "hebdo":
        return niveaux.libelle_semaine(periode)
    return niveaux.libelle_mois(periode)


def echeance_libelle(echeance: datetime | str) -> str:
    """Échéance en heure de Paris, lisible dans Discord."""
    if isinstance(echeance, str):
        echeance = datetime.fromisoformat(echeance.replace("Z", "+00:00"))
    if echeance.tzinfo is None:
        echeance = echeance.replace(tzinfo=timezone.utc)
    return echeance.astimezone(TZ_PARIS).strftime("%d/%m/%Y à %H:%M (Paris)")


def _quete_par_id(
    portee: str,
    quete_id: str,
    periode: str | None = None,
    environnement: str = "prod",
) -> dict | None:
    """Résout un slot dans le catalogue de la période, sinon le legacy."""
    if periode:
        for quete in catalogue_pour(portee, periode, environnement):
            if str(quete.get("id")) == str(quete_id or ""):
                return dict(quete)
        return None
    for quete in _catalogue_legacy(portee):
        if quete["id"] == str(quete_id or ""):
            return dict(quete)
    return None


def _quete_rotation(
    portee: str, periode: str, environnement: str = "prod"
) -> dict:
    """Quête de repli : slot moyen d'un catalogue généré, sinon rotation.

    Le catalogue généré est un contrat à trois niveaux : sans choix du
    staff, la rotation doit rester un défi « moyen », pas la quête facile.
    Pour les périodes antérieures à la migration 016 (aucun catalogue),
    l'ancienne rotation par numéro de semaine/mois est conservée à
    l'identique afin de ne pas modifier une semaine déjà commencée.
    """
    catalogue, source = catalogue_avec_source(portee, periode, environnement)
    if source != ORIGINE_LEGACY:
        for quete in catalogue:
            if str(quete.get("difficulte")) == "moyen":
                return dict(quete)
        return dict(catalogue[1 % len(catalogue)])

    if portee == "hebdo":
        try:
            annee, numero = str(periode).split("-W", 1)
            index = date.fromisocalendar(int(annee), int(numero), 1).isocalendar().week
        except (TypeError, ValueError):
            index = _maintenant().isocalendar().week
    else:
        try:
            index = int(str(periode).split("-", 1)[1])
        except (IndexError, TypeError, ValueError):
            index = _maintenant().month
    return _quete_active(_catalogue_legacy(portee), index)


def rotation_pour(
    portee: str, periode: str, environnement: str = "prod"
) -> dict:
    """Quête qui s'appliquera si aucun choix n'est fait avant l'échéance."""
    return _quete_rotation(portee, periode, environnement)


def quete_extreme_pour(portee: str, periode: str) -> dict | None:
    """Bonus extrême d'une semaine ISO, ou None si ce n'est pas une semaine à drop.

    Décision déterministe, sans BDD ni hasard : toutes les 4 semaines ISO,
    un objectif très élevé tombe EN PLUS de la quête hebdo choisie. Le
    template tourne d'une occurrence à l'autre, mais deux appels pour la
    même période renvoient toujours le même bonus — indispensable pour que
    l'affichage, les récompenses et l'annonce publique restent d'accord.
    """
    if portee != "hebdo":
        return None
    try:
        annee, numero = str(periode).split("-W", 1)
        lundi = date.fromisocalendar(int(annee), int(numero), 1)
    except (TypeError, ValueError):
        return None
    if int(numero) % EXTREME_TOUTES_LES_SEMAINES:
        return None
    template = EXTREMES_HEBDO[(lundi.toordinal() // 7) % len(EXTREMES_HEBDO)]
    objectif = int(template["objectif"])
    xp, eclats = RECOMPENSE_EXTREME_HEBDO
    return {
        "id": "hebdo_extreme",
        "difficulte": DIFFICULTE_EXTREME,
        "metric": template["metric"],
        "objectif": objectif,
        "titre": template["titre"],
        "description": template["description"].replace(
            "{objectif}", str(objectif)
        ),
        "xp": xp,
        "eclats": eclats,
    }


def _ligne_selection(conn, portee: str, periode: str, env: str) -> dict | None:
    ligne = conn.execute(
        """
        SELECT id, portee, periode, quete_id, source, statut, choisie_par,
               date_choix, date_echeance, date_verrouillage, date_annonce,
               date_rappel
        FROM quetes_selections
        WHERE portee = ? AND periode = ? AND environnement = ?
        """,
        (portee, periode, env),
    ).fetchone()
    return dict(ligne) if ligne else None


def selection_pour(
    portee: str, periode: str, environnement: str = "prod"
) -> dict:
    """Quête réellement active pour une période, choix admin ou rotation.

    La validation du `quete_id` est faite ici : une ancienne ligne dont la
    quête aurait disparu du catalogue ne casse jamais la progression ; elle
    retombe sur la rotation et laisse un WARNING.
    """
    env = _env(environnement)
    conn = db.get_connection()
    try:
        ligne = _ligne_selection(conn, portee, periode, env)
    finally:
        conn.close()

    if ligne is not None:
        quete = _quete_par_id(portee, ligne["quete_id"], periode, env)
        if quete is not None:
            return {
                "quete": quete,
                "source": ligne["source"],
                "choisie_par": ligne.get("choisie_par"),
                "statut": ligne.get("statut"),
                "selection": ligne,
            }
        logger.warning(
            "Quête %s introuvable dans le catalogue %s (%s) — repli rotation",
            ligne["quete_id"], portee, periode,
        )

    return {
        "quete": _quete_rotation(portee, periode, env),
        "source": SOURCE_ROTATION,
        "choisie_par": None,
        "statut": None,
        "selection": None,
    }


def choisir(
    portee: str,
    quete_id: str,
    *,
    environnement: str = "prod",
    choisie_par: str | None = None,
    maintenant: datetime | None = None,
) -> dict:
    """Programme une quête pour la période suivante, jusqu'au basculement.

    La sélection reste modifiable pendant les 24 h qui précèdent le
    basculement. À l'instant du basculement, elle est définitive : aucun
    admin ne peut plus la modifier. Si aucun choix n'a été fait,
    `verrouiller_echeances` crée une ligne `rotation` au moment du
    verrouillage.
    """
    if portee not in PORTEES:
        return {"ok": False, "erreur": "Portée inconnue (hebdo ou mensuel)."}
    env = _env(environnement)
    now = _maintenant(maintenant)
    cible = periode_suivante(portee, now)
    if now >= cible["echeance"]:
        return {
            "ok": False,
            "erreur": (
                "L'échéance de validation est dépassée pour "
                f"{libelle_cle_periode(portee, cible['periode'])} "
                f"({echeance_libelle(cible['echeance'])}). "
                "La sélection est définitive."
            ),
            "periode": cible["periode"],
            "echeance": cible["echeance"],
        }
    quete = _quete_par_id(portee, quete_id, cible["periode"], env)
    if quete is None:
        return {
            "ok": False,
            "erreur": (
                f"La quête « {quete_id} » n'existe pas dans le catalogue "
                f"{PORTEE_LIBELLES[portee]}."
            ),
        }

    date_choix = now.astimezone(timezone.utc).isoformat(timespec="seconds")
    date_echeance = cible["echeance_iso"]
    conn = db.get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        ligne = _ligne_selection(conn, portee, cible["periode"], env)
        if ligne is not None and ligne["statut"] == STATUT_VERROUILLEE:
            conn.rollback()
            return {
                "ok": False,
                "erreur": (
                    f"La sélection de {libelle_cle_periode(portee, cible['periode'])} "
                    "est déjà verrouillée (échéance passée)."
                ),
            }
        if ligne is None:
            conn.execute(
                """
                INSERT INTO quetes_selections
                    (portee, periode, quete_id, source, statut, choisie_par,
                     date_choix, date_echeance, environnement)
                VALUES (?, ?, ?, 'admin', 'en_attente', ?, ?, ?, ?)
                """,
                (
                    portee, cible["periode"], quete["id"],
                    str(choisie_par or "")[:80] or None,
                    date_choix, date_echeance, env,
                ),
            )
        else:
            curseur = conn.execute(
                """
                UPDATE quetes_selections
                SET quete_id = ?, source = 'admin', statut = 'en_attente',
                    choisie_par = ?, date_choix = ?, date_echeance = ?,
                    date_verrouillage = NULL, date_annonce = NULL
                WHERE id = ? AND statut != 'verrouillee'
                """,
                (
                    quete["id"], str(choisie_par or "")[:80] or None,
                    date_choix, date_echeance, ligne["id"],
                ),
            )
            if curseur.rowcount == 0:
                # Une autre exécution a verrouillé la ligne entre la lecture
                # et l'UPDATE : ne jamais répondre « programmée » à tort.
                conn.rollback()
                return {
                    "ok": False,
                    "erreur": (
                        f"La sélection de {libelle_cle_periode(portee, cible['periode'])} "
                        "vient d'être verrouillée (échéance atteinte)."
                    ),
                }
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return {
        "ok": True,
        "portee": portee,
        "periode": cible["periode"],
        "echeance": cible["echeance"],
        "quete": quete,
    }


def preparer_rappels(
    *, environnement: str = "prod", maintenant: datetime | None = None
) -> list[dict]:
    """Prépare le rappel du dernier jour de sélection, de façon idempotente.

    Pendant les 24 h qui précèdent le basculement, la sélection de la
    période suivante reste ouverte. Si aucun admin n'a encore choisi, on
    crée la ligne de repli `rotation` (encore modifiable) ; sinon on
    conserve le choix. Le rappel est renvoyé à chaque passage dans la
    fenêtre : `quetes_public` édite le message interactif en place, jamais
    ne le reposte. `date_rappel` garde la trace du premier envoi réussi.

    Une ligne verrouillée trop tôt par l'ancienne règle J-24 est remise en
    attente : la période n'a pas commencé, le staff doit pouvoir choisir
    jusqu'au basculement.
    """
    env = _env(environnement)
    now = _maintenant(maintenant)
    evenements: list[dict] = []
    conn = db.get_connection()
    try:
        for portee in PORTEES:
            paquet = periode_suivante(portee, now)
            if not (paquet["ouverture"] <= now < paquet["echeance"]):
                continue
            ligne = _ligne_selection(conn, portee, paquet["periode"], env)
            if ligne is not None and ligne["statut"] == STATUT_VERROUILLEE:
                # Réparation des verrous posés 24 h trop tôt avant le
                # correctif du 22/11 : la période n'a pas commencé, le
                # choix doit rester possible jusqu'au basculement.
                conn.execute(
                    """
                    UPDATE quetes_selections
                    SET statut = 'en_attente', date_verrouillage = NULL,
                        date_annonce = NULL, date_echeance = ?
                    WHERE id = ?
                    """,
                    (paquet["echeance_iso"], ligne["id"]),
                )
                ligne = _ligne_selection(conn, portee, paquet["periode"], env)
            if ligne is None:
                rotation = _quete_rotation(portee, paquet["periode"], env)
                conn.execute(
                    """
                    INSERT INTO quetes_selections
                        (portee, periode, quete_id, source, statut,
                         date_echeance, environnement)
                    VALUES (?, ?, ?, 'rotation', 'en_attente', ?, ?)
                    """,
                    (
                        portee, paquet["periode"], rotation["id"],
                        paquet["echeance_iso"], env,
                    ),
                )
                ligne = _ligne_selection(conn, portee, paquet["periode"], env)
            if ligne is None:
                continue
            quete = _quete_par_id(portee, ligne["quete_id"], paquet["periode"], env)
            if quete is None:
                quete = _quete_rotation(portee, paquet["periode"], env)
                conn.execute(
                    """
                    UPDATE quetes_selections
                    SET quete_id = ?, source = 'rotation'
                    WHERE id = ?
                    """,
                    (quete["id"], ligne["id"]),
                )
                ligne = _ligne_selection(conn, portee, paquet["periode"], env)
                if ligne is None:
                    continue
            evenements.append({
                "portee": portee,
                "role": "suivante",
                "periode": paquet["periode"],
                "debut": paquet["debut"],
                "ouverture": paquet["ouverture"],
                "echeance": paquet["echeance"],
                "quete": quete,
                "source": ligne["source"],
                "choisie_par": ligne.get("choisie_par"),
                "statut": ligne["statut"],
                "selection": ligne,
            })
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return evenements


def verrouiller_echeances(
    *, environnement: str = "prod", maintenant: datetime | None = None
) -> list[dict]:
    """Verrouille les sélections au basculement et crée le repli rotation.

    - une ligne admin choisie est verrouillée et renvoyée pour annonce ;
    - sans ligne pour la période qui commence, une ligne `rotation` est
      créée et verrouillée, mais seulement dans les 24 h suivant le début :
      un redémarrage plus tardif ne produit pas de fausse annonce ;
    - une période déjà commencée sans ligne retombe sur la rotation, sans
      bruit.

    Ne fait aucun appel Discord : `quetes_public` annonce puis appelle
    `marquer_annoncee` seulement après un envoi réussi.
    """
    env = _env(environnement)
    now = _maintenant(maintenant)
    evenements: list[dict] = []
    conn = db.get_connection()
    try:
        for portee in PORTEES:
            paquet = periode_courante(portee, now)
            if now < paquet["echeance"]:
                continue
            ligne = _ligne_selection(conn, portee, paquet["periode"], env)
            if ligne is None:
                # Le basculement vient d'avoir lieu : le repli rotation
                # devient la sélection de la période. Au-delà d'un jour,
                # on n'invente rien (redémarrage tardif = pas d'annonce).
                if now >= paquet["debut"] + timedelta(hours=24):
                    continue
                rotation = _quete_rotation(portee, paquet["periode"], env)
                conn.execute(
                    """
                    INSERT INTO quetes_selections
                        (portee, periode, quete_id, source, statut,
                         date_echeance, date_verrouillage, environnement)
                    VALUES (?, ?, ?, 'rotation', 'verrouillee', ?, ?, ?)
                    """,
                    (
                        portee, paquet["periode"], rotation["id"],
                        paquet["echeance_iso"],
                        now.astimezone(timezone.utc).isoformat(timespec="seconds"),
                        env,
                    ),
                )
                ligne = _ligne_selection(conn, portee, paquet["periode"], env)
                if ligne is None:
                    continue
            quete = _quete_par_id(portee, ligne["quete_id"], paquet["periode"], env)
            if quete is None:
                quete = _quete_rotation(portee, paquet["periode"], env)
                conn.execute(
                    """
                    UPDATE quetes_selections
                    SET quete_id = ?, source = 'rotation'
                    WHERE id = ?
                    """,
                    (quete["id"], ligne["id"]),
                )
                ligne = _ligne_selection(conn, portee, paquet["periode"], env)
            if ligne is None:
                continue
            if ligne["statut"] != STATUT_VERROUILLEE:
                conn.execute(
                    """
                    UPDATE quetes_selections
                    SET statut = 'verrouillee', date_verrouillage = ?,
                        date_echeance = ?
                    WHERE id = ? AND statut != 'verrouillee'
                    """,
                    (
                        now.astimezone(timezone.utc).isoformat(timespec="seconds"),
                        paquet["echeance_iso"],
                        ligne["id"],
                    ),
                )
                ligne = _ligne_selection(conn, portee, paquet["periode"], env)
            if ligne is None or ligne.get("date_annonce"):
                continue
            evenements.append({
                "portee": portee,
                "role": "courante",
                "periode": paquet["periode"],
                "debut": paquet["debut"],
                "echeance": paquet["echeance"],
                "quete": quete,
                "source": ligne["source"],
                "choisie_par": ligne.get("choisie_par"),
                "statut": ligne["statut"],
                "selection": ligne,
            })
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return evenements


def marquer_annoncee(
    portee: str,
    periode: str,
    *,
    environnement: str = "prod",
    maintenant: datetime | None = None,
) -> bool:
    """Marque une échéance annoncée (idempotent, après envoi Discord)."""
    env = _env(environnement)
    moment = _maintenant(maintenant).astimezone(timezone.utc).isoformat(timespec="seconds")
    conn = db.get_connection()
    try:
        curseur = conn.execute(
            """
            UPDATE quetes_selections
            SET date_annonce = COALESCE(date_annonce, ?)
            WHERE portee = ? AND periode = ? AND environnement = ?
            """,
            (moment, portee, periode, env),
        )
        conn.commit()
        return bool(curseur.rowcount)
    finally:
        conn.close()


def marquer_rappelee(
    portee: str,
    periode: str,
    *,
    environnement: str = "prod",
    maintenant: datetime | None = None,
) -> bool:
    """Marque le rappel du dernier jour comme envoyé (idempotent)."""
    env = _env(environnement)
    moment = _maintenant(maintenant).astimezone(timezone.utc).isoformat(timespec="seconds")
    conn = db.get_connection()
    try:
        curseur = conn.execute(
            """
            UPDATE quetes_selections
            SET date_rappel = COALESCE(date_rappel, ?)
            WHERE portee = ? AND periode = ? AND environnement = ?
            """,
            (moment, portee, periode, env),
        )
        conn.commit()
        return bool(curseur.rowcount)
    finally:
        conn.close()


def _progression(
    conn, user_id: str, env: str, portee: str, periode: str, metric: str
) -> int:
    colonne = "semaine" if portee == "hebdo" else "mois"
    if metric == "quiz":
        ligne = conn.execute(
            f"""
            SELECT COUNT(*) FROM quiz_reponses
            WHERE user_id = ? AND environnement = ?
              AND correct = 1 AND {colonne} = ?
            """,
            (user_id, env, periode),
        ).fetchone()
        return int(ligne[0] or 0) if ligne else 0

    if metric == "messages":
        sources = ("message",) if env == "prod" else ("test_message",)
    elif metric == "daily":
        sources = ("daily",) if env == "prod" else ("test_daily",)
    elif metric == "vocal":
        sources = ("vocal",) if env == "prod" else ("test_vocal",)
    else:
        sources = ()

    if metric == "xp":
        ligne = conn.execute(
            f"""
            SELECT COALESCE(SUM(xp_credite), 0) FROM xp_journal
            WHERE user_id = ? AND environnement = ? AND {colonne} = ?
              AND source NOT IN ('quete', 'test_quete')
            """,
            (user_id, env, periode),
        ).fetchone()
        return int(ligne[0] or 0) if ligne else 0

    marques = ",".join("?" for _ in sources)
    if metric == "messages":
        requete = (
            f"SELECT COUNT(*) FROM xp_journal "
            f"WHERE user_id = ? AND environnement = ? AND {colonne} = ? "
            f"AND source IN ({marques})"
        )
    elif metric == "daily":
        requete = (
            f"SELECT COUNT(*) FROM xp_journal "
            f"WHERE user_id = ? AND environnement = ? AND {colonne} = ? "
            f"AND source IN ({marques})"
        )
    else:  # vocal
        requete = (
            f"SELECT COALESCE(SUM(xp_credite), 0) FROM xp_journal "
            f"WHERE user_id = ? AND environnement = ? AND {colonne} = ? "
            f"AND source IN ({marques})"
        )
    ligne = conn.execute(
        requete, (user_id, env, periode, *sources)
    ).fetchone()
    return int(ligne[0] or 0) if ligne else 0


def etat_quetes(
    user_id: str | int,
    *,
    environnement: str = "prod",
    jour: str | None = None,
) -> dict:
    """Les deux quêtes actives, avec progression et statut de récompense."""
    env = _env(environnement)
    identifiant = str(user_id)
    jour = jour or niveaux.jour_paris()
    semaine, mois = _periodes(jour)
    conn = db.get_connection()
    try:
        resultats = []
        for portee, periode in (("hebdo", semaine), ("mensuel", mois)):
            choix = selection_pour(portee, periode, env)
            quete = choix["quete"]
            progression = _progression(
                conn, identifiant, env, portee, periode, quete["metric"]
            )
            recompensee = conn.execute(
                """
                SELECT 1 FROM quetes_recompensees
                WHERE user_id = ? AND quete_id = ? AND periode = ?
                  AND environnement = ?
                """,
                (identifiant, quete["id"], periode, env),
            ).fetchone()
            resultats.append({
                "portee": portee,
                "periode": periode,
                "quete": quete,
                "progression": progression,
                "objectif": quete["objectif"],
                "complete": progression >= quete["objectif"],
                "recompensee": recompensee is not None,
                "selection_source": choix["source"],
                "choisie_par": choix.get("choisie_par"),
            })

        extreme = quete_extreme_pour("hebdo", semaine)
        if extreme is not None:
            # Le bonus extrême vit sur la semaine ISO : sa progression est
            # lue avec la portée `hebdo`, mais son élément garde `extreme`
            # pour l'affichage et l'annonce publique.
            progression = _progression(
                conn, identifiant, env, "hebdo", semaine, extreme["metric"]
            )
            recompensee = conn.execute(
                """
                SELECT 1 FROM quetes_recompensees
                WHERE user_id = ? AND quete_id = ? AND periode = ?
                  AND environnement = ?
                """,
                (identifiant, extreme["id"], semaine, env),
            ).fetchone()
            resultats.append({
                "portee": "extreme",
                "periode": semaine,
                "quete": extreme,
                "progression": progression,
                "objectif": extreme["objectif"],
                "complete": progression >= extreme["objectif"],
                "recompensee": recompensee is not None,
                "selection_source": SOURCE_DROP,
                "choisie_par": None,
            })
    finally:
        conn.close()
    return {
        "jour": jour,
        "semaine": semaine,
        "mois": mois,
        "quetes": resultats,
    }


def libelle_periode(etat: dict) -> str:
    """Période lisible partagée par `/quetes`, le panneau public et les récaps."""
    return (
        f"🗓️ **{niveaux.libelle_semaine(etat['semaine'])}**  ·  "
        f"📆 **{niveaux.libelle_mois(etat['mois'])}**"
    )


def description_avec_objectif(quete: dict) -> str:
    """Met le chiffre cible en gras dans la phrase, sans la dupliquer."""
    texte = str(quete.get("description") or "")
    cible = str(quete.get("objectif") or "")
    if cible and cible in texte:
        return texte.replace(cible, f"**{cible}**", 1)
    return texte


def embed_panneau_public(etat: dict) -> discord.Embed:
    """Embed public des quêtes actives, construit depuis `etat_quetes`.

    Le panneau public ne montre pas la progression personnelle : il est
    identique pour tous et contient la sélection active (choix admin ou
    rotation). `/quetes` reste la vue personnelle ; les deux lisent la même
    génération dynamique.
    """
    embed = discord.Embed(
        title="🎯 Quêtes du moment",
        description=(
            f"{libelle_periode(etat)}\n"
            "Une quête **hebdo**, une **mensuelle** — et parfois un **bonus "
            "extrême**.\n"
            "Ta progression personnelle est dans `/quetes`."
        ),
        color=0xE67E22,
    )
    for element in etat.get("quetes", []):
        quete = element["quete"]
        portee = prefixe_portee(element["portee"])
        embed.add_field(
            name=f"{portee} · {titre_avec_difficulte(quete)}",
            value=(
                f"{description_avec_objectif(quete)}\n"
                f"🎁 **{quete['xp']} XP + {quete['eclats']} ✨** · "
                "hors plafond"
                + (
                    "\n🛠️ **Sélection de l'équipe**"
                    if element.get("selection_source") == SOURCE_ADMIN else ""
                )
            ),
            inline=False,
        )
    choisies = any(
        element.get("selection_source") == SOURCE_ADMIN
        for element in etat.get("quetes", [])
    )
    embed.set_footer(
        text=(
            "Sélection validée par l'équipe · /quetes pour ta progression"
            if choisies else
            "Rotation automatique · /quetes pour ta progression"
        )
    )
    return embed


def _bloc_staff(
    portee: str,
    paquet: dict,
    *,
    role: str,
    maintenant: datetime,
    environnement: str,
) -> dict:
    choix = selection_pour(portee, paquet["periode"], environnement)
    selection = choix.get("selection")
    echeance = paquet["echeance"]
    if selection is None:
        statut = (
            "repli_auto" if maintenant >= echeance else "aucun_choix"
        )
        source = SOURCE_ROTATION
        choisie_par = None
    else:
        statut = selection.get("statut") or STATUT_EN_ATTENTE
        if maintenant >= echeance and statut != STATUT_VERROUILLEE:
            statut = STATUT_VERROUILLEE
        source = choix["source"]
        choisie_par = choix.get("choisie_par")
    return {
        "role": role,
        "portee": portee,
        "periode": paquet["periode"],
        "libelle": libelle_cle_periode(portee, paquet["periode"]),
        "debut": paquet["debut"],
        "echeance": echeance,
        "quete": choix["quete"],
        "source": source,
        "choisie_par": choisie_par,
        "statut": statut,
        "modifiable": maintenant < echeance,
    }


def etat_staff(
    *,
    environnement: str = "prod",
    maintenant: datetime | None = None,
) -> dict:
    """État de la sélection courante et de la suivante, pour /quetes_staff."""
    env = _env(environnement)
    now = _maintenant(maintenant)
    portees = []
    for portee in PORTEES:
        portees.append({
            "portee": portee,
            "courante": _bloc_staff(
                portee, periode_courante(portee, now), role="courante",
                maintenant=now, environnement=env,
            ),
            "suivante": _bloc_staff(
                portee, periode_suivante(portee, now), role="suivante",
                maintenant=now, environnement=env,
            ),
        })
    return {
        "environnement": env,
        "maintenant": now,
        "portees": portees,
    }


def _valeur_bloc_staff(bloc: dict) -> str:
    quete = bloc["quete"]
    lignes = [
        f"**{titre_avec_difficulte(quete)}** — {description_avec_objectif(quete)}",
        f"🎁 **{quete['xp']} XP + {quete['eclats']} ✨**",
    ]
    if bloc["source"] == SOURCE_ADMIN:
        lignes.append(
            f"🛠️ Choix de **{bloc.get('choisie_par') or 'l’équipe'}**"
        )
    elif bloc["role"] == "suivante" and bloc["statut"] == "aucun_choix":
        lignes.append("🔄 Aucun choix — rotation prévue")
    else:
        lignes.append("🔄 Rotation automatique")

    if bloc["role"] == "suivante":
        lignes.append(f"⏳ Échéance : **{echeance_libelle(bloc['echeance'])}**")
        if bloc["modifiable"]:
            lignes.append("✏️ Modifiable jusqu’à l’échéance")
        else:
            lignes.append("🔒 Définitive — échéance atteinte")
    else:
        lignes.append("🔒 En cours")
    return "\n".join(lignes)


def embed_etat_staff(etat: dict) -> discord.Embed:
    """Vue staff : périodes courante et suivante, choix et échéance J-24."""
    embed = discord.Embed(
        title="🎯 Quêtes — sélection du staff",
        description=(
            "La quête de la période suivante peut être choisie **jusqu'au "
            "basculement de minuit** (dimanche pour l'hebdo, dernier jour du "
            "mois pour la mensuelle). Passé cette échéance, elle est "
            "verrouillée ; sans choix, la rotation automatique prend le relais."
        ),
        color=0xE67E22,
    )
    for bloc in etat.get("portees", []):
        prefixe = "🗓️" if bloc["portee"] == "hebdo" else "📆"
        embed.add_field(
            name=f"{prefixe} {bloc['courante']['libelle']} — en cours",
            value=_valeur_bloc_staff(bloc["courante"]),
            inline=False,
        )
        embed.add_field(
            name=f"{prefixe} {bloc['suivante']['libelle']} — à venir",
            value=_valeur_bloc_staff(bloc["suivante"]),
            inline=False,
        )
    if etat.get("environnement") == "test":
        embed.description = "🧪 **Mode test — sélection isolée.**\n" + embed.description
    embed.set_footer(
        text="Choix ouvert jusqu'au basculement · verrouillage automatique · "
             "choisir_hebdo / choisir_mensuel"
    )
    return embed


def verifier_et_recompenser(
    user_id: str | int,
    nom: str | None = None,
    *,
    environnement: str = "prod",
    jour: str | None = None,
) -> list[dict]:
    """Verse les quêtes complétées non encore récompensées.

    Retourne uniquement les récompenses créées pendant cet appel. L'annonce
    publique est laissée à l'appelant : il doit la faire après l'ACK
    éphémère, hors de la boucle asyncio. Un second appel ne reposte rien.

    Le crédit (XP + Éclats) et la réclamation sont deux écritures distinctes.
    Le crédit est idempotent par `reference` ; la réclamation l'est par la
    contrainte unique de `quetes_recompensees`. Si une exécution meurt entre
    les deux, la suivante répare la ligne sans re-verser : c'est le cas
    « déjà crédité » ci-dessous, qui ne produit aucune annonce.
    """
    env = _env(environnement)
    identifiant = str(user_id)
    etat = etat_quetes(identifiant, environnement=env, jour=jour)
    recompenses = []
    for element in etat["quetes"]:
        if not element["complete"] or element["recompensee"]:
            continue
        quete = element["quete"]
        reference = (
            f"quete:{env}:{identifiant}:{quete['id']}:{element['periode']}"
        )
        etat_xp = niveaux.ajouter_xp(
            identifiant,
            nom,
            quete["xp"],
            source="quete" if env == "prod" else "test_quete",
            reference=reference,
            eclats=quete["eclats"],
            appliquer_plafond=False,
            environnement=env,
        )
        deja_credite = bool(etat_xp.get("doublon"))
        conn = db.get_connection()
        try:
            # Réclamation ATOMIQUE : la contrainte unique tranche entre deux
            # exécutions concurrentes, et `DO NOTHING` répare une ligne
            # manquante sans jamais créer de doublon.
            conn.execute(
                """
                INSERT INTO quetes_recompensees
                    (user_id, quete_id, periode, xp, eclats, environnement)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, quete_id, periode, environnement)
                DO NOTHING
                """,
                (
                    identifiant, quete["id"], element["periode"],
                    quete["xp"], quete["eclats"], env,
                ),
            )
            conn.commit()
        except Exception:
            conn.rollback()
            logger.exception(
                "Quête %s : récompense non enregistrée pour %s",
                quete["id"], identifiant,
            )
            continue
        finally:
            conn.close()
        if deja_credite:
            # Le crédit existait déjà (reprise après coupure ou autre
            # exécution) : la ligne vient d'être réparée, mais ni l'XP ni
            # les Éclats ne sont reversés et aucune annonce n'est refaite.
            continue
        recompenses.append({
            "portee": element["portee"],
            "quete": quete,
            "periode": element["periode"],
            "gagne": int(etat_xp.get("gagne") or 0),
            "eclats": quete["eclats"],
            "etat": etat_xp,
        })
    return recompenses


def barre(progression: int, objectif: int, largeur: int = 10) -> str:
    """Barre texte simple, sans dépendance à l'embed de /niveau."""
    objectif = max(1, int(objectif or 1))
    pourcentage = max(0, min(100, int(progression * 100 / objectif)))
    remplis = round(largeur * pourcentage / 100)
    return "█" * remplis + "░" * (largeur - remplis)
