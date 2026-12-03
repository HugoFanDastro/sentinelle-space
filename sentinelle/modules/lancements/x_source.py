"""Raison d'échec officielle lue sur X (optionnelle).

LL2 expose souvent le ``failreason`` APRÈS le message de résultat, et
parfois pas du tout. Les opérateurs (ULA, SpaceX, Rocket Lab…) publient
alors la cause sur leur compte X officiel. Ce module lit cette
communication quand ``X_BEARER_TOKEN`` est présent, sans jamais deviner
une cause : le texte affiché est celui du post officiel, avec son lien.

Sans jeton, :func:`raison_officielle` ne fait AUCUNE requête et renvoie
une chaîne vide — le module ``launch_service`` garde alors son repli LL2.
"""

from __future__ import annotations

import html
import logging
import os
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import requests

from sentinelle.core.config import config

logger = logging.getLogger(__name__)

X_SEARCH_URL = "https://api.x.com/2/tweets/search/recent"
X_TIMEOUT_S = 15
X_MAX_RESULTS = 100

# Fenêtre autour du tir : un communiqué d'échec officiel arrive après le
# tir, jamais des semaines avant. Large enough for a next-day statement,
# strict enough to avoid matching an unrelated failure.
X_FENETRE_AVANT = timedelta(minutes=30)
X_FENETRE_APRES = timedelta(days=3)

# Comptes officiels des opérateurs. Seuls les comptes dont l'identité est
# certaine sont mappés : mieux vaut ne rien afficher que citer un compte
# non officiel. La clé est comparée au nom LL2 normalisé.
COMPTES_OFFICIELS = (
    ("united launch alliance", "ulalaunch"),
    ("spacex", "SpaceX"),
    ("rocket lab", "RocketLab"),
    ("blue origin", "blueorigin"),
    ("arianespace", "Arianespace"),
    ("nasa", "NASA"),
    ("isro", "isro"),
    ("jaxa", "JAXA_en"),
    ("roscosmos", "roscosmos"),
    ("european space agency", "esa"),
    ("northrop grumman", "northropgrumman"),
)

# Termes envoyés à la recherche X. On reste sur des mots d'échec : les
# reports (« scrub ») ne sont PAS des échecs et ne doivent pas produire
# une raison d'échec.
TERMES_RECHERCHE = (
    "failure",
    "failed",
    "anomaly",
    "mishap",
    "unsuccessful",
    "off-nominal",
    "lost",
    "loss of",
)

MOTS_ECHEC = (
    "failure",
    "failed",
    "fail",
    "anomaly",
    "mishap",
    "unsuccessful",
    "off-nominal",
    "lost",
    "loss of",
    "did not",
)

# Un post qui dit seulement « nous sommes au courant d'une anomalie »
# n'explique rien. On exige une formulation de cause/conséquence avant
# d'écrire quoi que ce soit dans « Détails ».
MOTS_CAUSE = (
    "due to",
    "because",
    "caused",
    "as a result",
    "following",
    "after",
    "during",
    "failure of",
    "issue with",
    "malfunction",
    "lost",
    "did not",
    "off-nominal",
    "performance",
    "anomaly with",
    "anomaly in",
    "anomaly during",
)

MOTS_CAUSE_FORTE = (
    "due to",
    "because",
    "caused",
    "as a result",
    "malfunction",
    "failure of",
    "issue with",
)

STOPWORDS = frozenset({
    "launch", "mission", "rocket", "flight", "space", "system", "block",
    "group", "test", "the", "and", "with", "from", "this", "that", "for",
    "united", "alliance", "spacex", "company", "vehicle", "stage",
})


def _normaliser(texte: str | None) -> str:
    """Minuscules sans accents ni ponctuation superflue (matching stable)."""
    texte = unicodedata.normalize("NFKD", str(texte or ""))
    texte = "".join(c for c in texte if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", texte.casefold()).strip()


def _tokens(texte: str | None) -> set[str]:
    """Tokens alphanumériques + formes compactes (LV-01 -> lv01)."""
    brut = str(texte or "")
    tokens = set(re.findall(r"[a-z0-9]+", _normaliser(brut)))
    for morceau in re.findall(r"[A-Za-z0-9]+(?:[-./][A-Za-z0-9]+)+", brut):
        compact = re.sub(r"[^a-z0-9]", "", morceau.casefold())
        if len(compact) >= 4:
            tokens.add(compact)
    return tokens


def _date(value: Any) -> Optional[datetime]:
    if not value:
        return None
    try:
        date = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if date.tzinfo is None:
        date = date.replace(tzinfo=timezone.utc)
    return date


def _bearer() -> str:
    """Jeton lu à chaque appel (permet de l'activer sans redéployer le code)."""
    return (
        os.getenv("X_BEARER_TOKEN")
        or getattr(config, "X_BEARER_TOKEN", None)
        or ""
    ).strip()


def disponible() -> bool:
    """Vrai seulement si un jeton X utilisable est présent."""
    return bool(_bearer())


def est_echec(data: dict) -> bool:
    statut = data.get("status")
    if isinstance(statut, dict):
        statut = statut.get("name") or statut.get("abbrev") or ""
    statut = str(statut or "").casefold()
    return "failure" in statut and "success" not in statut


def compte_officiel(operateur: str | None) -> Optional[str]:
    """Compte X officiel de l'opérateur, ou None si non reconnu."""
    texte = _normaliser(operateur)
    if not texte:
        return None
    # ULA est un alias court : le tester comme mot entier, pas comme
    # sous-chaîne d'un nom d'opérateur quelconque.
    if "united launch alliance" in texte or re.search(r"\bula\b", texte):
        return "ulalaunch"
    for nom, handle in COMPTES_OFFICIELS:
        if nom in texte:
            return handle
    return None


def _tokens_mission(data: dict) -> set[str]:
    """Mots qui identifient CE lancement (mission, charge utile, fusée)."""
    morceaux: list[str] = []
    for cle in ("mission_name", "name"):
        if data.get(cle):
            morceaux.append(str(data[cle]))

    mission = data.get("mission") or {}
    if isinstance(mission, dict) and mission.get("name"):
        morceaux.append(str(mission["name"]))

    rocket = data.get("rocket") or {}
    if isinstance(rocket, str):
        morceaux.append(rocket)
    config = rocket.get("configuration") if isinstance(rocket, dict) else {}
    if isinstance(config, dict) and config.get("full_name"):
        morceaux.append(str(config["full_name"]))

    tokens: set[str] = set()
    for morceau in morceaux:
        tokens |= _tokens(morceau)
    return {
        t for t in tokens
        if len(t) >= 4 and not t.isdigit() and t not in STOPWORDS
    }


def _texte_avec_liens(tweet: dict) -> str:
    """Texte du post, avec les t.co remplacés par leur URL développée."""
    texte = str(tweet.get("text") or "")
    entities = tweet.get("entities") or {}
    urls = entities.get("urls") if isinstance(entities, dict) else None
    for url in urls or []:
        if not isinstance(url, dict):
            continue
        court = url.get("url")
        long = url.get("expanded_url")
        if court and long:
            texte = texte.replace(str(court), str(long))
    return texte


def _nettoyer_texte(texte: str | None) -> str:
    """Nettoie sans perdre les paragraphes ni les liens du communiqué."""
    texte = html.unescape(str(texte or ""))
    texte = texte.replace("\r\n", "\n").replace("\r", "\n")
    lignes = [re.sub(r"[ \t]+", " ", ligne).strip() for ligne in texte.split("\n")]
    texte = "\n".join(lignes)
    texte = re.sub(r"\n{3,}", "\n\n", texte)
    return texte.strip()


def _score_tweet(tweet: dict, data: dict) -> int:
    """Score un post officiel ; -1 = non retenu (aucune cause explicite)."""
    texte = _texte_avec_liens(tweet)
    norm = _normaliser(texte)
    if not any(mot in norm for mot in MOTS_ECHEC):
        return -1
    if not any(mot in norm for mot in MOTS_CAUSE):
        return -1

    mission = _tokens_mission(data)
    if not mission or not (mission & _tokens(texte)):
        return -1

    created = _date(tweet.get("created_at"))
    net = _date(data.get("net") or data.get("net_utc"))
    if created is None or net is None:
        return -1
    if created < net - X_FENETRE_AVANT or created > net + X_FENETRE_APRES:
        return -1

    score = 1
    if mission & _tokens(texte):
        score += 2
    if any(mot in norm for mot in MOTS_CAUSE_FORTE):
        score += 3
    if any(mot in norm for mot in ("first stage", "second stage", "upper stage",
                                   "booster", "nozzle", "ascent")):
        score += 1
    return score


def _choisir_raison(tweets: list[dict], data: dict) -> Optional[dict]:
    """Meilleur post officiel expliquant l'échec, ou None."""
    candidats: list[tuple[int, datetime, dict]] = []
    for tweet in tweets:
        if not isinstance(tweet, dict):
            continue
        score = _score_tweet(tweet, data)
        if score < 0:
            continue
        cree = _date(tweet.get("created_at")) or datetime.min.replace(
            tzinfo=timezone.utc
        )
        candidats.append((score, cree, tweet))
    if not candidats:
        return None
    return max(candidats, key=lambda item: (item[0], item[1]))[2]


def _formater_raison(tweet: dict, handle: str) -> str:
    """Texte officiel + permalink, borné au champ Discord (1000 caractères)."""
    texte = _nettoyer_texte(_texte_avec_liens(tweet))
    if not texte:
        return ""
    tweet_id = str(tweet.get("id") or "").strip()
    if not tweet_id:
        return ""
    lien = f"https://x.com/{handle}/status/{tweet_id}"
    prefixe = "Raison officielle (X) : "
    # construire_embed_resultat tronque à 1000 : on garde le lien entier.
    limite = 1000 - len(prefixe) - len(lien) - 1
    if limite < 80:
        limite = 80
    if len(texte) > limite:
        texte = texte[: max(1, limite - 1)].rstrip() + "…"
    return f"{prefixe}{texte}\n{lien}"


def rechercher_tweets(handle: str, bearer: str, timeout: int = X_TIMEOUT_S) -> list[dict]:
    """Recherche récente sur le compte officiel ; [] si X est indisponible."""
    if not bearer:
        return []
    termes = " OR ".join(f'"{terme}"' for terme in TERMES_RECHERCHE)
    params = {
        "query": f"from:{handle} -is:retweet ({termes})",
        "max_results": X_MAX_RESULTS,
        "tweet.fields": "created_at,text,lang,entities",
        "expansions": "author_id",
    }
    try:
        resp = requests.get(
            X_SEARCH_URL,
            headers={"Authorization": f"Bearer {bearer}"},
            params=params,
            timeout=timeout,
        )
    except requests.RequestException as exc:
        logger.warning("X recherche indisponible : %s", type(exc).__name__)
        return []

    if resp.status_code in (401, 403, 404, 429):
        # Jeton absent/expiré, post supprimé ou quota : on ne fabrique
        # jamais de raison et on laisse le repli LL2 décider.
        logger.warning("X recherche refusée (HTTP %s)", resp.status_code)
        return []
    try:
        resp.raise_for_status()
    except requests.RequestException as exc:
        logger.warning("X recherche en erreur : %s", type(exc).__name__)
        return []
    try:
        payload = resp.json()
    except ValueError:
        logger.warning("X recherche : réponse JSON illisible")
        return []
    if not isinstance(payload, dict):
        return []
    if payload.get("errors") and not payload.get("data"):
        logger.info("X recherche : aucun post exploitable (%s)",
                    len(payload.get("errors") or []))
        return []
    tweets = payload.get("data") or []
    if not isinstance(tweets, list):
        return []

    # Vérifie, quand l'expansion est fournie, que l'auteur est bien le
    # compte officiel demandé (défense contre un résultat inattendu).
    users = ((payload.get("includes") or {}).get("users") or [])
    pseudos = {
        str(u.get("id")): str(u.get("username") or "")
        for u in users if isinstance(u, dict)
    }
    retenus = []
    for tweet in tweets:
        if not isinstance(tweet, dict):
            continue
        auteur = pseudos.get(str(tweet.get("author_id")))
        if auteur and auteur.casefold() != handle.casefold():
            continue
        retenus.append(tweet)
    return retenus


def raison_officielle(data: dict) -> str:
    """Raison d'échec issue d'un post officiel X, ou "".

    Le résultat est directement utilisable dans le champ Discord
    « Détails ». Aucun appel sans jeton ou sans opérateur reconnu.
    """
    bearer = _bearer()
    if not bearer or not est_echec(data):
        return ""
    operateur = (
        ((data.get("launch_service_provider") or {}).get("name"))
        or data.get("operator")
        or ""
    )
    handle = compte_officiel(operateur)
    if not handle:
        return ""
    tweets = rechercher_tweets(handle, bearer)
    if not tweets:
        return ""
    tweet = _choisir_raison(tweets, data)
    if tweet is None:
        return ""
    return _formater_raison(tweet, handle)
