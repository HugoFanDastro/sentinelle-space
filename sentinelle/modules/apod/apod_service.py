# sentinelle/modules/apod/apod_service.py

import asyncio
import html as html_lib
import json
import logging
import re
import time
from datetime import date, datetime, timezone
from typing import Optional
import os
from urllib.parse import urlparse, parse_qs

import requests

from sentinelle.core import database as db
from sentinelle.core.embed_templates import apod_embed

logger = logging.getLogger(__name__)

# Dernière erreur API renvoyée par fetch_apod (ex : « 500 Server Error ») —
# consommée par le retry auto pour l'alerte #logs (demande 01/10).
DERNIERE_ERREUR_API: str | None = None


# ── Garde-fou payload dégradé (incident du 30/09/2026) ────────────
# Pendant la panne/migration d'api.nasa.gov, l'API a répondu HTTP 200
# avec un payload "site" : titre « NASA SCIENCE » (celui du site) et
# logo du thème NASA à la place de l'image. Le module a posté ce faux
# embed dans le salon. On refuse désormais ce payload comme un échec
# (le superviseur notera 'echec' et le retry auto retentera).
_TITRES_DEGRADES = {"NASA SCIENCE", "APOD - NASA SCIENCE"}

# Drapeau de la DERNIÈRE tentative d'envoi Discord (lu par main.py pour
# noter un « echec » au superviseur → retry auto 15 min, au lieu d'attendre
# le cron suivant… dans 24 h). None = pas de tentative d'envoi ce cycle.
ENVOI_ECHOUE: bool | None = None

# Drapeau de la DERNIÈRE tentative : le texte français est indisponible
# (Gemini 429 ou 503). « Français ou rien » (retour 25/11/2026) : la
# carte du matin est partie avec le titre VO et sans résumé, donc en
# anglais. On ne publie plus jamais ça — main.py arme la chaîne de retry
# avec la date épinglée pour livrer l'image EN FRANÇAIS plus tard, avec
# sa note. Depuis le 26/11/2026, 429 et 503 partagent cette chaîne.
TRADUCTION_INDISPONIBLE: bool | None = None

# Cause de la dernière indisponibilité de traduction (« 429 » quota ou
# « 503 » surcharge), lue par main.py pour l'alerte #logs.
DERNIERE_ERREUR_TRADUCTION: str | None = None

# Drapeau de la DERNIÈRE tentative d'envoi : Discord n'a pas CONFIRMÉ la
# livraison (timeout, réseau ambigu, 5xx, 200 illisible). Lu par main.py
# pour ne pas confondre un échec certain (4xx) avec une livraison
# incertaine — celle-ci arme un retry borné, avec la date épinglée, au lieu
# de perdre l'image du jour.
LIVRAISON_INCERTAINE: bool | None = None

# Drapeau complémentaire : l'envoi n'a pas eu lieu pour une raison
# TEMPORAIRE certaine (429 court épuisé, Retry-After encore actif). Ce n'est
# pas une livraison incertaine, mais la date doit tout de même être
# retentée — sinon un simple rate limit ferait perdre l'APOD du jour.
LIVRAISON_REPORTEE: bool | None = None

#: Référence d'événement APOD (`APD-YYYYMMDD-GEN`) et lien article legacy
#: (`apYYMMDD.html`) : deux sources de la DATE pour l'identité de rejeu.
_REF_APOD = re.compile(r"APD-(\d{8})-")
_LIEN_APOD = re.compile(r"/ap(\d{2})(\d{2})(\d{2})\.html")


def payload_degrade(apod_data: dict) -> bool:
    """Vrai si l'API a renvoyé sa page générique au lieu de l'APOD."""
    if not apod_data:
        return False
    if not isinstance(apod_data, dict):
        # Réponse inattendue (liste, texte…) pendant la migration NASA :
        # JAMAIS de crash dans le chemin du retry — on la refuse.
        return True
    titre = (apod_data.get("title") or "").strip().upper()
    url_media = apod_data.get("url") or ""
    if titre in _TITRES_DEGRADES:
        return True
    if "nasa-logo" in url_media:
        return True
    return False


# ── Source APOD : migration NASA (02/10/2026) ────────────────────
# Bandeau officiel api.nasa.gov : « The APOD API has been updated. It
# now returns information from
# https://science.nasa.gov/wp-json/wp/v2/apod-basic. The legacy APOD API
# will be archived on December 1, 2026. »
# Constat réel sur la VM : l'endpoint legacy /planetary/apod renvoie
# HTTP 200 avec les MÉTADONNÉES DE LA PAGE WORDPRESS (titre
# « NASA Science » + logo du thème) pour TOUTES les dates, jusqu'à celle
# de 1995, et des timeouts sur d'autres — le domaine apod.nasa.gov
# renvoie la même page de 265 717 octets pour TOUTE URL, flux RSS
# compris (catch-all de migration).
# Le point d'entrée WordPress REST est sain, gratuit (AUCUNE clé) et
# sert le vrai contenu : on l'interroge en PREMIER et on normalise sa
# réponse dans le FORMAT LEGACY, pour que rien en aval (embed,
# traduction Gemini, archivage, anti-doublon, rattrapage) ne change.
WP_APOD_URL = "https://science.nasa.gov/wp-json/wp/v2/apod-basic"
WP_PER_PAGE = 25          # plafond observé sur l'endpoint (≈ 25 jours)
WP_CACHE_TTL_S = 600      # 3 dates de rattrapage = UNE seule requête
_UA = "Sentinelle Spatiale/1.0 (bot Discord passif; projet Sentinelle-Spatiale)"
_cache_wp: Optional[tuple] = None   # (monotonic(), [posts…])

# ── Archivage de l'API APOD legacy (P01, 26/11/2026) ────────────
# Bandeau officiel api.nasa.gov : « The legacy APOD API will be archived
# on December 1, 2026. » Passé cette date, le repli n'est plus tenté,
# même si NASA_API_KEY traîne encore dans le .env : WordPress est la
# source officielle, sans clé.
LEGACY_APOD_ARCHIVE_DATE = date(2026, 12, 1)

# Désactivation à chaud : une clé refusée (401/403) ou un endpoint
# explicitement disparu (410) ne se répare pas dans le processus.
# Inutile de refaire la requête à chaque retry (15 min × 24).
_REPLI_LEGACY_INDISPONIBLE = False


def reset_cache() -> None:
    """Vide le cache de la source WordPress (tests, changement de source)."""
    global _cache_wp
    _cache_wp = None


def reset_etat_repli() -> None:
    """Réarme le repli legacy (tests, changement de configuration)."""
    global _REPLI_LEGACY_INDISPONIBLE
    _REPLI_LEGACY_INDISPONIBLE = False


def _maintenant_utc() -> datetime:
    """Horloge isolée pour les tests de la date d'archivage."""
    return datetime.now(timezone.utc)


def _repli_legacy_utilisable() -> tuple[bool, str]:
    """Le repli api.nasa.gov doit-il être tenté ?

    Trois verrous, dans cet ordre :
      1. désactivé pour ce processus (clé refusée / endpoint disparu) ;
      2. NASA_API_KEY absente — le WP REST n'en demande aucune ;
      3. date d'archivage officielle atteinte (01/12/2026).
    """
    if _REPLI_LEGACY_INDISPONIBLE:
        return False, "repli API NASA legacy déjà désactivé pour ce processus"
    if not os.getenv("NASA_API_KEY"):
        return False, "NASA_API_KEY absente — repli API NASA legacy désactivé"
    if _maintenant_utc().date() >= LEGACY_APOD_ARCHIVE_DATE:
        return False, "API APOD legacy archivée depuis le 01/12/2026 — repli désactivé"
    return True, ""


def _message_erreur_sans_secret(exc: Exception, api_key: str | None = None) -> str:
    """Nettoie une exception réseau avant tout log ou alerte.

    La clé peut apparaître dans l'URL (`?api_key=...`) ou dans le message
    brut de l'exception. On retire les deux, puis on coupe la query string
    (comportement historique : jamais d'URL complète dans #logs).
    """
    texte = str(exc)
    if api_key:
        texte = texte.replace(api_key, "***")
    texte = re.sub(r"(?i)(api_key=)[^&\s\"']+", r"\1***", texte)
    return texte.split("?")[0]


def _wp_posts() -> Optional[list]:
    """Posts APOD publiés (du plus récent au plus ancien), mis en cache.

    None = source muette (réseau, HTTP, ou réponse inattendue) — jamais
    d'exception : le repli legacy doit toujours pouvoir être tenté.
    """
    global _cache_wp
    maintenant = time.monotonic()
    if _cache_wp and maintenant - _cache_wp[0] < WP_CACHE_TTL_S:
        return _cache_wp[1]
    try:
        reponse = requests.get(
            WP_APOD_URL,
            params={"per_page": WP_PER_PAGE},
            headers={"User-Agent": _UA},
            timeout=30,
        )
        reponse.raise_for_status()
        data = reponse.json()
    except (requests.exceptions.RequestException, ValueError) as exc:
        # L'URL WordPress ne contient AUCUN secret → arête de.split("?")
        # inutile ici, mais le même garde-fou reste dans le repli legacy.
        logger.warning("Source APOD WordPress indisponible : %s", str(exc).split("?")[0])
        return None
    if not isinstance(data, list) or not data:
        logger.warning(
            "Source APOD WordPress : réponse inattendue (%s)",
            type(data).__name__,
        )
        return None
    _cache_wp = (maintenant, data)
    return data


def _texte_propre(texte: str) -> str:
    """WordPress renvoie du HTML ; l'API legacy renvoyait du texte brut."""
    sans_balises = re.sub(r"<[^>]+>", " ", texte or "")
    return re.sub(r"\s+", " ", html_lib.unescape(sans_balises)).strip()


def _normaliser_wp(post: dict) -> dict:
    """Post WordPress → payload APOD au FORMAT LEGACY (inchangé en aval)."""
    media_type = (post.get("media_type") or "image").strip().lower()
    permalink = (post.get("permalink") or post.get("url") or "").strip()
    image = (post.get("hdurl") or "").strip()
    explication = _texte_propre(post.get("explanation") or "")
    # L'API legacy ne préfixait pas l'explication par « Explanation : ».
    explication = re.sub(r"^Explanation\s*:\s*", "", explication, flags=re.I)

    data = {
        "date": (post.get("date") or "").strip(),
        "title": _texte_propre(post.get("title") or ""),
        "explanation": explication,
        "media_type": media_type,
        "hdurl": image,
        "copyright": _texte_propre(post.get("copyright") or ""),
        "permalink": permalink,
        "source_api": "wordpress",
    }
    if media_type == "video":
        # La source WordPress ne fournit PLUS d'URL YouTube : seulement la
        # page article et un STILL en PNG (hdurl). → url = permalink (lien
        # cliquable), thumbnail_url = le still.
        data["url"] = permalink
        data["thumbnail_url"] = image
    else:
        # `url` doit rester l'image DIRECTE : Discord (embed), l'archivage
        # et l'anti-doublon s'appuient tous dessus.
        data["url"] = image or permalink
    return data


def _chercher_wp(date: Optional[str]) -> Optional[dict]:
    """APOD du jour (ou de `date`) via la source officielle.

    None = « je ne peux rien dire » (source muette, OU date absente des
    25 derniers posts) → le repli legacy est alors seul juge.
    """
    posts = _wp_posts()
    if not posts:
        return None
    if not date:
        return _normaliser_wp(posts[0])
    for post in posts:
        if (post.get("date") or "").strip() == date:
            return _normaliser_wp(post)
    logger.info(
        "Date %s absente de la source WordPress (25 derniers posts) — repli legacy",
        date,
    )
    return None


async def fetch_apod(date: Optional[str] = None) -> dict:
    """Récupère les données APOD (source officielle nouvelle, repli legacy).

    1) WordPress REST `science.nasa.gov/wp-json/wp/v2/apod-basic` — source
       que la NASA désigne désormais comme officielle (bannière
       api.nasa.gov : « The APOD API has been updated. It now returns
       information from … The legacy APOD API will be archived on
       December 1, 2026 »), réponse normalisée dans le FORMAT LEGACY.
    2) Repli : `api.nasa.gov/planetary/apod` **uniquement si
       NASA_API_KEY est présente et avant le 01/12/2026** (archivage
       officiel). Clé absente, clé refusée ou date passée → aucune
       requête legacy.

    Contrat de retour INCHANGÉ : dict = données, {} = contenu dégradé
    (traité comme un échec par main.py), None = source injoignable.
    """
    global DERNIERE_ERREUR_API, _REPLI_LEGACY_INDISPONIBLE
    DERNIERE_ERREUR_API = None

    # ── 1) Source officielle WordPress (prioritaire) ─────────────
    try:
        wp = _chercher_wp(date)
    except Exception:  # jamais de plantage sur la source principale
        logger.exception("Source APOD WordPress plantée (non bloquant)")
        wp = None
    if wp:
        if payload_degrade(wp):
            logger.error(
                "⚠️ Source APOD WordPress : contenu dégradé — rejeté comme "
                "un échec (pas de faux embed)."
            )
        else:
            logger.info(
                "APOD %s récupéré via la source officielle WordPress (%s)",
                wp.get("date"),
                wp.get("media_type"),
            )
            return wp

    # ── 2) Repli : API NASA historique (jusqu'au 01/12/2026) ────
    # P01 (26/11/2026) : sans clé, on n'appelle PAS l'API legacy (elle
    # répondait avec DEMO_KEY un payload dégradé). Après le 01/12/2026,
    # elle est archivée : aucun appel, même si la clé est encore là.
    utilisable, raison = _repli_legacy_utilisable()
    if not utilisable:
        DERNIERE_ERREUR_API = f"WordPress muet ou date absente ; {raison}"
        logger.info("Repli APOD legacy non tenté : %s", raison)
        return None

    api_key = os.getenv("NASA_API_KEY")
    url = "https://api.nasa.gov/planetary/apod"
    params = {"api_key": api_key, "thumbs": "true"}

    if date:
        params["date"] = date

    try:
        response = requests.get(url, params=params, timeout=30)
        response.raise_for_status()
        data = response.json()
        if payload_degrade(data):
            logger.error(
                "⚠️ API APOD : payload dégradé (titre site + logo NASA au lieu "
                "de l'image du jour) — traité comme un échec pour éviter un "
                "faux embed."
            )
            return {}
        return data
    except requests.exceptions.HTTPError as e:
        # Une clé refusée (401/403) ou un endpoint explicitement disparu
        # (410) ne se répare pas tout seul : on coupe le repli pour ce
        # processus afin de ne pas le retenter à chaque cycle de 15 min.
        # ⚠️ 404 n'est PAS dans la liste : l'API legacy répond aussi 404
        # pour une date pas encore publiée — couper le repli à ce moment
        # ferait perdre le filet du lendemain.
        reponse = getattr(e, "response", None)
        code = getattr(reponse, "status_code", None)
        if code in (401, 403, 410):
            _REPLI_LEGACY_INDISPONIBLE = True
            logger.warning(
                "Repli APOD legacy désactivé pour ce processus (HTTP %s) — "
                "WordPress reste la source active.",
                code,
            )
        # Dernière erreur conservée pour l'alerte #logs du retry auto
        # (demande 01/10 : « mentionner que c'est l'erreur 500 »).
        # Fix 01/10 : l'exception requests embarque l'URL COMPLÈTE avec
        # ?api_key=… → jamais loguée ni alertée en clair (secret).
        DERNIERE_ERREUR_API = _message_erreur_sans_secret(e, api_key)
        logger.error("Erreur APOD API (repli legacy): %s", DERNIERE_ERREUR_API)
        return None
    except requests.exceptions.RequestException as e:
        # Dernière erreur conservée pour l'alerte #logs du retry auto
        # (demande 01/10 : « mentionner que c'est l'erreur 500 »).
        # Fix 01/10 : l'exception requests embarque l'URL COMPLÈTE avec
        # ?api_key=… → jamais loguée ni alertée en clair (secret).
        DERNIERE_ERREUR_API = _message_erreur_sans_secret(e, api_key)
        logger.error("Erreur APOD API (repli legacy): %s", DERNIERE_ERREUR_API)
        return None


def extract_youtube_id(url: str) -> Optional[str]:
    """Extrait l'ID YouTube d'une URL.

    Gère tous les formats rencontrés dans les flux APOD :
      - https://www.youtube.com/embed/VIDEOID?rel=0   (format NASA APOD)
      - https://www.youtube.com/watch?v=VIDEOID
      - https://youtu.be/VIDEOID
      - https://m.youtube.com/watch?v=VIDEOID
      - https://www.youtube.com/shorts/VIDEOID
      - https://vimeo.com/123456789 → non géré (return None)
    """
    if not url:
        return None

    parsed_url = urlparse(url)
    hostname = (parsed_url.hostname or "").lower().removeprefix("www.")
    segments = [seg for seg in parsed_url.path.split("/") if seg]

    if hostname == "youtu.be":
        return segments[0][:11] if segments else None

    if hostname in {"youtube.com", "m.youtube.com", "music.youtube.com"}:
        # /watch?v=VIDEOID
        video_id = parse_qs(parsed_url.query).get("v", [None])[0]
        if video_id:
            return video_id[:11]

        # /embed/VIDEOID, /shorts/VIDEOID, /live/VIDEOID, /v/VIDEOID
        if len(segments) >= 2 and segments[0] in {"embed", "shorts", "live", "v"}:
            return segments[1][:11]

    return None


def get_youtube_thumbnail(video_id: str) -> str:
    """Retourne l'URL de la miniature YouTube."""
    return f"https://img.youtube.com/vi/{video_id}/maxresdefault.jpg"


def build_apod_payload(apod_data: dict, summary_fr: str, ref_id: str = None) -> Optional[dict]:
    """Construit le payload Discord de l'APOD via la factory 1.4 (maquette 11).

    Règle vidéo stricte (2.1.3) : ne JAMAIS mettre une URL vidéo YouTube/
    Vimeo dans le champ image de l'embed (Discord attend une image valide).
      1. thumbnail_url NASA si fournie (thumbs=true)
      2. sinon miniature YouTube générée depuis l'ID (maxresdefault)
      3. sinon pas d'aperçu, mais le lien reste cliquable via un field dédié
    """
    title = apod_data.get("title", "Sans titre")
    date_apod = apod_data.get("date", "")
    media_type = apod_data.get("media_type", "image")
    url_media = apod_data.get("url", "")

    if media_type == "image":
        image_url = apod_data.get("hdurl") or url_media
        builder = apod_embed(
            title=title,
            summary_fr=summary_fr,
            date_apod=date_apod,
            image_url=image_url or None,
            ref_id=ref_id,
            url_article=apod_data.get("permalink") or None,
        )
        return builder.to_dict()

    if media_type == "video":
        thumbnail_url = apod_data.get("thumbnail_url") or apod_data.get("hdurl")
        video_id = extract_youtube_id(url_media) if url_media else None
        if not thumbnail_url and video_id:
            thumbnail_url = get_youtube_thumbnail(video_id)

        if not video_id and thumbnail_url:
            # Source WordPress (migration NASA 02/10) : plus d'URL YouTube,
            # seulement la page article + un STILL en PNG. On rend un embed
            # IMAGE avec le still et le lien de la vidéo dans la
            # description — passer l'URL de page web dans video_url
            # afficherait « 🎬 » pour ce qui n'est pas une vidéo, et
            # Discord refuse toute URL non image dans le champ image.
            builder = apod_embed(
                title=title,
                summary_fr=summary_fr,
                date_apod=date_apod,
                image_url=thumbnail_url,
                ref_id=ref_id,
                url_article=apod_data.get("permalink") or url_media or None,
            )
            payload = builder.to_dict()
            if url_media:
                payload["description"] = (
                    f"[▶ Voir la vidéo]({url_media})\n\n{payload.get('description', '')}"
                )
            return payload

        builder = apod_embed(
            title=title,
            summary_fr=summary_fr,
            date_apod=date_apod,
            video_url=url_media or None,
            thumbnail_url=thumbnail_url,
            ref_id=ref_id,
            url_article=apod_data.get("permalink") or None,
        )
        return builder.to_dict()

    logger.warning("Type de média APOD non pris en charge : %s", media_type)
    return None


def _identite_apod(payload: dict) -> str | None:
    """Date APOD extraite du payload (référence APD ou lien article).

    L'identité de rejeu doit tenir compte de la DATE : deux images
    distinctes ne sont jamais la même publication. Aucun identifiant n'est
    inventé — sans date reconnaissable, on rend None et l'appelant retombe
    sur l'empreinte de contenu du sender central.
    """
    try:
        texte = json.dumps(payload, ensure_ascii=False)
    except (TypeError, ValueError):
        return None
    m = _REF_APOD.search(texte)
    if m:
        return f"apod:{m.group(1)}"
    m = _LIEN_APOD.search(texte)
    if m:
        return f"apod:20{m.group(1)}-{m.group(2)}-{m.group(3)}"
    return None


async def send_payload(payload: dict, webhook_url: str) -> tuple[bool, Optional[str]]:
    """Envoie le payload au webhook Discord, sans rejeu aveugle.

    Contrat inchangé : (succès, id_message). Le succès n'est rendu que si
    Discord a CONFIRMÉ la création du message (2xx exploitable ou 204).

    Réutilise les garde-fous centraux de `discord_sender` :
      - identité de rejeu fondée sur la DATE APOD et la destination réelle
        (jamais le texte, qu'une correction ne doit pas pouvoir rejouer) ;
      - réservation concurrente renouvelée pendant les tentatives ;
      - timeout, erreur réseau ambiguë, 5xx et 200 illisible = livraison
        INCERTAINE : la date n'est pas marquée envoyée et le retry borné du
        module reprendra, sans renvoi immédiat ;
      - 429 court : attente puis nouvelle tentative (max 3) ; 429 long :
        abandon du cycle et échéance mémorisée, sans sommeil prolongé.

    Ne jamais convertir une incertitude en confirmation : l'anti-doublon
    APOD ne se marque qu'après un retour confirmé.
    """
    global LIVRAISON_INCERTAINE, LIVRAISON_REPORTEE
    LIVRAISON_INCERTAINE = None
    LIVRAISON_REPORTEE = None
    from sentinelle.core import discord_sender as garde

    def _etat(etat: str) -> None:
        global LIVRAISON_INCERTAINE
        LIVRAISON_INCERTAINE = etat == "incertaine"

    def _reportee() -> None:
        global LIVRAISON_REPORTEE
        LIVRAISON_REPORTEE = True

    if not webhook_url:
        logger.error("❌ Envoi APOD sans webhook — annulé")
        _etat("echouee")
        return False, None

    identite = _identite_apod(payload)
    if identite:
        empreinte = garde.empreinte_livraison(
            "apod", identite, webhook_url=webhook_url
        )
    else:
        # Repli compatible, sans inventer d'ID : empreinte de contenu.
        empreinte = garde._empreinte_message(
            "apod",
            {"embeds": [payload]},
            False,
            destination=garde._cle_webhook(webhook_url),
        )

    attente = garde._attente_restante(webhook_url)
    if attente > 0:
        logger.warning(
            "⏳ Envoi APOD reporté : rate limit encore actif pendant %.0fs",
            attente,
        )
        _etat("echouee")
        _reportee()
        return False, None

    autorise, raison, jeton = garde._reserver_livraison(empreinte)
    if not autorise:
        logger.error(
            "❌ Envoi APOD bloqué : livraison %s récente — aucun renvoi "
            "(la date reste non marquée, le retry borné reprendra)",
            raison,
        )
        _etat("incertaine")
        return False, None

    acquittee = False

    def _acquitter(etat: str) -> None:
        nonlocal acquittee
        garde._finaliser_livraison(empreinte, etat, jeton=jeton)
        acquittee = True
        _etat(etat)

    try:
        for tentative in range(3):
            # Un envoi multi-tentatives peut dépasser 60 s : la réservation
            # est renouvelée AVANT chaque POST, jamais laissée expirer.
            garde._renouveler_reservation(empreinte, jeton)
            try:
                response = requests.post(
                    f"{webhook_url}?wait=true",
                    json={"embeds": [payload]},
                    timeout=30,
                )
            except requests.exceptions.Timeout:
                logger.error(
                    "❌ Timeout envoi APOD (30 s) — livraison incertaine, "
                    "aucun renvoi"
                )
                _acquitter("incertaine")
                return False, None
            except requests.exceptions.RequestException as exc:
                # L'exception peut embarquer l'URL du webhook (token Discord) :
                # seuls le type et le chemin sont publiés.
                logger.error(
                    "❌ Erreur réseau envoi APOD : %s — livraison incertaine, "
                    "aucun renvoi",
                    type(exc).__name__,
                )
                _acquitter("incertaine")
                return False, None

            statut = response.status_code
            if 200 <= statut < 300:
                if statut == 204 or not response.content:
                    _acquitter("confirmee")
                    return True, None
                try:
                    data = response.json()
                except Exception:
                    # 2xx mais corps illisible : le message a pu partir.
                    logger.error(
                        "❌ Réponse %s illisible sur l'APOD — livraison "
                        "incertaine, aucun renvoi",
                        statut,
                    )
                    _acquitter("incertaine")
                    return False, None
                message_id = data.get("id") if isinstance(data, dict) else None
                logger.info("✅ Embed APOD envoyé à Discord")
                _acquitter("confirmee")
                return True, message_id

            if statut == 429:
                try:
                    data = response.json()
                    retry_after = float(data.get("retry_after", 1.0))
                    globale = bool(data.get("global", False))
                except Exception:
                    retry_after = 1.0
                    globale = False
                if not (0 <= retry_after <= garde.RETRY_AFTER_MAX_S):
                    logger.error(
                        "⏳ Retry-After de %.0fs sur l'APOD > %ss — abandon "
                        "contrôlé, aucun renvoi avant l'échéance",
                        retry_after, garde.RETRY_AFTER_MAX_S,
                    )
                    garde._programmer_attente(
                        webhook_url, retry_after, globale=globale
                    )
                    _acquitter("echouee")
                    _reportee()
                    return False, None
                logger.warning(
                    "⏳ Rate limit Discord sur l'APOD — attente de %.2fs "
                    "(tentative %d/3)",
                    retry_after, tentative + 1,
                )
                await asyncio.sleep(retry_after)
                continue

            logger.error("❌ Discord retourne %s sur l'APOD", statut)
            if statut >= 500:
                # Discord a pu créer le message avant de répondre en erreur.
                logger.warning(
                    "⚠️ Envoi APOD ambigu (%s) — livraison incertaine, "
                    "rejeu automatique retardé",
                    statut,
                )
                _acquitter("incertaine")
            else:
                _acquitter("echouee")
            return False, None

        logger.error(
            "❌ Rate limit Discord persistant sur l'APOD après 3 tentatives"
        )
        garde._programmer_attente(webhook_url, garde.RETRY_AFTER_MAX_S)
        _acquitter("echouee")
        _reportee()
        return False, None
    finally:
        if not acquittee:
            # Exception inattendue : la livraison reste incertaine et la
            # réservation est libérée, jamais laissée jusqu'à expiration.
            garde._finaliser_livraison(empreinte, "incertaine", jeton=jeton)
            LIVRAISON_INCERTAINE = True


# ── Compat : fonctions historiques conservées pour les tests/anciens appels ──

def build_apod_embed(apod_data: dict, explanation_fr: str) -> Optional[dict]:
    """Ancien nom de build_apod_payload (conservé pour compatibilité)."""
    return build_apod_payload(apod_data, explanation_fr)


async def send_to_discord(embed_data: dict, webhook_url: str):
    """Ancien nom de send_payload (conservé pour compatibilité)."""
    return await send_payload(embed_data, webhook_url)


async def process_apod(
    date: Optional[str] = None,
    webhook_url: str = "",
    dry_run: bool = False,
    ref_id: Optional[str] = None,
    note: Optional[str] = None,
) -> Optional[dict]:
    """Récupère APOD, traduit son texte et construit le payload final.

    `note` : texte de la note de retard (« ⏳ Livré avec 1 jour de
    retard… »). Elle est INSÉRÉE DANS LE PAYLOAD AVANT L'ENVOI —
    bug réel du 02/10 : l'appelant (modules/apod/main.py) calculait la
    note APRÈS ce retour, alors que l'envoi a lieu ici : Discord ne
    recevait jamais la note (seul le dry-run, qui n'envoie rien, la
    montrait).

    Retourne le payload construit (utile pour les tests et le dry-run),
    ou None si l'API a échoué, si le média n'est pas pris en charge, ou
    si le texte français est indisponible (« français ou rien »).
    """
    apod_data = await fetch_apod(date)

    if not apod_data:
        logger.warning("Aucune donnée APOD récupérée")
        return None

    title_en = apod_data.get("title", "")
    explanation_en = apod_data.get("explanation", "")

    from sentinelle.modules.apod.translation_service import APODTranslationService

    translation_service = APODTranslationService()
    translation_result = translation_service.translate_and_summarize(title_en, explanation_en)

    # Retour 25/10 : traduction IMPOSSIBLE (Gemini indisponible) →
    # translate_and_summarize renvoie {"degraded": True} au lieu de lever.
    # Retour 25/11/2026 : ce compromis est RÉVOQUÉ — « c'est français ou
    # rien ». La carte du 25/11 est partie avec le titre VO, sans résumé
    # et donc en anglais. Désormais une indisponibilité ne produit AUCUN
    # envoi : le cycle rend la main à main.py, qui arme la chaîne de retry
    # avec la date épinglée (45 min × 27 ≈ 20 h de patience) et livre
    # l'image en français plus tard, avec sa note de retard.
    # Retour 26/11/2026 : le 503 « high demand » n'est plus une exception
    # générique (10 min, sans plafond) — il rejoint le 429 sur la même
    # chaîne bornée.
    degradation = translation_result.get("degraded") if translation_result else False
    summary_fr = (
        translation_result.get("summary_fr")
        or translation_result.get("description_fr")
        or ""
    )

    global ENVOI_ECHOUE, TRADUCTION_INDISPONIBLE, DERNIERE_ERREUR_TRADUCTION
    global LIVRAISON_INCERTAINE, LIVRAISON_REPORTEE
    ENVOI_ECHOUE = None
    TRADUCTION_INDISPONIBLE = None
    DERNIERE_ERREUR_TRADUCTION = None
    LIVRAISON_INCERTAINE = None
    LIVRAISON_REPORTEE = None

    if degradation:
        TRADUCTION_INDISPONIBLE = True
        DERNIERE_ERREUR_TRADUCTION = (
            "surcharge 503" if translation_result.get("cause") == "503"
            else "quota 429"
        )
        logger.warning(
            "Gemini indisponible (%s) — APOD du %s NON ENVOYÉ : "
            "« français ou rien » (retry avec date épinglée).",
            DERNIERE_ERREUR_TRADUCTION,
            apod_data.get("date"),
        )
        return None

    payload = build_apod_payload(apod_data, summary_fr, ref_id=ref_id)

    # Note de retard AVANT l'envoi (l'APOD n'a volontairement pas de
    # field propre : on l'insère dans le pied de l'embed, avant
    # l'horodatage, comme le faisait l'ancien code — mais au bon moment).
    if payload and note:
        if payload.get("fields"):
            payload["fields"].insert(-1, {
                "name": "⏳ Retard",
                "value": note,
                "inline": False,
            })
        elif payload.get("description"):
            payload["description"] = f"{payload['description']}\n\n{note}"

    if payload and not dry_run and webhook_url:
        ok, message_id = await send_payload(payload, webhook_url)
        ENVOI_ECHOUE = not ok
        if not ok:
            # Envoi refusé par Discord → None : l'appelant ne marquera PAS
            # la date comme envoyée, l'APOD sera retesté au prochain cycle.
            return None

        # Traçabilité (retour récap 00h00 : l'APOD n'apparaissait jamais
        # dans « Signaux du jour » car aucun event n'était créé). L'event
        # n'est créé qu'APRÈS un envoi réussi (idempotence via
        # external_id = date APOD, et l'anti-doublon apod_history bloque
        # tout repost de la même date de toute façon).
        apod_date = apod_data.get("date", "")
        event_id = db.creer_event(
            categorie="apod",
            titre=title_en or "Image du jour",
            sous_categorie=("video" if apod_data.get("media_type") == "video" else "image"),
            description=None,
            date_evenement=apod_date or None,
            statut="termine",
            # Suggestion 18/11 : le résumé français est conservé pour la
            # copie publique #apod (le payload privé, lui, repart de
            # `summary_fr` au moment de l'envoi).
            donnees_brutes={**apod_data, "summary_fr": summary_fr},
            source="nasa",
            external_id=f"apod-{apod_date}" if apod_date else None,
        )
        if message_id:
            db.enregistrer_message_discord(event_id, "apod", message_id, "apod")

    return payload
