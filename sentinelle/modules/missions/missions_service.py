"""
🛰️ SENTINELLE SPATIALE — Module MISSIONS (4.3)

Les news des missions scientifiques suivies (specs 4.2) : rovers,
sondes, télescopes — PAS l'ISS en tant que telle. Liste en config
(modifiable sans code) : JUICE, Europa Clipper, Perseverance, Curiosity,
Psyche, Roman, Hera, BepiColombo, OSIRIS-APEX, New Horizons, Juno,
Solar Orbiter, Parker Solar Probe, Voyager 1/2…

Sources : RSS publics NASA (news-release) + ESA (Space Science) — le
flux JPL renvoie 403 au script (CF) ; ses news passent par le flux NASA.

Chaîne de traitement (specs 4.2) :
  - Chaque item RSS → rattachement à une mission par matching de noms
    (alias inclus : "Juice" ↔ JUICE, "Curiosity" ↔ MSL…)
  - Résumé FR stylé par Gemini (service commun, cache md5, repli
    multi-modèles) — si la traduction FR manque, la carte est REPORTÉE
    au cycle suivant, jamais envoyée en anglais (retour 18/11, carte
    Chandra de 00h12 : « pas de résumé anglais, tu renvoies plus tard
    lorsque la trad est dispo »)
  - Regroupement par MISSION (retour 30/09 : 3 news BepiColombo dans le
    même cycle = 3 messages d'affilée, même réf → flood) : UN embed par
    mission et par cycle, liste numérotée des publications, réf unique
  - Throttle : 5 embeds MAX par cycle ; les missions au-delà sont
    reportées au prochain cycle (trace discrète #logs, jamais perdues).
    Les news hors missions suivies sont IGNORÉES ici (le 4.4 Actus les
    prend). Jalons spéciaux repérés dans le titre
Anti-doublon : GUID RSS en mémoire source_state + empreinte persistante
du titre et du contenu (30 j) — NASA republie parfois la même actualité
sous une autre URL/GUID (retour 20/11 : collage des 49 forages Curiosity).
"""

import html
import logging
import re
from datetime import datetime, timedelta, timezone

import requests

from sentinelle.core import database as db
from sentinelle.core.discord_sender import discord_sender
from sentinelle.core.config import config
from sentinelle.core.embed_templates import mission_embed
from sentinelle.core.ref_generator import generer_reference_unique
from sentinelle.core.rss_extract import EXTRAIT_PREFIX, extraire_extrait, lien_source
from sentinelle.modules.missions.missions_catalogue import MISSIONS_TOUTES, contexte_mission

logger = logging.getLogger(__name__)

RSS_SOURCES = [
    ("NASA", "https://www.nasa.gov/news-release/feed/"),
    # 09/10 : catalogue des missions élargi à TOUTES les missions
    # NASA (page A-Z officielle) et ESA (tous programmes). Le flux
    # Space_Science seul ratait les news des autres directions ESA
    # (Copernicus/Sentinel, εpsilon/HRE, EarthCARE…) → ajout du flux
    # ESA Top News (vérifié 200 + parsing OK le 09/10).
    # 18/11 : Space_Science et Our_Activities renvoient désormais 404 ;
    # TopNews (redirigé vers /rss/latest-news-homepage.rss) est le flux
    # officiel encore actif et couvre toutes les directions ESA.
    ("ESA", "https://www.esa.int/rssfeed/TopNews"),
]

# 09/10 : séparation RÉELLE entre la LISTE (missions_catalogue.py) et
# la LOGIQUE de matching : liste générée depuis les pages officielles
# NASA A-Z + ESA Mission navigator (TOUTES les missions, demande
# utilisateur « littéralement toutes »).
MISSIONS = MISSIONS_TOUTES

# Jalons spéciaux (mission_event) — détectés dans le titre
JALONS = [
    (r"launch(es|ed|ing)?", "Lancement"),
    (r"lands?|landing|touches down", "Atterrissage"),
    (r"flyby|fly past|gravity assist", "Survol"),
    (r"arrives?|arrival|enters orbit|insertion", "Arrivée / insertion orbitale"),
    (r"end of mission|mission end|decommission", "Fin de mission"),
    (r"final image|last data", "Fin d'opérations"),
    (r"breakthrough|first (ever )?(detection|observation|evidence)", "Première mondiale"),
]

MAX_PAR_CYCLE = 5   # throttle anti-flood


# Retour utilisateur 29/09 (JUICE affiché "Autre") : l'identité Discord
# suit l'AGENCE de la mission (config sub_categories = nasa/spacex/esa/autre).
def _sous_categorie_agence(agence: str | None) -> str:
    """'ESA/JAXA' → 'esa' (priorité au premier acteur connu)."""
    if not agence:
        return "autre"
    for morceau in agence.replace("/", " ").split():
        cle = morceau.strip().lower()
        if cle in ("nasa", "spacex", "esa"):
            return cle
    return "autre"


# ══════════════════════════════════════════════════════════════════
# RSS + rattachement
# ══════════════════════════════════════════════════════════════════

def _texte_rss(brut: str) -> str:
    """Texte brut d'une description RSS (HTML, CDATA, entités)."""
    texte = html.unescape(re.sub(r"<[^>]+>", " ", brut or ""))
    return re.sub(r"\s+", " ", texte).strip()


def _extraire_titres(rss_text: str) -> list[dict]:
    """Titres + GUID + date + IMAGE + DESCRIPTION d'un RSS RSS2/Atom
    (regex robuste, pas de lxml).

    Retour 12/11 (Voyager 1) : la description RSS porte « on Wednesday,
    Nov. 18 will have traveled one light-day… » ; sans elle, le résumeur
    ne voyait que le titre et écrivait « franchit » au présent.

    Image (retour 08/10 : « des photos en lien avec la mission, GRAND
    comme dans les lancements ») : balises `<enclosure url=…>` (RSS) et
    `<media:content url=…>` (Atom/feeds étendus) — présente sur la quasi-
    totalité des posts NASA/ESA. Les URLs sans extension image passent
    quand même (les CDN NASA type images-assets.nasa.gov n'en ont pas) :
    le sondage `_meilleure_image_missions` validera les dimensions réelles.
    """
    items = []
    blocs = re.split(r"<item[\s>]|<entry[\s>]", rss_text)[1:]
    for bloc in blocs[:40]:
        titre = re.search(r"<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", bloc, re.S)
        guid = re.search(r"<guid[^>]*>(.*?)</guid>|<id>(.*?)</id>", bloc, re.S)
        date = re.search(r"<pubDate>(.*?)</pubDate>|<updated>(.*?)</updated>", bloc, re.S)
        description = re.search(
            r"<description[^>]*>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</description>",
            bloc, re.S,
        )
        # Image (constat réel 08/10) : ni enclosure ni media:* dans ces
        # flux — NASA inline ses URLs d'images (assets.science.nasa.gov),
        # ESA les met en `src=` du HTML des descriptions. Ordre : src=
        # HTML d'abord (précis), puis 1ʳᵉ URL .jpg/.png du bloc brut.
        m_src = re.search(
            r"src=[\"']([^\"']+\.(?:jpe?g|png|webp))", bloc, re.I
        )
        m_raw = re.search(
            r"(https?://[^\s<>\"']+\.(?:jpe?g|png|webp))", bloc, re.I
        )
        url_img = (m_src.group(1) if m_src else (m_raw.group(1) if m_raw else ""))
        # 28/10 (preuve sur les flux réels, VM) : le flux NASA a publié
        # « NASA’s Perseverance Views Dust at Neretva Vallis » avec un
        # <guid></guid> VIDE — groupe(1)="" est falsy, l'ancien `or`
        # tombait alors sur group(2)=None et .strip() plantait
        # ('NoneType' object has no attribute 'strip'). Même vice pour un
        # <updated></updated> vide. Fallback : chaîne vide cherchée en
        # dernier, PAS le groupe None d'une alternative non appariée.
        if titre:
            items.append({
                "titre": re.sub(r"\s+", " ", titre.group(1)).strip(),
                "guid": (
                    (guid.group(1) or guid.group(2) or "").strip() or titre.group(1)
                ) if guid else titre.group(1),
                "date": (date.group(1) or date.group(2) or "").strip() if date else "",
                "image": url_img.strip(),
                "description": (
                    _texte_rss(description.group(1)) if description else ""
                ),
            })
    return items


def fetch_news() -> list[dict]:
    """Toutes les news récentes des flux NASA + ESA."""
    news = []
    echecs = 0
    for agence, url in RSS_SOURCES:
        try:
            r = requests.get(url, timeout=30, headers={"User-Agent": "Mozilla/5.0"})
            r.raise_for_status()
            for item in _extraire_titres(r.text):
                item["agence"] = agence
                news.append(item)
        except requests.RequestException as exc:
            logger.error("RSS %s injoignable : %s", agence, exc)
            echecs += 1
    if echecs and not news:
        # TOUS les flux sont en échec (vs 1 flux sur 2 : dégradation acceptable)
        from sentinelle.core import superviseur

        superviseur.noter_execution("missions", "echec")
    return news


def rattacher_mission(titre: str) -> dict | None:
    """La mission suivie concernée par le titre, ou None.

    09/10 (catalogue élargi à ~430 missions) : le matching passe en
    FRONTIÈRES DE MOT. À l'ancienne comparaison sous-chaîne, l'alias
    « iss » collait dans des mots courants (« pho… », « scores »,
    « misses », « Swiss »…) dès que la liste s'est élargie ; le word
    boundary règle ça sans toucher aux alias techniques (« sts-1 »,
    « eo-1 », « pk-4 », « xmm »).
    """
    bas = titre.lower()
    for mission in MISSIONS:
        for alias in mission["alias"]:
            motif = rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])"
            if re.search(motif, bas):
                return mission
    return None


def detecter_jalon(titre: str) -> str | None:
    for pattern, jalon in JALONS:
        if re.search(pattern, titre.lower()):
            return jalon
    return None


# ══════════════════════════════════════════════════════════════════
# Résumé FR via Gemini (service commun du projet, réutilisé)
# ══════════════════════════════════════════════════════════════════

def resumer_fr(titre: str, description: str = "") -> str | None:
    """Résumé FR court d'une news de mission (Gemini, cache). Retourne
    None si indisponible (saturé / pas de clé) → titre original affiché.

    Retour 12/11 (Voyager 1) : le titre seul ne dit pas que le
    franchissement est le 18/11 — le modèle écrivait « franchit » au
    présent. On lui passe l'extrait RSS réel et une consigne explicite
    de conserver la date et le futur.
    """
    contenu = " ".join((description or "").split())
    consigne = (
        "Actualité d'une mission d'exploration spatiale. Résume en français "
        "en 25 mots maximum, ton de rapport de mission. Si l'événement est "
        "annoncé pour une date future, écris au FUTUR et conserve la date "
        "(ex. « le 18 novembre ») : ne le présente jamais comme déjà arrivé."
    )
    texte = f"{contenu}\n\n{consigne}" if contenu else consigne
    try:
        from sentinelle.modules.apod.translation_service import APODTranslationService

        service = APODTranslationService()
        resultat = service.translate_and_summarize(
            title=titre,
            description=texte,
            max_summary_words=25,
        )
        return (resultat.get("summary_fr") or "").strip() or None
    except Exception as exc:  # pas de clé, saturation, JSON cassé…
        logger.warning(
            "Résumé Gemini indisponible (%s) — carte reportée au prochain cycle",
            exc,
        )
        return None


def resumer_blocs_fr(blocs: list[dict], mission: dict) -> list[str | None]:
    """Résume tous les blocs d'une mission en UN seul appel Gemini.

    Retour 17/11 : plusieurs news d'une même mission pouvaient produire
    plusieurs appels et des états mixtes (un bloc résumé, l'autre non).
    Un appel groupé réduit la pression sur le quota et donne une carte
    plus homogène ; en cas d'échec, le cycle reporte la carte (retour
    18/11 : aucune publication en anglais).
    """
    if not blocs:
        return []
    try:
        from sentinelle.modules.apod.translation_service import APODTranslationService

        service = APODTranslationService()
        resumes = service.translate_and_summarize_batch(
            [
                {
                    "titre": bloc.get("titre", ""),
                    "description": bloc.get("description", ""),
                }
                for bloc in blocs
            ],
            max_summary_words=25,
        )
        resultat = [
            (str(valeur).strip() if valeur else None)
            for valeur in resumes[: len(blocs)]
        ]
        resultat.extend([None] * (len(blocs) - len(resultat)))
        return resultat
    except Exception as exc:
        logger.warning(
            "Résumés groupés indisponibles pour %s (%s) — carte reportée",
            mission.get("nom", "mission"),
            exc,
        )
        return [None] * len(blocs)


# ══════════════════════════════════════════════════════════════════
# Grande image (retour 08/10 : « des photos en lien avec la mission »)
# ══════════════════════════════════════════════════════════════════

# Budget calé sur celui du journal (actus) : sondage d'en-têtes HTTP,
# jamais bloquant — la photo est un PLUS, jamais une obligation.
MISSION_SONDAGES_MAX = 3


def _dimensions_image(url: str) -> tuple[int, int] | None:
    """(largeur, hauteur) via en-tête HTTP — copie du helper actus (06/10)
    pour éviter un import croisé modules.actus → modules.missions."""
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
                if buf.tell() >= MAX_OCTETS_SONDAGE_MISSION:
                    break
        image = Image.open(buf)
        largeur, hauteur = image.size
        image.close()
        return (int(largeur), int(hauteur))
    except Exception:
        return None


MAX_OCTETS_SONDAGE_MISSION = 131072
DIM_MIN_GRANDE_PX_MISSION = 700


def _variantes_esa(url: str) -> list[str]:
    """Copie du helper actus (08/10) : variantes de taille d'une URL,
    de la plus GRANDE à l'origine. ESA _card_full (~500) → _pillars
    (1920, prouvé) ; phys.org /tmb/ (90×90 mesuré) → scx2/gfx (1280) →
    /800a/ (800). Les mesures viennent de sondages réels VM 08/10."""
    u = (url or "").strip()
    if not u:
        return []
    if "esa.int" in u and "_card_full" in u:
        gauche, droite = u.rsplit("_card_full", 1)
        ens = ".jpg" if droite.lower().startswith(".jpg") else ".png"
        return [gauche + "_pillars" + ens, u]
    if "/tmb/" in u and "." in u.rsplit("/", 1)[-1]:
        racine, ext = u.rsplit(".", 1)
        gfx = racine.replace("/csz/news/tmb/", "/gfx/news/") + "." + ext
        gfx = gfx.replace("scx1.b-cdn.net", "scx2.b-cdn.net").replace(
            "scx3.b-cdn.net", "scx2.b-cdn.net"
        )
        huit = racine.replace("/csz/news/tmb/", "/csz/news/800a/") + "." + ext
        return [gfx, huit, u]
    return [u]


def _meilleure_image_missions(candidats: list[str]) -> str:
    """La plus GRANDE image des news de la mission (surface), sondage
    limité (MISSION_SONDAGES_MAX), repli 1ʳᵉ URL candidate.
    08/10-bis : les URL ESA proposent d'abord leur variante _pillars.
    """
    urls: list[str] = []
    for u in candidats:
        for variante in _variantes_esa((u or "").strip()):
            if variante and variante not in urls:
                urls.append(variante)
        if len(urls) >= MISSION_SONDAGES_MAX + 1:
            break
    if not urls:
        return ""
    premiere = urls[0]
    meilleure, surface_max = "", 0
    for url in urls[: MISSION_SONDAGES_MAX + 1]:
        dims = _dimensions_image(url)
        if dims is None:
            continue
        surface = dims[0] * dims[1]
        if surface > surface_max:
            meilleure, surface_max = url, surface
        if dims[0] >= DIM_MIN_GRANDE_PX_MISSION:
            break  # déjà « grosse comme #lancements » : budget épargné
    return meilleure or premiere


def construire_embed(news: dict, mission: dict, jalon: str | None, resume: str | None, image_url: str | None = None) -> dict:
    """Carte privée d'une actualité de mission.

    Le cycle n'envoie plus jamais de carte sans résumé FR : la présence
    d'un extrait anglais n'est qu'un garde-fou de rendu (réparation ou
    appel direct), pas un mode de publication (retour 18/11).
    """
    extrait = extraire_extrait(news.get("description", ""), news.get("titre", ""))
    if resume:
        what_is_new = resume
    elif extrait:
        what_is_new = f"{EXTRAIT_PREFIX} {extrait}"
    else:
        what_is_new = news["titre"]
    url = lien_source(news.get("guid"))
    contexte = f"Source : {news['agence']}"
    if url:
        contexte += f" — [consulter l'article]({url})"
    elif resume:
        contexte += f" — {news['titre']}"
    narrative = (
        "Résumé produit automatiquement à partir du communiqué source ; "
        "le lien permet de vérifier les nuances."
        if resume else None
    )
    if not resume:
        if extrait:
            narrative = (
                "Résumé français indisponible pour l'instant — voici "
                "l'extrait du communiqué source."
            )
        elif url:
            narrative = (
                "Résumé français indisponible pour l'instant — le lien du "
                "communiqué source est ci-dessous."
            )
        else:
            narrative = "Résumé français indisponible pour l'instant."
    builder = mission_embed(
        mission_name=mission["nom"],
        agency=mission["agence"],
        what_is_new=what_is_new,
        mission_event=jalon,
        mission_context=contexte_mission(mission["nom"]),
        context=contexte,
        narrative=narrative,
        subcategory=_sous_categorie_agence(mission.get("agence")),
        signal_level="📶📶",
        ref_id=generer_reference_unique("missions"),
        image_url=image_url or None,
    )
    return builder.to_dict()


def _resume_riche(item: dict, mission: dict, resume: str | None) -> str:
    """Texte d'une news dans l'embed groupé : résumé FR sinon extrait RSS.

    Retour 30/09 : un None dans l'ancien gabarit aurait produit « None
    (NASA : …) » ; le repli est désormais explicitement l'extrait source.
    """
    if resume:
        return f"{resume} ({item['agence']} : « {item['titre']} »)"
    extrait = extraire_extrait(item.get("description", ""), item.get("titre", ""))
    if extrait:
        return (
            f"{EXTRAIT_PREFIX} {extrait} "
            f"({item['agence']} : « {item['titre']} »)"
        )
    return f"{item['agence']} : « {item['titre']} »"


def construire_embed_groupe(mission: dict, blocs: list[dict], image_url: str | None = None) -> dict:
    """UN SEUL embed par MISSION quand plusieurs news la concernent dans le
    même cycle (retour 30/09 : 3 news BepiColombo = 3 messages d'affilée,
    même réf → flood). Tout est regroupé en liste numérotée, une réf unique.

    blocs : [{"titre": str, "agence": str, "jalon": str|None, "resume": str|None,
              "description": str, "guid": str}]
    """
    lignes = []
    for i, b in enumerate(blocs, start=1):
        texte = _resume_riche(
            {
                "titre": b["titre"],
                "agence": b["agence"],
                "description": b.get("description", ""),
            },
            mission, b["resume"],
        )
        prefixe = f"{b['jalon']} — " if b.get("jalon") else ""
        lignes.append(f"**{i}.** {prefixe}{texte}")
    nouveaute = "\n".join(lignes)
    if len(blocs) > 1:
        nouveaute += f"\n\n*{len(blocs)} publications dans le même cycle — regroupées pour épargner le salon.*"

    liens = []
    for b in blocs:
        url = lien_source(b.get("guid"))
        if url:
            liens.append(f"[{b['agence']}]({url})")
    contexte = (
        f"Sources : {', '.join(sorted({b['agence'] for b in blocs}))} — "
        f"{len(blocs)} publication(s)"
    )
    if liens:
        contexte += "\n" + " · ".join(liens[:4])

    builder = mission_embed(
        mission_name=mission["nom"],
        agency=mission["agence"],
        what_is_new=nouveaute,
        mission_event=(
            " / ".join(sorted({b["jalon"] for b in blocs if b.get("jalon")}))
            or None
        ),
        mission_context=contexte_mission(mission["nom"]),
        context=contexte,
        narrative=(
            "Résumé français indisponible pour au moins une publication — "
            "les informations de la source restent ci-dessous."
            if any(not b.get("resume") for b in blocs) else
            "Résumés produits automatiquement à partir des communiqués "
            "sources ; les liens permettent de vérifier les nuances."
        ),
        subcategory=_sous_categorie_agence(mission.get("agence")),
        signal_level="📶📶",
        ref_id=generer_reference_unique("missions"),
        image_url=image_url or None,
    )
    return builder.to_dict()


# Empreinte de dédoublonnage inter-sources (retour 30/09 : la même news
# JUICE/BepiColombo est arrivée par DEUX flux différents — NASA et ESA —
# avec des guid ≠ → 2 events, 2 messages, 2 lignes au récap 00h00).
# Deux titres identiques (espaces/casse normalisés) = une seule news.
def _empreinte_titre(titre: str) -> str:
    # 20/11 : les flux NASA laissent passer des entités HTML (&#8217;)
    # dans les titres. Sans décodage, « NASA&#8217;s … » et « NASA’s … »
    # sont deux empreintes différentes alors que c'est le même titre.
    texte = html.unescape(titre or "").replace("’", "'")
    return " ".join(texte.lower().split())


# Retour 20/11 (forages Curiosity) : NASA a republié le MÊME collage sous
# deux URL et deux titres différents — « A Collage Showing 49 Drill Holes… »
# (event 860, 17/11) puis « NASA's Curiosity Mars Rover Collects Samples »
# (event 916, 20/11). Les GUID étant différents, l'anti-doublon par GUID
# laissait passer la seconde carte. On garde donc aussi une empreinte des
# actualités annoncées (titre + description) pendant 30 jours.
MISSIONS_ANTI_DOUBLON_JOURS = 30
MISSIONS_ANTI_DOUBLON_JACCARD = 0.55
MISSIONS_ANTI_DOUBLON_MAX = 400
MISSIONS_ANTI_DOUBLON_BACKFILL_EVENTS = 80

MOTS_VIDES_ANTI_DOUBLON = {
    "a", "an", "and", "are", "as", "at", "be", "been", "by", "de",
    "des", "du", "en", "et", "for", "from", "has", "have", "in", "is",
    "it", "its", "la", "le", "les", "made", "new", "of", "on", "or",
    "s", "show", "showing", "shows", "that", "the", "these", "this",
    "those", "to", "was", "were", "with",
}


def _mots_empreinte(texte: str) -> set[str]:
    """Mots significatifs d'un titre/description, pour comparer deux news."""
    texte = html.unescape(texte or "").replace("’", "'")
    texte = re.sub(r"[^a-z0-9]+", " ", texte.lower())
    return {
        mot for mot in texte.split()
        if len(mot) > 2 and mot not in MOTS_VIDES_ANTI_DOUBLON
    }


def _similarite_mots(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _etat_annonces() -> list[dict]:
    """Actualités déjà annoncées (titre + contenu) pour l'anti-doublon."""
    etat = db.charger_state("missions") or {}
    annonces = etat.get("donnees_etat", {}).get("annonces", [])
    annonces = [a for a in annonces if isinstance(a, dict)]
    if annonces:
        return annonces

    # Premier passage après le correctif du 20/11 : l'état prod ne contient
    # que les GUIDs. On amorce avec les cartes déjà en BDD, sinon la première
    # republication NASA passerait encore avant que la moindre nouvelle
    # signature ne soit enregistrée.
    try:
        evenements = db.get_events_recents(
            "missions", limite=MISSIONS_ANTI_DOUBLON_BACKFILL_EVENTS
        )
    except Exception as exc:
        logger.warning("Missions : amorçage anti-doublon impossible (%s)", exc)
        return []

    limite = datetime.now(timezone.utc) - timedelta(days=MISSIONS_ANTI_DOUBLON_JOURS)
    amorces: list[dict] = []
    for event in evenements:
        date = _date_annonce({"date": event.get("date_creation")})
        if date is None or date < limite:
            continue
        donnees = event.get("donnees_brutes") or {}
        if not isinstance(donnees, dict):
            continue
        nom = str(donnees.get("mission") or "").strip()
        for bloc in donnees.get("blocs") or []:
            if not isinstance(bloc, dict):
                continue
            mission = {"nom": nom} if nom else rattacher_mission(
                str(bloc.get("titre") or "")
            )
            if not mission:
                continue
            amorces.append(_signature_annonce(bloc, mission, date=date))
    if amorces:
        logger.info(
            "Missions : amorçage anti-doublon avec %d actualité(s) récente(s)",
            len(amorces),
        )
    return amorces[-MISSIONS_ANTI_DOUBLON_MAX:]


def _date_annonce(annonce: dict) -> datetime | None:
    brut = str(annonce.get("date") or "")
    if not brut:
        return None
    try:
        date = datetime.fromisoformat(brut.replace("Z", "+00:00"))
    except ValueError:
        return None
    if date.tzinfo is None:
        date = date.replace(tzinfo=timezone.utc)
    return date


def _deja_annonce(item: dict, mission: dict, annonces: list[dict]) -> str | None:
    """Pourquoi cette news a déjà été annoncée, ou None.

    Deux garde-fous complémentaires, bornés à la même mission et à 30 j :
      - titre identique (le même article republié sous un autre GUID) ;
      - contenu très proche (NASA change le titre et l'URL d'une même
        publication photo, comme le collage des 49 forages de Curiosity).
    Les APOD sont exclus de la comparaison de contenu : leurs titres
    partagent le même gabarit quotidien et ne sont pas des doublons.
    """
    titre = _empreinte_titre(item.get("titre", ""))
    mots = _mots_empreinte(
        f"{item.get('titre', '')} {item.get('description', '')}"
    )
    limite = datetime.now(timezone.utc) - timedelta(days=MISSIONS_ANTI_DOUBLON_JOURS)
    est_apod = titre.startswith("apod")
    for annonce in reversed(annonces):
        if str(annonce.get("mission") or "") != mission["nom"]:
            continue
        date = _date_annonce(annonce)
        if date is None or date < limite:
            continue
        if str(annonce.get("titre") or "") == titre:
            return "titre identique"
        if est_apod:
            continue
        mots_annonce = set(annonce.get("mots") or [])
        if _similarite_mots(mots, mots_annonce) >= MISSIONS_ANTI_DOUBLON_JACCARD:
            return "contenu très proche"
    return None


def _signature_annonce(
    item: dict, mission: dict, date: datetime | None = None
) -> dict:
    """Empreinte compacte d'une news réellement envoyée."""
    return {
        "titre": _empreinte_titre(item.get("titre", "")),
        "mots": sorted(_mots_empreinte(
            f"{item.get('titre', '')} {item.get('description', '')}"
        )),
        "mission": mission["nom"],
        "date": (date or datetime.now(timezone.utc)).isoformat(),
    }


def _etat_vus() -> set:
    etat = db.charger_state("missions") or {}
    return set(etat.get("donnees_etat", {}).get("guids", []))


def _sauver_vus(vus: set, annonces: list[dict] | None = None) -> None:
    db.sauvegarder_state(
        module="missions",
        dernier_id_traite=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M"),
        donnees_etat={
            "guids": sorted(vus)[-500:],
            "annonces": (annonces or [])[-MISSIONS_ANTI_DOUBLON_MAX:],
        },
    )


#: Une carte mission reste réparable pendant 24 h après sa publication.
MISSION_RATTRAPAGE_MAX_AGE_H = 24
#: On ne rescanne que les derniers événements missions. Marge large :
#: une news marquée `a_republier` doit rester retrouvable même après
#: plusieurs jours de quota Gemini épuisé (18/11).
MISSION_RATTRAPAGE_MAX_EVENTS = 50
#: Un passage par cycle (3 h) pendant ~24 h : le temps qu'un quota
#: Gemini quotidien se réinitialise. `MISSION_RATTRAPAGE_MAX_AGE_H` borne
#: déjà l'âge de la carte, inutile de s'arrêter plus tôt (18/11 : une
#: carte anglaise de 00h12 doit être réparée au retour de la traduction).
MISSION_RATTRAPAGE_MAX_TENTATIVES = 8


def _mission_par_nom(nom: str | None) -> dict | None:
    """Retrouve une mission du catalogue par son nom exact (insensible casse)."""
    cle = " ".join(str(nom or "").lower().split())
    if not cle:
        return None
    for mission in MISSIONS:
        if " ".join(str(mission.get("nom", "")).lower().split()) == cle:
            return mission
    return None


def _event_recent(event: dict, heures: int = MISSION_RATTRAPAGE_MAX_AGE_H) -> bool:
    """Vrai si l'événement a été créé il y a moins de `heures`."""
    brut = str(event.get("date_creation") or event.get("date_maj") or "")
    if not brut:
        return False
    try:
        date = datetime.fromisoformat(brut.replace("Z", "+00:00"))
    except ValueError:
        return False
    if date.tzinfo is None:
        date = date.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - date <= timedelta(hours=heures)


def _retirer_cartes_mission(messages: list[dict]) -> bool:
    """Supprime les cartes d'un event (privée + miroir public) et leurs traces.

    Retour 18/11 : une carte anglaise déjà publiée ne doit pas rester en
    ligne. Depuis G02-B3, `delete_embed` ne traite un 404 comme un succès
    que si l'absence du message est PROUVÉE : un message publié par un
    webhook remplacé (rotation) répond 404 sans avoir disparu — sa trace
    est alors conservée et le retrait est rejoué au cycle suivant, sans
    double suppression. Retourne True seulement quand plus aucun message
    de l'event ne reste en ligne.
    """
    import asyncio

    tout_retire = True
    for ligne in messages:
        message_id = str(ligne.get("message_id_discord") or "").strip()
        if not message_id:
            continue
        webhook = str(ligne.get("webhook_utilise") or "")
        override = None
        if webhook.startswith("public:"):
            salon = webhook.split(":", 1)[-1]
            override = config.get_webhook_public(salon)
            if not override:
                logger.warning(
                    "Rattrapage missions : webhook public '%s' absent — "
                    "miroir %s non retiré",
                    salon, message_id,
                )
                tout_retire = False
                continue
        try:
            retire = asyncio.run(
                discord_sender.delete_embed(
                    "missions", message_id, webhook_url_override=override
                )
            )
        except Exception as exc:
            logger.warning(
                "Rattrapage missions : retrait du message %s impossible (%s)",
                message_id, exc,
            )
            retire = False
        if retire:
            db.supprimer_message_discord(message_id)
        else:
            tout_retire = False
    return tout_retire


def retenter_resumes_manquants() -> int:
    """Retire les cartes anglaises et republie la news en français.

    Retour 18/11 (carte Chandra de 00h12) : on n'édite plus une carte
    dégradée en place. Toute carte dont un bloc n'a pas de résumé FR est
    d'abord SUPPRIMÉE (privé + miroir public), puis marquée
    `a_republier` ; le cycle qui obtient enfin toutes les traductions
    reposte la carte complète, sans jamais réapparaître en anglais. Les
    retraits en échec sont rejoués au cycle suivant, de façon idempotente.

    Les erreurs de lecture BDD et de retry sont absorbées par l'appelant :
    un échec de rattrapage ne doit pas bloquer le cycle.
    """
    import asyncio

    republiees = 0
    try:
        evenements = db.get_events_recents(
            "missions", limite=MISSION_RATTRAPAGE_MAX_EVENTS
        )
    except Exception as exc:
        logger.warning("Rattrapage missions : lecture BDD impossible (%s)", exc)
        return 0

    for event in evenements:
        donnees = event.get("donnees_brutes") or {}
        blocs = [b for b in (donnees.get("blocs") or []) if isinstance(b, dict)]
        if not blocs:
            continue

        a_republier = bool(donnees.get("a_republier"))
        manquants = any(
            not str(b.get("resume") or "").strip() for b in blocs
        )
        if not manquants and not a_republier:
            continue
        meta = donnees.get("resume_retry") or {}
        tentatives = int(meta.get("tentatives") or 0)

        mission = _mission_par_nom(donnees.get("mission"))
        if not mission:
            mission = rattacher_mission(str(blocs[0].get("titre") or ""))
        if not mission:
            continue

        # On ne touche pas aux cartes anciennes (hors fenêtre de 24 h),
        # sauf si elles sont DÉJÀ marquées à republier.
        if not a_republier and not _event_recent(event):
            continue

        # 1) La carte anglaise disparaît d'abord : privé ET miroir public.
        #    Tant qu'un retrait échoue, on réessaie au cycle suivant — on
        #    ne republie jamais par-dessus une carte encore en ligne.
        messages = db.get_messages_par_event(event["id"])
        if messages:
            if not a_republier:
                donnees["a_republier"] = True
                db.maj_event(event["id"], donnees_brutes=donnees)
                a_republier = True
            if not _retirer_cartes_mission(messages):
                logger.warning(
                    "Rattrapage missions : retrait incomplet pour l'event %s "
                    "— nouvelle tentative au prochain cycle",
                    event["id"],
                )
                continue

        # 2) Plus rien en ligne : on peut retenter la traduction.
        if tentatives >= MISSION_RATTRAPAGE_MAX_TENTATIVES:
            continue
        if not a_republier:
            # Carte sans résumé complète mais sans trace de message :
            # état incohérent, on la marque à republier plutôt que d'éditer.
            donnees["a_republier"] = True
            a_republier = True

        if manquants:
            if len(blocs) == 1:
                nouveaux = [
                    resumer_fr(
                        blocs[0].get("titre", ""),
                        blocs[0].get("description", ""),
                    )
                ]
            else:
                nouveaux = resumer_blocs_fr(blocs, mission)

            fusion = []
            for bloc, nouveau in zip(blocs, nouveaux):
                copie = dict(bloc)
                if not copie.get("resume") and nouveau:
                    copie["resume"] = nouveau
                fusion.append(copie)
        else:
            fusion = [dict(b) for b in blocs]

        if not all(str(b.get("resume") or "").strip() for b in fusion):
            meta.update({
                "tentatives": tentatives + 1,
                "derniere": datetime.now(timezone.utc).isoformat(),
            })
            donnees["resume_retry"] = meta
            donnees["a_republier"] = True
            db.maj_event(event["id"], donnees_brutes=donnees)
            logger.info(
                "Rattrapage missions : traduction encore indisponible pour "
                "l'event %s — news en attente de republication",
                event["id"],
            )
            continue

        image_url = donnees.get("image") or None
        if len(fusion) == 1:
            payload = construire_embed(
                {
                    "titre": fusion[0].get("titre", ""),
                    "agence": fusion[0].get("agence", ""),
                    "guid": fusion[0].get("guid", ""),
                    "description": fusion[0].get("description", ""),
                },
                mission,
                fusion[0].get("jalon"),
                fusion[0].get("resume"),
                image_url=image_url,
            )
        else:
            payload = construire_embed_groupe(
                mission, fusion, image_url=image_url
            )

        message_id = asyncio.run(
            discord_sender.send_embed(
                "missions",
                payload,
                subcategory=_sous_categorie_agence(mission.get("agence")),
            )
        )
        if not message_id:
            meta.update({
                "tentatives": tentatives + 1,
                "derniere": datetime.now(timezone.utc).isoformat(),
            })
            donnees["resume_retry"] = meta
            donnees["a_republier"] = True
            db.maj_event(event["id"], donnees_brutes=donnees)
            logger.warning(
                "Rattrapage missions : republication impossible pour l'event "
                "%s — nouvelle tentative au prochain cycle",
                event["id"],
            )
            continue

        db.enregistrer_message_discord(event["id"], "news", message_id, "missions")
        donnees["blocs"] = fusion
        donnees.pop("a_republier", None)
        donnees["resume_retry"] = {
            "tentatives": tentatives + 1,
            "republie_le": datetime.now(timezone.utc).isoformat(),
        }
        db.maj_event(event["id"], donnees_brutes=donnees)
        republiees += 1
        logger.info(
            "Rattrapage missions : event %s republié en français "
            "(nouveau message %s)",
            event["id"], message_id,
        )

    return republiees


def run_missions(dry_run: bool = False) -> int:
    """News RSS → rattachement → regroupement par mission → résumés FR →
    UN message par mission (réf unique par message, même pour une seule
    news). Retourne le nombre de news traitées."""
    rattrapages = 0
    if not dry_run:
        try:
            rattrapages = retenter_resumes_manquants()
        except Exception as exc:
            # Le rattrapage est un bonus : une erreur d'édition ou de
            # configuration publique ne doit jamais bloquer les news du jour.
            logger.warning("Rattrapage missions ignoré ce cycle (%s)", exc)

    news = fetch_news()
    vus = _etat_vus()
    annonces = _etat_annonces()
    actions = 0
    cartes = 0
    blocs_total = 0
    replis_rss = 0
    groupes_mixtes = 0
    liens_manquants = 0
    images_manquantes = 0
    cartes_reportees = 0
    blocs_reportes = 0

    # ── 1. Collecte des news pertinentes, regroupées par mission ──
    groupes: dict[str, dict] = {}
    ordre_missions: list[str] = []
    # empreinte → guids des doublons écartés (marqués « vus » seulement si
    # l'original part avec succès, pour préserver le retry en cas d'échec).
    doublons: dict[str, list[str]] = {}
    for item in news:
        if item["guid"] in vus:
            continue
        empreinte = _empreinte_titre(item["titre"])
        if empreinte in doublons or any(
            _empreinte_titre(b["titre"]) == empreinte
            for g in groupes.values() for b in g["blocs"]
        ):
            doublons.setdefault(empreinte, []).append(item["guid"])
            logger.info(
                "News en double inter-sources ignorée : %s", item["titre"][:60]
            )
            continue
        mission = rattacher_mission(item["titre"])
        if not mission:
            continue  # hors missions suivies → le 4.4 Actus les prend
        raison_doublon = _deja_annonce(item, mission, annonces)
        if raison_doublon:
            # Cette news a déjà été annoncée (même titre ou même contenu
            # sous une autre URL). On marque son GUID pour ne pas la
            # réévaluer à chaque cycle, sans rien poster.
            vus.add(item["guid"])
            logger.info(
                "News déjà annoncée (%s) — ignorée : %s",
                raison_doublon, item["titre"][:60],
            )
            continue
        cle = mission["nom"]
        if cle not in groupes:
            groupes[cle] = {"mission": mission, "blocs": []}
            ordre_missions.append(cle)
        groupes[cle]["blocs"].append({
            "titre": item["titre"],
            "agence": item["agence"],
            "guid": item["guid"],
            "jalon": detecter_jalon(item["titre"]),
            "description": item.get("description", ""),
        })

    if not ordre_missions:
        # Un doublon reconnu est ajouté à `vus` pour ne pas être réévalué
        # à chaque cycle : il faut donc persister cet état même quand
        # aucune carte n'est envoyée (20/11).
        if not dry_run and vus:
            _sauver_vus(vus, annonces)
        return 0

    import asyncio

    # ── 2. Un embed par mission (throttle : 5 embeds max par cycle) ──
    for cle in ordre_missions[:MAX_PAR_CYCLE]:
        groupe = groupes[cle]
        mission = groupe["mission"]
        blocs = groupe["blocs"]

        if dry_run:
            for b in blocs:
                logger.info(
                    "[DRY-RUN] Mission %s — %s — %s",
                    mission["nom"], b["jalon"] or "news", b["titre"][:60],
                )
            actions += len(blocs)
            continue

        blocs_total += len(blocs)
        nb_replis = sum(
            1 for b in blocs if not str(b.get("resume") or "").strip()
        )
        replis_rss += nb_replis
        if 0 < nb_replis < len(blocs):
            groupes_mixtes += 1
        if not any(lien_source(b.get("guid")) for b in blocs):
            liens_manquants += 1

        # Résumés FR (Gemini) : un appel pour une news seule, un appel
        # GROUPÉ quand plusieurs actualités concernent la même mission.
        if len(blocs) == 1:
            blocs[0]["resume"] = resumer_fr(
                blocs[0]["titre"], blocs[0].get("description", "")
            )
        else:
            resumes = resumer_blocs_fr(blocs, mission)
            for bloc, resume in zip(blocs, resumes):
                bloc["resume"] = resume

        # Retour 18/11 (carte Chandra de 00h12) : plus AUCUNE carte en
        # anglais. Sans traduction FR complète, on ne crée ni event ni
        # message : les GUID restent non marqués et le flux RSS les
        # représente au cycle suivant (toutes les 3 h), jusqu'à ce que
        # Gemini réponde.
        if any(not str(b.get("resume") or "").strip() for b in blocs):
            cartes_reportees += 1
            blocs_reportes += len(blocs)
            logger.info(
                "Mission %s : traduction FR indisponible (%d news) — "
                "carte reportée au prochain cycle, rien n'est envoyé",
                mission["nom"], len(blocs),
            )
            continue

        # ── Grande image (retour 08/10) : la photo de la news (enclosure
        # RSS / media:content) — la plus GRANDE si plusieurs candidats.
        # La clé guid → item est reconstruite via l'empreinte du titre :
        # les items d'une même mission vivent dans 'news' (fetch initial).
        images: list[str] = [
            item.get("image", "") for item in news
            if item.get("image") and any(item["titre"] == b["titre"] for b in blocs)
        ]
        image_url = _meilleure_image_missions(images) or None
        if not image_url:
            images_manquantes += 1

        if len(blocs) == 1:
            payload = construire_embed(
                {"titre": blocs[0]["titre"], "agence": blocs[0]["agence"], "guid": blocs[0]["guid"], "description": blocs[0].get("description", "")},
                mission, blocs[0]["jalon"], blocs[0]["resume"], image_url=image_url,
            )
        else:
            payload = construire_embed_groupe(mission, blocs, image_url=image_url)

        message_id = asyncio.run(
            discord_sender.send_embed(
                "missions", payload,
                subcategory=_sous_categorie_agence(mission.get("agence")),
            )
        )
        if message_id:
            premier = blocs[0]
            # Les doublons inter-sources écartés suivent le sort de leur
            # original : succès → marqués vus (pas de repost au prochain
            # cycle) ; échec → jamais marqués (l'original retentera).
            for b in blocs:
                vus.update(doublons.get(_empreinte_titre(b["titre"]), []))
            event_id = db.creer_event(
                categorie="missions",
                titre=(
                    f"{mission['nom']} — {premier['jalon'] or 'Actualité'}"
                    if len(blocs) == 1
                    else f"{mission['nom']} — {len(blocs)} actualité(s)"
                ),
                sous_categorie="autre",
                description=" | ".join(b["titre"] for b in blocs)[:500],
                date_evenement=None,
                statut="termine",
                # Retour 12/11 (Endeavour) : l'image réelle du communiqué
                # doit survivre en BDD — sinon la carte publique retombait
                # sur le repli « missions » (un rover martien pour une
                # navette, constaté sur la carte publique).
                donnees_brutes={
                    "blocs": blocs,
                    "mission": mission["nom"],
                    "image": image_url or "",
                },
                source="rss",
                external_id=premier["guid"][:180],
            )
            db.enregistrer_message_discord(event_id, "news", message_id, "missions")
            for b in blocs:
                vus.add(b["guid"])
                annonces.append(_signature_annonce(b, mission))
            actions += len(blocs)
            cartes += 1
            logger.info(
                "Mission %s : %d news annoncée(s) en un message",
                mission["nom"], len(blocs),
            )
        # En cas d'échec : guids NON marqués → retry au prochain cycle

    # ── 3. Missions au-delà du throttle → report discret (non perdues) ──
    if ordre_missions[MAX_PAR_CYCLE:]:
        from sentinelle.core.journal_silencieux import noter_mouvement_discret

        for cle in ordre_missions[MAX_PAR_CYCLE:]:
            for b in groupes[cle]["blocs"]:
                noter_mouvement_discret(
                    "missions",
                    f"News {cle} reportée au prochain cycle (throttle) — {b['titre'][:60]}",
                    "missions",
                )

    if not dry_run and vus:
        _sauver_vus(vus, annonces)
    # Journal silencieux : les news throttlées (non perdues, reportées)
    from sentinelle.core.journal_silencieux import flush

    flush("missions", dry_run=dry_run)
    logger.info(
        "Missions — bilan cycle : %d carte(s), %d bloc(s), %d repli(s) RSS, "
        "%d groupe(s) mixte(s), %d lien(s) manquant(s), %d image(s) sans "
        "photo, %d republication(s) de rattrapage, %d carte(s) reportée(s) "
        "faute de traduction FR (%d news)",
        cartes, blocs_total, replis_rss, groupes_mixtes,
        liens_manquants, images_manquantes, rattrapages,
        cartes_reportees, blocs_reportes,
    )
    return actions
