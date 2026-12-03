"""
📰 SENTINELLE SPATIALE — Module ACTUS (4.4)

Le journal d'actualité spatiale généraliste (specs 4.4) : tout ce qui
ne relève pas d'une mission suivie (4.3) — politique spatiale, industrie
(HLS, Starliner…), découvertes sans mission, Artemis, télescopes…

Chaîne specs :
  1. Agréger les flux RSS (NASA news-release, ESA — idem 4.3, en commun)
  2. SCORING IA de pertinence (Gemini, JSON 0-10) → ne garder que
     3-5 news PAR JOUR (les meilleures)
  3. Résumé FR stylé pour chaque retenue (même service, cache)

Un message groupé par cycle avec les 3-5 retenues (titre + résumé +
lien). Anti-doublon guid (source_state, partagé logiquement avec 4.3 :
un guid annoncé en missions ne revient pas ici et inversement).
Signal 📶📶 (source officielle, mais importance variée).
"""

import html
import json
import logging
import os
import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import requests

from sentinelle.core import database as db
from sentinelle.core.discord_sender import discord_sender
from sentinelle.core.embed_templates import journal_embed

logger = logging.getLogger(__name__)

RSS_SOURCES = [
    ("NASA", "https://www.nasa.gov/news-release/feed/"),
    # 18/11 : les deux anciens flux ESA (Space_Science et Space_News)
    # renvoient 404. Le flux officiel encore servi est TopNews, qui
    # redirige vers /rss/latest-news-homepage.rss (200, 15 items
    # vérifiés depuis la VM). Un seul flux ESA suffit : le dédoublonnage
    # inter-flux écarte les redites avec NASA/Phys.org.
    ("ESA", "https://www.esa.int/rssfeed/TopNews"),
    # 05/10 (retour utilisateur : Elias 2-24 b relayé par la presse FR
    # trois semaines après NASA/Keck, jamais vu par les flux) :
    # élargissement validé en réel (HTTP 200 + titres pertinents, VM) :
    #   - NASA breaking news : toute l'agence (Universe, Hubble, missions)
    #     — le flux news-release seul laissait des communiqués de côté ;
    #   - Phys.org space-news : couverture internationale large
    #     (découvertes, observatoires, cosmologie).
    # Écartés après test (VM, 05/10) : JPL feed 403, ESO 404,
    # ScienceDaily = annuaire vide.
    ("NASA breaking", "https://www.nasa.gov/rss/dyn/breaking_news.rss"),
    ("Phys.org", "https://phys.org/rss-feed/space-news/"),
]

MAX_PAR_JOUR = 5     # specs : 3-5 par jour
MIN_SCORE = 5.0      # sous ce score, pas d'alerte du tout
FENETRE_JOURS = 2    # latence de publication des flux

# Retour 18/11 (19h10 UTC) : le rattrapage actus au boot est resté
# bloqué sur un 503 Gemini, empêchant la ligne « SENTINELLE SPATIALE en
# surveillance » de s'afficher. On borne chaque appel comme la traduction
# des lancements (8 s) et on désactive les retries internes du SDK : le
# scoring garde ses 6 modèles de repli et l'heuristique, mais ne peut
# plus immobiliser le boot.
GEMINI_TIMEOUT_MS = 8000

# Un seul journal par jour (specs 4.4) : le module est idempotent sur la
# DATE, pas seulement sur les guids. Sans ce verrou, un lancement manuel
# (`--once actus`) ou une mise à jour tardive des flux en fin de soirée
# produisait un DEUXIÈME message dans #ciel-du-jour (vu le 02/10 : 5 actus
# à 20h04, puis 3 actus à 21h50).
ETAT_JOURNAL = "actus_journal"
TZ_PARIS = ZoneInfo("Europe/Paris")

# 05/10 : distinction calme éditorial / incident réseau. Posé par
# fetch_actus, lu par run_actus : un calme consomme le créneau du journal
# (le rattrapage ne doit pas le rejouer), un incident l'ouvre (le journal
# du jour doit sortir au prochain redémarrage).
_derniere_recolte_incident = False

# 02/10 : Discord affiche un CARRÉ NOIR quand on lui donne une URL qui n'est
# pas une image. Le flux NASA fournit parfois une enclosure YouTube
# (`https://www.youtube.com/embed/…`) : elle partait telle quelle dans
# l'embed. On n'accepte que les URL qui FINISSENT par une extension image
# (le paramètre de requête — `?w=1200` — est ignoré).
EXTENSIONS_IMAGE = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif")

# 03/10 : le flux NASA (news-release/feed/) publie aussi l'APOD du jour,
# titré « APOD: <date> – <sujet> » et lié sur science.nasa.gov/image-article/
# apod-… . Le module APOD le poste DÉJÀ chaque matin à 7h30 : le journal
# spatial ne doit donc jamais le reprendre. Sans ce filtre, une journée
# calme se retrouvait avec UN SEUL item — la redite de l'APOD — ce qui
# donnait l'impression d'une panne alors que les flux étaient pleins.
# Motifs volontairement stricts : « apod » en DÉBUT de titre suivi d'une
# frontière de mot (`\b`), sinon « APODISITION » serait escamoté. Côté lien,
# « apod » doit former un segment d'URL (`apod-…`, `/apod/`, `apod.nasa.gov`).
RE_TITRE_APOD = re.compile(r"^(?:apod\b|astronomy picture of the day\b)", re.I)
RE_LIEN_APOD = re.compile(r"(?:^|[\w./-])apod(?:[-/.]|$)", re.I)


def _est_apod(item: dict) -> bool:
    """Vrai si l'item du flux est l'APOD du jour (déjà posté à 7h30)."""
    titre = (item.get("titre") or "").strip()
    lien = (item.get("lien") or "")
    return bool(RE_TITRE_APOD.match(titre) or RE_LIEN_APOD.search(lien))


def _image_directe(url: str) -> str:
    """URL d'image RÉELLEMENT affichable par Discord, sinon vide."""
    if not url:
        return ""
    sans_query = url.split("?", 1)[0].split("#", 1)[0].lower()
    return url if sans_query.endswith(EXTENSIONS_IMAGE) else ""


# Retour 06/10 : « l'image du journal doit être plus grosse, comme pour
# le #lancements ». Le 1ᵉʳ article peut ne fournir qu'une vignette
# minuscule (phys.org ~180 px) que Discord affiche à sa taille naturelle
# dans le grand emplacement de l'embed. On choisit donc la PLUS GRANDE
# image RÉELLE des articles retenus : sondage de l'en-tête HTTP (128 Ko
# suffisent pour lire les dimensions via PIL), budget serré, jamais
# bloquant (échec = candidat suivant, repli = 1ʳᵉ URL valide).
#
# Retour 08/10 (capture utilisateur : l'image du journal reste petite) :
# ESA fournit dans son RSS une vignette *_card_full.jpg (~500 px), mais
# la MÊME image existe en *_pillars.jpg (1920 px, testé 08/10 en réel :
# Webb 1920×1791, house-of-mirrors 1920×1857). LE REFLEXE : pour toute
# URL ESA, proposer la variante _pillars AVANT le sondage — c'est elle
# qui est affichée GRAND. Les articles NASA gardent leurs images nativement
# grandes (assets.science.nasa.gov).
DIM_MIN_GRANDE_PX = 700      # dès cette largeur, inutile de sonder plus
MAX_OCTETS_SONDAGE = 131072  # l'en-tête suffit pour lire les dimensions
SONDAGES_MAX = 5             # budget : 5 images max par journal (1/jour)
# 08/10-bis : phys.org/csz fournit la MINIATURE dans le RSS (/tmb/, 90×90
# mesuré) mais les variantes agrandies existent : /800a/ (800×530) et
# scx2.b-cdn.net/gfx/news/ (1280×1136, testés en réel sur la VM).
# La variante GFX est proposée en premier (la plus grande), /800a en
# repli, /tmb en dernier recours.
def _variantes_esa(url: str) -> list[str]:
    """Retourne les variantes de tailles d'une URL d'image, de la plus
    GRANDE à l'URL d'origine (08/10 : ESA _pillars, phys.org gfx/800a).
    Autre source → [url]."""
    # 1) ESA _card_full → _pillars (1920 px)
    if "esa.int" in url and "_card_full" in url:
        pillars = url.rsplit("_card_full", 1)
        if len(pillars) == 2:
            ens = ".jpg" if pillars[1].lower().startswith(".jpg") else ".png"
            return [pillars[0] + "_pillars" + ens, url]
    # 2) phys.org/csz miniature /tmb/ → gfx (1280) puis /800a/ (800)
    if "/tmb/" in url and "." in url.rsplit("/", 1)[-1]:
        racine, ext = url.rsplit(".", 1)
        gfx = racine.replace("/csz/news/tmb/", "/gfx/news/") + "." + ext
        gfx = gfx.replace("scx1.b-cdn.net", "scx2.b-cdn.net").replace(
            "scx3.b-cdn.net", "scx2.b-cdn.net"
        )
        huit = racine.replace("/csz/news/tmb/", "/csz/news/800a/") + "." + ext
        return [gfx, huit, url]
    return [url]


def _dimensions_image(url: str) -> tuple[int, int] | None:
    """(largeur, hauteur) réelles de l'image, ou None (réseau KO, format
    illisible, en-tête tronqué…). Lecture d'en-tête seulement (stream) —
    jamais l'image complète."""
    try:
        import io

        from PIL import Image

        with requests.get(
            url,
            stream=True,
            timeout=8,
            headers={"User-Agent": "SentinelleSpatiale/1.0 (bot Discord astro)"},
        ) as reponse:
            reponse.raise_for_status()
            buf = io.BytesIO()
            for morceau in reponse.iter_content(chunk_size=32768):
                buf.write(morceau)
                if buf.tell() >= MAX_OCTETS_SONDAGE:
                    break
        image = Image.open(buf)
        largeur, hauteur = image.size
        image.close()
        return (int(largeur), int(hauteur))
    except Exception:
        return None


def _meilleure_image(retenues: list[dict]) -> str:
    """La plus GRANDE image des articles retenus (surface largeur ×
    hauteur), ordre des scores respecté, sondage limité et non bloquant.
    08/10 : les URL ESA déclinent leur variante _pillars (1920 px) en tête
    de candidature — testée AVANT la vignette card_full. Repli : la 1ʳᵉ
    URL valide (comportement d'avant le 06/10)."""
    candidats: list[str] = []
    for n in retenues:
        url = _image_directe(n.get("image", ""))
        for variante in _variantes_esa(url):
            if variante and variante not in candidats:
                candidats.append(variante)
        if len(candidats) >= SONDAGES_MAX + 1:
            break
    if not candidats:
        return ""
    premiere = candidats[0]
    meilleure, surface_max = "", 0
    for url in candidats[: SONDAGES_MAX + 1]:
        dims = _dimensions_image(url)
        if dims is None:
            continue
        surface = dims[0] * dims[1]
        if surface > surface_max:
            meilleure, surface_max = url, surface
        if dims[0] >= DIM_MIN_GRANDE_PX:
            break  # déjà « grosse comme #lancements » : budget épargné
    return meilleure or premiere


def _date_journal() -> str:
    """Date du journal au format ISO — heure de PARIS, pas UTC.

    Le libellé « Le journal du … » et le verrou journalier doivent dire la
    MÊME chose : à 00h30 Paris (23h30 UTC la veille) la date UTC affichait
    la veille et décalait le verrou d'un jour.
    """
    return datetime.now(TZ_PARIS).strftime("%Y-%m-%d")


def _journal_deja_envoye() -> bool:
    """Le journal spatial a-t-il déjà été posté aujourd'hui ?"""
    etat = db.charger_state(ETAT_JOURNAL) or {}
    return etat.get("donnees_etat", {}).get("date") == _date_journal()


# ══════════════════════════════════════════════════════════════════
# Extraction RSS (regex robuste — même moteur que 4.3)
# ══════════════════════════════════════════════════════════════════

def _extraire_titres(rss_text: str) -> list[dict]:
    items = []
    blocs = re.split(r"<item[\s>]|<entry[\s>]", rss_text)[1:]
    for bloc in blocs[:60]:
        titre = re.search(r"<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", bloc, re.S)
        guid = re.search(r"<guid[^>]*>(.*?)</guid>|<id>(.*?)</id>", bloc, re.S)
        lien = re.search(r"<link>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</link>", bloc, re.S)
        if titre:
            # Image (phase 7.2) : enclosure media:content/enclosure du 1ᵉʳ
            # article — NASA fournit une photo par news, ESA rarement.
            #
            # 02/10 : le flux NASA annonce la VIDÉO (`<media:content
            # medium="video">`) en 1ᵉʳ candidat et la photo en 2ᵉ
            # (`<media:thumbnail url="…jpg">`). Prendre le 1ᵉʳ
            # renvoyait une page YouTube → CARRÉ NOIR affiché. On essaie
            # donc les candidats dans l'ordre et on ne garde que le
            # PREMIER réellement affichable (les seuls items qui portent
            # une image sont aussi les rares votres avec photo).
            images = re.findall(
                r'<media:(?:content|thumbnail)[^>]*url="([^"]+)"'
                r'|<enclosure[^>]*url="([^"]+)"',
                bloc,
            )
            image = next(
                (
                    valide
                    for candidate in images
                    if (valide := _image_directe((candidate[0] or candidate[1]).strip()))
                ),
                "",
            )
            items.append({
                # 02/10 : le flux NASA échappe certaines entités —
                # « NASA&#8217;s DAVINCI » sortait tel quel dans le salon.
                "titre": html.unescape(
                    re.sub(r"\s+", " ", titre.group(1)).strip()
                ),
                # 28/10 (preuve sur le flux NASA réel, VM) : un item avec
                # <guid></guid> VIDE rend group(1)="" (falsy) et l'ancien
                # `or` basculait sur group(2)=None → 'NoneType' object has
                # no attribute 'strip' (planage actus du 27/10 19h00 +
                # missions ×11). Fallback titre comme pour un guid absent.
                "guid": (
                    (guid.group(1) or guid.group(2) or titre.group(1))
                    if guid
                    else titre.group(1)
                ).strip(),
                "lien": html.unescape(
                    lien.group(1).strip() if lien and lien.group(1) else ""
                ),
                "image": image,
            })
    return items


def _titre_normalise(titre: str) -> str:
    """Titre comparable (cas, ponctuation et espaces neutralisés)."""
    return re.sub(r"[^a-z0-9]+", " ", (titre or "").lower()).strip()


def fetch_actus() -> list[dict]:
    """Toutes les news récentes, toutes sources confondues.

    L'APOD du jour est écarté : il est déjà publié chaque matin par le
    module APOD, et le reprendre ici ne ferait que le dupliquer.
    Un même article repris par DEUX flux (guids différents — p. ex. NASA
    news-release ET NASA breaking) n'est gardé qu'UNE fois : dédoublonnage
    par titre normalisé, la première source de la liste gagne (ordre =
    priorité éditoriale).

    Toutes sources RSS KO → note « echec » au superviseur : le cycle
    renverra 0 (créneau NON consommé) et le rattrapage retentera plus
    tard au lieu d'enterrer le journal du jour.
    """
    news = []
    echecs = 0
    apods_ecartes = 0
    doublons_ecartes = 0
    titres_vus: set[str] = set()
    global _derniere_recolte_incident
    _derniere_recolte_incident = False
    for source, url in RSS_SOURCES:
        try:
            r = requests.get(url, timeout=20, headers={"User-Agent": "Mozilla/5.0"})
            r.raise_for_status()
            for item in _extraire_titres(r.text):
                if _est_apod(item):
                    apods_ecartes += 1
                    continue
                cle = _titre_normalise(item["titre"])
                if cle and cle in titres_vus:
                    doublons_ecartes += 1
                    continue
                titres_vus.add(cle)
                item["source"] = source
                news.append(item)
        except requests.RequestException as exc:
            logger.error("RSS %s injoignable : %s", source, exc)
            echecs += 1
    if apods_ecartes:
        logger.info(
            "%d APOD écarté(s) du journal spatial (déjà posté à 7h30)", apods_ecartes
        )
    if doublons_ecartes:
        logger.info(
            "%d doublon(s) inter-flux écarté(s) (même histoire, guids distincts)",
            doublons_ecartes,
        )
    if echecs == len(RSS_SOURCES):
        # TOUTES les sources RSS sont KO : le journal serait silencieusement
        # vide et passerait pour un calme éditorial — incident à signaler.
        # (Une seule source morte = dégradation acceptable, les autres couvrent.)
        _derniere_recolte_incident = True
        from sentinelle.core import superviseur

        superviseur.noter_execution("actus", "echec")  # toutes sources RSS KO
    return news


# ══════════════════════════════════════════════════════════════════
# Scoring Gemini (JSON strict, repli heuristique)
# ══════════════════════════════════════════════════════════════════

def _gemini_client():
    """Client Gemini du projet (clé .env) — None si absent."""
    if not os.getenv("GEMINI_API_KEY"):
        return None
    try:
        from sentinelle.modules.apod.translation_service import APODTranslationService

        return APODTranslationService(timeout_ms=GEMINI_TIMEOUT_MS)
    except Exception:
        return None


def _demander_gemini(service, prompt: str) -> str | None:
    """Un appel texte brut via le service commun (fallback multi-modèles)."""
    try:
        reponse = service.client.models.generate_content(
            model=service.MODELS[0], contents=prompt
        )
        return (reponse.text or "").strip()
    except Exception:
        for modele in service.MODELS[1:]:
            try:
                reponse = service.client.models.generate_content(
                    model=modele, contents=prompt
                )
                return (reponse.text or "").strip()
            except Exception:
                continue
    return None


def scorer_actus(news: list[dict]) -> dict[str, dict]:
    """Score de pertinence 0-10 par titre (Gemini) ; repli heuristique.

    Retourne {guid: {"score": float, "resume": str | None}}.
    """
    if not news:
        return {}
    resultats: dict[str, dict] = {}

    service = _gemini_client()
    if service:
        lignes = "\n".join(f"{i}. {n['titre']}" for i, n in enumerate(news, 1))
        prompt = f"""Voici des actualités spatiales récentes :
{lignes}

Pour CHAQUE numéro, donne un score de pertinence 0-10 pour un public
passionné d'astronomie (missions, découvertes, Exploration > politique ;
lancements et scientifique = haut, événements internes = bas),
puis un résumé en français de 20 mots max.

Réponds UNIQUEMENT en JSON valide (tableau) :
[{{"n": 1, "score": 7.5, "resume": "..."}}, ...]"""
        brut = _demander_gemini(service, prompt)
        if brut:
            try:
                match = re.search(r"\[.*\]", brut, re.S)
                if not match:
                    raise ValueError("pas de tableau JSON dans la réponse")
                for entree in json.loads(match.group(0)):
                    i = int(entree["n"]) - 1
                    if 0 <= i < len(news):
                        resultats[news[i]["guid"]] = {
                            "score": float(entree.get("score", 0)),
                            "resume": (entree.get("resume") or "").strip() or None,
                        }
            except (ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
                logger.warning("Scoring Gemini illisible (%s) — repli heuristique", exc)
                resultats = {}

    # Repli heuristique : mots-clés fort ≠ faible (jamais bloquant)
    for n in news:
        if n["guid"] in resultats:
            continue
        bas = n["titre"].lower()
        score = 4.0
        if any(m in bas for m in ("discovery", "first", "telescope", "webb",
                                   "asteroid", "mars", "moon", "artemis", "exoplanet")):
            score += 2.5
        if any(m in bas for m in ("internship", "webinar", "apply", "event",
                                   "celebrate", "commemorate")):
            score -= 3.0
        resultats[n["guid"]] = {"score": score, "resume": None}
    return resultats


# ══════════════════════════════════════════════════════════════════
# Cycle
# ══════════════════════════════════════════════════════════════════

def run_actus(dry_run: bool = False) -> int:
    """News → scoring → les 3-5 meilleures du jour → 1 message groupé."""
    # Verrou journalier AVANT le fetch (0 appel réseau inutile) ; l'aperçu
    # (dry_run) reste toujours possible pour diagnostic.
    if not dry_run and _journal_deja_envoye():
        # 05/10 : le journal du jour est DÉJÀ livré (p. ex. rattrapé à 16h53
        # après redémarrage) — le créneau cron de 20h est CONSOMMÉ (return 1).
        # Un 0 laisserait le créneau ouvert : le rattrapage l'aurait rejoué
        # au prochain redémarrage, et passé minuit (verrou journalier périmé)
        # un SECOND journal serait parti le lendemain matin.
        logger.info("Journal spatial déjà publié aujourd'hui — créneau consommé")
        return 1

    news = fetch_actus()
    etat = db.charger_state("actus") or {}
    vus = set(etat.get("donnees_etat", {}).get("guids", []))
    # Une news déjà annoncée par MISSIONS ne se répète pas ici
    etat_missions = db.charger_state("missions") or {}
    vus |= set(etat_missions.get("donnees_etat", {}).get("guids", []))

    nouvelles = [n for n in news if n["guid"] not in vus]
    if not nouvelles:
        # Retour utilisateur 05/10 : le calme ÉDITORIAL consomme le créneau
        # (return 1). Un 0 laisserait le créneau ouvert et le mécanisme de
        # rattrapage rejouerait le journal au prochain redémarrage du bot
        # (constaté : journal rejoué à 16h53 après le déploiement de 16h51,
        # puis un second à 20h00). Le 0 est réservé à l'INCIDENT (toutes
        # les sources RSS KO) : le journal du jour doit sortir plus tard,
        # pas être enterré sous un silence.
        if not dry_run:
            if _derniere_recolte_incident:
                logger.error(
                    "Journal du jour non livré : toutes les sources RSS étaient KO"
                )
                return 0
            logger.info(
                "Aucune nouvelle du jour — créneau du journal consommé (ciel calme)"
            )
        return 1

    scores = scorer_actus(nouvelles)
    retenues = sorted(
        (n for n in nouvelles if scores.get(n["guid"], {}).get("score", 0) >= MIN_SCORE),
        key=lambda n: scores[n["guid"]]["score"],
        reverse=True,
    )[:MAX_PAR_JOUR]

    if not retenues:
        # Rien ne mérite une alerte : on marque tout comme traité, et le
        # créneau est consommé (même logique que le calme ci-dessus —
        # sinon le rattrapage rejouerait le cycle au prochain redémarrage).
        if not dry_run:
            _sauver(vus | {n["guid"] for n in nouvelles})
            logger.info(
                "Aucune actualité au-dessus du seuil — créneau du journal consommé"
            )
        return 1

    lignes = []
    for n in retenues:
        resume = scores[n["guid"]].get("resume")
        lien = f" → {n['lien']}" if n.get("lien") else ""
        lignes.append(f"• **{n['titre']}**{lien}" + (f"\n  ↳ {resume}" if resume else ""))

    # Retour utilisateur 29/09 : le journal spatial a son PROPRE gabarit
    # ("JOURNAL SPATIAL", réf. JSR) et vit dans #ciel-du-jour — il ne doit
    # plus partir sur #cosmos-violent ni emprunter l'entête "Signals du jour".
    builder = journal_embed(
        titres_resume=lignes,
        date_text=datetime.now(TZ_PARIS).strftime("%d/%m/%Y"),
        timestamp_text=f"Le journal du {datetime.now(TZ_PARIS):%d/%m/%Y} — {len(retenues)} actualité(s)",
        # Phase 7.2 : une image pour « rendre les messages moins tristes »
        # (Discord limite à une grande image par embed). Retour 06/10 :
        # « elle doit être plus grosse, comme #lancements » — le 1ᵉʳ
        # article peut ne fournir qu'une vignette minuscule → on choisit
        # la PLUS GRANDE image réelle des articles retenus. _image_directe
        # continue d'écarter les URL non-image (carré noir dans le salon).
        image_url=_meilleure_image(retenues) or None,
    )
    payload = builder.to_dict()

    if dry_run:
        for n in retenues:
            logger.info(
                "[DRY-RUN] Score %.1f — %s", scores[n["guid"]]["score"], n["titre"][:60]
            )
        return 1

    import asyncio

    message_id = asyncio.run(
        discord_sender.send_embed("ciel_du_jour", payload, subcategory="resume")
    )
    if not message_id:
        logger.error("Échec envoi actus (retry au prochain cycle)")
        return 0

    # Enregistre + marque (les retenues ET les écartées, elles ne reviendront pas)
    event_id = db.creer_event(
        categorie="ciel_du_jour",
        titre=f"Journal spatial — {len(retenues)} actualité(s)",
        sous_categorie="resume",
        description=json.dumps([n["titre"] for n in retenues]),
        date_evenement=None,
        statut="termine",
        donnees_brutes={"retenues": retenues},
        source="rss_actus",
        external_id=f"actus-{datetime.now(timezone.utc):%Y%m%d%H%M}",
    )
    db.enregistrer_message_discord(event_id, "journal", message_id, "ciel_du_jour")
    _marquer_journal(len(retenues))
    _sauver(vus | {n["guid"] for n in nouvelles})
    logger.info("Journal spatial envoyé dans #ciel-du-jour : %d actualité(s)", len(retenues))
    return 1


def _marquer_journal(nombre: int) -> None:
    """Verrouille le jour : plus un second journal aujourd'hui.

    Écrit UNIQUEMENT après un envoi réussi (comme `_sauver`) : si Discord
    refuse le message, le cycle suivant doit pouvoir réessayer.
    """
    db.sauvegarder_state(
        module=ETAT_JOURNAL,
        dernier_id_traite=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M"),
        donnees_etat={"date": _date_journal(), "actualites": nombre},
    )


def _sauver(vus: set) -> None:
    db.sauvegarder_state(
        module="actus",
        dernier_id_traite=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M"),
        donnees_etat={"guids": sorted(vus)[-1000:]},
    )
