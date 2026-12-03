"""
🎨 RADAR CELESTE — direction artistique du serveur public (10/11/2026)

Le serveur privé garde ses gabarits « rapport de mission ». Depuis le
12/11, les cartes temps réel publiques reprennent cette grammaire
(auteur de sous-catégorie, titre en majuscules, barre + bandeau SIGNAL,
champs à emojis) SANS le narratif d'accroche : le public veut des cartes
sobres, pas une copie du privé. Le digest et l'anecdote gardent leur
identité éditoriale. Les visuels sont réutilisés depuis les payloads déjà
en base (aucune requête externe supplémentaire).

Ce module ne construit QUE des dictionnaires d'embed Discord : il ne connaît
ni les modules ni la BDD, ce qui permet de le réutiliser pour le temps réel,
le digest du dimanche et les anecdotes.
"""

from __future__ import annotations

import random
import re

from sentinelle.core.avatars import avatar_manager
from sentinelle.core.config import config

PUBLIC_NAME = "RADAR CELESTE"
PUBLIC_TAGLINE = "Le ciel, en direct."
#: Avatar de marque : le télescope de « Ciel du jour ». Les avatars de
#: catégorie restent utilisés dans l'author de chaque carte.
PUBLIC_AVATAR = avatar_manager.get_avatar_url("ciel_du_jour") or ""

#: Grammaire visuelle reprise du privé (`core/embed_builder.py`) : une
#: barre, un bandeau SIGNAL, une barre. Le public n'a PAS le narratif du
#: privé — retour 12/11 : « sans le texte inutile au début ».
BAR = "━━━━━━━━━━━━━━━━━━━━━━━━━"
BANDEAU_PREFIXE = "📡 SIGNAL DÉTECTÉ"
BANDEAU_IMMINENT = "🚨 SIGNAL IMMINENT"

#: Libellé et niveau du bandeau par catégorie (mêmes valeurs que les
#: factories privées, pour que les deux serveurs se ressemblent).
SIGNAL_LABELS = {
    "lancements": "LANCEMENT",
    "eclipses": "ÉCLIPSE",
    "meteores": "MÉTÉORES",
    "cometes": "COMÈTE",
    "missions": "MISSION",
    "apod": "IMAGE DU JOUR",
    "exoplanetes": "EXOPLANÈTE",
    "cosmos_violent": "COSMOS VIOLENT",
    "aurores": "AURORES",
    "geocroiseurs": "GÉOCROISEUR",
    "transits": "TRANSIT",
    "recap": "RÉCAP",
    "anecdotes": "HISTOIRE",
}
SIGNAL_LEVELS = {
    "lancements": "📶📶📶",
    "eclipses": "📶📶",
    "meteores": "📶📶📶",
    "cometes": "📶",
    "missions": "📶📶",
    "apod": "📶📶📶",
    "exoplanetes": "📶📶",
    "cosmos_violent": "📶📶",
    "aurores": "📶📶📶",
    "geocroiseurs": "📶📶",
    "transits": "📶📶",
    "recap": "📶📶📶",
    "anecdotes": "📶📶",
}

#: En-tête de section (author de l'embed). Le nom du webhook, lui, est
#: toujours « RADAR CELESTE » : le lecteur voit la marque, puis le rendez-vous.
AUTHOR_LABELS = {
    "lancements": "🚀 CARNET DE VOL",
    "eclipses": "🌑 RENDEZ-VOUS CÉLESTE",
    "meteores": "🌠 LA NUIT DES ÉTOILES",
    "cometes": "☄️ VISITEURS DE GLACE",
    "missions": "🛰️ CARNET DE MISSION",
    "apod": "🖼️ IMAGE DU JOUR",
    "exoplanetes": "🌍 MONDES LOINTAINS",
    "cosmos_violent": "💥 FRONTIÈRE DU COSMOS",
    "aurores": "🌌 LUMIÈRES DU CIEL",
    "geocroiseurs": "🪨 VEILLE PLANÉTAIRE",
    "transits": "🔭 ALIGNEMENT RARE",
    "recap": "📅 LE JOURNAL DU CIEL",
    "anecdotes": "📖 HISTOIRE DU CIEL",
}

#: Titres de sections du digest hebdomadaire.
SECTION_LABELS = {
    "lancements": "🚀 LANCEMENTS",
    "eclipses": "🌑 ÉCLIPSES",
    "aurores": "🌌 AURORES",
    "meteores": "🌠 MÉTÉORES",
    "cometes": "☄️ COMÈTES",
    "geocroiseurs": "🪨 GÉOCROISEURS",
    "exoplanetes": "🌍 EXOPLANÈTES",
    "cosmos_violent": "💥 COSMOS VIOLENT",
    "missions": "🛰️ MISSIONS",
    "transits": "🔭 TRANSITS",
    "autres": "📡 AUTRES SIGNAUX",
}

#: Palette publique : plus lumineuse que les couleurs du privé (certaines
#: sous-catégories, comme SpaceX en noir, disparaîtraient sur Discord).
PALETTE = {
    "lancements": 0xFF7A45,
    "eclipses": 0xF5C451,
    "meteores": 0xA78BFA,
    "cometes": 0x38BDF8,
    "missions": 0x818CF8,
    "apod": 0x9B8CFF,
    "exoplanetes": 0x60A5FA,
    "cosmos_violent": 0xE879F9,
    "aurores": 0x22D3A7,
    "geocroiseurs": 0xFB7185,
    "transits": 0xFBBF24,
    "recap": 0x7C5CFF,
    "anecdotes": 0xC084FC,
}

#: Couleurs publiques des LANCEMENTS, par sous-catégorie du privé
#: (`config.yaml` → categories.lancements.sub_categories). Le privé utilise
#: SpaceX noir, ESA bleu foncé, Roscosmos violet, NASA bleu clair, Blue
#: Origin orange, Asie marron, Ariane orange, autre gris. On reprend ces
#: familles en les ÉCLAIRCISSANT : un noir SpaceX disparaîtrait sur le fond
#: sombre de Discord. Retour 13/11 : le public n'avait qu'un orange
#: générique et ne distinguait plus les opérateurs.
COULEURS_LANCEMENTS_PUBLIQUES = {
    "spacex": 0xD1D5DB,       # noir privé → gris clair lisible
    "esa": 0x4C8DFF,
    "roscosmos": 0xB388FF,
    "nasa": 0x5DA9E9,
    "blue_origin": 0xFF9D3D,
    "asie": 0xC58A5A,
    "ariane": 0xFF7A45,
    "autre": 0x94A3B8,
}

#: Photos de repli par catégorie — de VRAIES images NASA (domaine public),
#: servies par le CDN `images-assets.nasa.gov`. Aucun appel API au runtime :
#: Discord va chercher l'image, exactement comme pour une photo LL2. Plusieurs
#: photos par catégorie, tirées au sort à chaque carte ; le tirage évite de
#: réutiliser la photo précédente de la même catégorie.
PHOTOS_CATEGORIES: dict[str, tuple[str, ...]] = {
    "lancements": (
        "https://images-assets.nasa.gov/image/KSC-20240525-PH-RKL01_0001/"
        "KSC-20240525-PH-RKL01_0001~orig.jpg",
        "https://images-assets.nasa.gov/image/"
        "SLS_MAF_20260401_ArtemisIILaunch_05/"
        "SLS_MAF_20260401_ArtemisIILaunch_05~large.jpg",
    ),
    "eclipses": (
        "https://images-assets.nasa.gov/image/AFRC2017-0233-009/"
        "AFRC2017-0233-009~large.jpg",
        "https://images-assets.nasa.gov/image/art002e016324/"
        "art002e016324~large.jpg",
    ),
    "meteores": (
        "https://images-assets.nasa.gov/image/NHQ202108110003/"
        "NHQ202108110003~large.jpg",
        "https://images-assets.nasa.gov/image/NHQ202108110001/"
        "NHQ202108110001~large.jpg",
    ),
    "cometes": (
        "https://images-assets.nasa.gov/image/PIA17666/PIA17666~orig.jpg",
        "https://images-assets.nasa.gov/image/PIA19838/PIA19838~orig.jpg",
    ),
    "missions": (
        "https://images-assets.nasa.gov/image/KSC-20200402-PH-JPL01_0002/"
        "KSC-20200402-PH-JPL01_0002~large.jpg",
        "https://images-assets.nasa.gov/image/PIA24343/PIA24343~large.jpg",
    ),
    "apod": (
        "https://images-assets.nasa.gov/image/PIA25163/PIA25163~large.jpg",
        "https://images-assets.nasa.gov/image/PIA22082/PIA22082~orig.jpg",
    ),
    "exoplanetes": (
        "https://images-assets.nasa.gov/image/PIA22082/PIA22082~orig.jpg",
        "https://images-assets.nasa.gov/image/PIA18904/PIA18904~large.jpg",
    ),
    "cosmos_violent": (
        "https://images-assets.nasa.gov/image/GSFC_20171208_Archive_e000054/"
        "GSFC_20171208_Archive_e000054~orig.jpg",
        "https://images-assets.nasa.gov/image/GSFC_20171208_Archive_e002134/"
        "GSFC_20171208_Archive_e002134~large.jpg",
    ),
    "aurores": (
        "https://images-assets.nasa.gov/image/iss058e005282/"
        "iss058e005282~large.jpg",
        "https://images-assets.nasa.gov/image/iss030e119777/"
        "iss030e119777~large.jpg",
    ),
    "geocroiseurs": (
        "https://images-assets.nasa.gov/image/PIA24037/PIA24037~orig.jpg",
        "https://images-assets.nasa.gov/image/PIA24565/PIA24565~orig.jpg",
    ),
    "transits": (
        "https://images-assets.nasa.gov/image/GRC-2012-C-02176/"
        "GRC-2012-C-02176~large.jpg",
        "https://images-assets.nasa.gov/image/201206050001HQ/"
        "201206050001HQ~large.jpg",
    ),
    "recap": (
        "https://images-assets.nasa.gov/image/PIA25163/PIA25163~large.jpg",
        "https://images-assets.nasa.gov/image/PIA08787/PIA08787~large.jpg",
    ),
    "anecdotes": (
        "https://images-assets.nasa.gov/image/PIA14417/PIA14417~orig.jpg",
        "https://images-assets.nasa.gov/image/PIA04216/PIA04216~orig.jpg",
    ),
}

#: Les paliers urgents gardent les couleurs historiques (tests et repérage).
PALIER_COLORS = {
    "T-15min": 0xE74C3C,
    "report": 0xF1C40F,
    "resultat": 0x22C55E,
}

_EXTENSIONS_IMAGE = (".jpg", ".jpeg", ".png", ".webp", ".gif")


#: Textes hérités du serveur privé : la marque publique ne doit jamais
#: être remplacée par l'ancienne, même dans une description de source.
_ANCIENNE_MARQUE = re.compile(
    r"\b(?:la\s+)?sentinelle(?:\s*spatiale)?\b", re.IGNORECASE
)


def _sans_ancienne_marque(valeur) -> str:
    """Remplace « Sentinelle [Spatiale] » par la marque publique."""
    return _ANCIENNE_MARQUE.sub("Radar Celeste", str(valeur or ""))


def avatar_public(categorie: str) -> str:
    """Avatar de la catégorie, ou avatar de marque en repli."""
    return avatar_manager.get_avatar_url(str(categorie)) or PUBLIC_AVATAR


#: Mention d'un émoji radar déjà présent dans le texte (ex. `<:radar_x:123>`).
_EMOJI_RADAR = re.compile(r"<a?:[A-Za-z0-9_]+:\d+>")
_EMOJI_RADAR_AVANT = re.compile(r"^<a?:[A-Za-z0-9_]+:\d+>\s*")
#: Symbole Unicode de tête (emoji, variation selector, espace…), mais pas
#: les lettres accentuées : « Éruption » ne doit pas perdre son É.
_SYMBOLE_AVANT = re.compile(r"^[^\wÀ-ÖØ-öø-ÿ]+\s*")


def emoji_public(categorie: str, fallback: str = "") -> str:
    """Mention Discord de l'émoji radar d'une catégorie publique.

    La table vient de `config.yaml` → `emojis_publics` : les IDs sont
    propres au serveur public et changent quand un émoji est recréé.
    """
    return str(config.EMOJIS_PUBLICS.get(str(categorie)) or fallback)


def _sans_emoji_avant(texte: str) -> str:
    """Retire l'émoji de tête (radar ou Unicode), pas le texte qui suit."""
    valeur = str(texte or "").strip()
    valeur = _EMOJI_RADAR_AVANT.sub("", valeur)
    return _SYMBOLE_AVANT.sub("", valeur).strip()


def _prefixe_description(categorie: str, texte: str) -> str:
    """Place l'émoji radar en tête de description (zone réellement rendue).

    Discord n'affiche PAS un custom emoji dans `author.name` ni dans un
    `field.name` : il y laisse `<:radar_…>` en littéral. La description,
    elle, le rend — c'est donc là que la marque visuelle doit vivre. Une
    mention de rôle reste en première ligne (elle doit continuer à
    notifier), l'émoji se glisse juste après.
    """
    brut = str(texte or "").strip()
    if not brut or _EMOJI_RADAR_AVANT.match(brut):
        return brut
    if brut.startswith("<@&"):
        mention, separateur, reste = brut.partition("\n\n")
        if reste:
            return f"{mention}{separateur}{_prefixe_description(categorie, reste)}"
        return brut
    emoji = emoji_public(categorie)
    return f"{emoji} {brut}" if emoji else brut


def _majuscules_hors_emojis(texte: str) -> str:
    """Met le texte en majuscules sans toucher aux mentions `<:nom:id>`.

    `style_prive=True` met le titre en majuscules. Sans ce garde-fou, le
    nom du custom emoji devenait `<:RADAR_LANCEMENTS:…>` : Discord résout
    par l'ID, mais le nom affiché ne correspondait plus à l'émoji créé.
    """
    morceaux: list[str] = []
    position = 0
    for trouve in _EMOJI_RADAR.finditer(str(texte or "")):
        morceaux.append(texte[position:trouve.start()].upper())
        morceaux.append(trouve.group(0))
        position = trouve.end()
    morceaux.append(texte[position:].upper())
    return "".join(morceaux)


def prefixe_public(
    categorie: str, texte: str, fallback_emoji: str = ""
) -> str:
    """Préfixe un libellé avec l'émoji radar de sa catégorie.

    Remplace l'émoji Unicode de tête au lieu de l'empiler : le bandeau
    « 📡 SIGNAL DÉTECTÉ » devient « <:radar_lancements:…> SIGNAL DÉTECTÉ »,
    jamais deux symboles. Un « ⚡ » d'alerte exceptionnelle est conservé
    tel quel : c'est un marqueur éditorial, pas l'émoji de catégorie.

    À n'utiliser que dans une zone rendue par Discord (description,
    valeur de champ) : jamais `author.name`, `title` ou `field.name`.
    """
    brut = str(texte or "").strip()
    if not brut or brut.startswith("⚡"):
        return brut
    emoji = emoji_public(categorie, fallback_emoji)
    if not emoji:
        return brut
    return f"{emoji} {_sans_emoji_avant(brut)}".strip()


def couleur_public(
    categorie: str,
    palier: str | None = None,
    sous_categorie: str | None = None,
) -> int:
    """Couleur d'une carte : urgence > opérateur > palette > indigo.

    Pour les lancements, le privé ne met plus le J-1 en orange : il garde
    la couleur de l'OPÉRATEUR (SpaceX, NASA, ESA…), et seuls le T-15min
    (rouge), le report (jaune) et le résultat (vert) sont des overrides.
    Le public applique exactement la même grammaire, avec des variantes
    éclaircies pour rester lisibles sur Discord.
    """
    cat = str(categorie)
    if cat == "lancements":
        if palier in {"T-15min", "H-1", "1h"}:
            return 0xE74C3C
        if palier in PALIER_COLORS:
            return PALIER_COLORS[palier]
        couleur = COULEURS_LANCEMENTS_PUBLIQUES.get(
            str(sous_categorie or "").lower()
        )
        if couleur is not None:
            return couleur
        return PALETTE["lancements"]
    if cat == "meteores":
        # L'annonce du matin est une invitation, pas une alerte rouge ;
        # les météores n'ont plus de palier 1j nocturne (demande 16/11).
        if palier in {"H-1", "1h", "T-15min"}:
            return 0xE74C3C
        return PALETTE["meteores"]
    if palier in {"1j", "H-1", "1h", "T-15min"}:
        return 0xE74C3C
    if palier in PALIER_COLORS:
        return PALIER_COLORS[palier]
    return PALETTE.get(cat, 0x7C5CFF)


def signature(categorie: str, auteur: str | None = None) -> dict:
    """Author de l'embed : identité privée de sous-catégorie ou label public.

    L'auteur reste en Unicode : Discord ne rend pas les custom emojis dans
    `author.name`, il afficherait `<:radar_…>` en clair. La refonte radar
    vit dans la description (bandeau SIGNAL, tête de carte).
    """
    label = auteur or AUTHOR_LABELS.get(str(categorie), "🌌 LE CIEL DU JOUR")
    icone = avatar_public(categorie)
    author = {"name": label}
    if icone:
        author["icon_url"] = icone
    return author


def footer_public(
    reference: str | None = None, tagline: str | None = None
) -> dict:
    """Pied de carte. Les cartes temps réel gardent leur format historique."""
    texte = PUBLIC_NAME
    if tagline:
        texte += f" · {tagline}"
    if reference:
        texte += f" · Réf. {reference}"
    else:
        texte += f" · {PUBLIC_TAGLINE}"
    return {"text": texte[:2048]}


def image_directe(valeur) -> str | None:
    """URL d'image DIRECTE, ou None.

    Discord affiche un carré noir pour une URL non-image : on ne transmet
    jamais une page d'article, une enclosure YouTube ou un lien mort.
    """
    if not isinstance(valeur, str):
        return None
    url = valeur.strip()
    if not url.lower().startswith(("http://", "https://")):
        return None
    base = url.split("?", 1)[0].split("#", 1)[0].lower()
    if base.endswith(_EXTENSIONS_IMAGE):
        return url
    return None


def image_evenement(donnees: dict) -> str | None:
    """Première image directe trouvée dans un payload d'événement.

    Les lancements LL2 portent `image`/`infographic` ; les missions NASA/ESA
    peuvent porter des visuels dans leurs blocs. Aucun appel réseau : on ne
    fait que relire les URL déjà stockées par les modules.
    """
    if not isinstance(donnees, dict):
        return None
    for cle in (
        "image", "photo", "photo_url", "image_url", "hero_image",
        "infographic", "patch", "thumbnail",
    ):
        url = image_directe(donnees.get(cle))
        if url:
            return url
    for bloc in donnees.get("blocs") or []:
        if not isinstance(bloc, dict):
            continue
        for cle in ("image", "photo", "photo_url", "image_url", "thumbnail"):
            url = image_directe(bloc.get(cle))
            if url:
                return url
    return None


#: Dernière photo choisie par catégorie, pour éviter deux fois la même
#: image sur deux cartes consécutives. État de processus : il repart à zéro
#: après un redémarrage, ce qui est sans conséquence visuelle.
_DERNIERE_PHOTO: dict[str, str] = {}


def photo_categorie(categorie: str) -> str | None:
    """Photo de repli d'une catégorie, tirée au sort.

    Le tirage exclut la dernière photo utilisée pour la même catégorie :
    avec plusieurs visuels, deux cartes consécutives n'ont pas la même
    image. Aucun appel réseau : Discord charge l'URL NASA directement.
    """
    cat = str(categorie)
    photos = PHOTOS_CATEGORIES.get(cat)
    if not photos:
        return None
    if len(photos) == 1:
        return photos[0]
    derniere = _DERNIERE_PHOTO.get(cat)
    candidates = [url for url in photos if url != derniere] or list(photos)
    choix = random.choice(candidates)
    _DERNIERE_PHOTO[cat] = choix
    return choix


def _est_imminent(categorie: str, palier: str | None) -> bool:
    """Le dernier palier d'une catégorie passe en rouge, comme le privé."""
    if str(categorie) == "lancements":
        return palier in {"T-15min", "H-1", "1h"}
    if str(categorie) == "meteores":
        # Le matin du jour J n'est PAS un signal imminent : le phénomène
        # se produira dans la nuit à venir (demande 16/11).
        return palier in {"H-1", "1h", "T-15min"}
    return palier in {"1j", "H-1", "1h", "T-15min"}


def _bandeau_signal(
    categorie: str, palier: str | None, label: str | None = None
) -> str:
    prefixe = (
        BANDEAU_IMMINENT if _est_imminent(categorie, palier)
        else BANDEAU_PREFIXE
    )
    libelle = label or SIGNAL_LABELS.get(
        str(categorie), str(categorie).replace("_", " ").upper()
    )
    niveau = SIGNAL_LEVELS.get(str(categorie), "📶📶📶")
    return f"{prefixe} · {libelle} · {niveau}"


def public_embed(
    categorie: str,
    titre: str,
    *,
    description: str | None = None,
    fields: list[dict] | None = None,
    palier: str | None = None,
    sous_categorie: str | None = None,
    reference: str | None = None,
    image_url: str | None = None,
    thumbnail_url: str | None = None,
    tagline: str | None = None,
    auteur: str | None = None,
    signal_label: str | None = None,
    style_prive: bool = False,
    fallback_image: bool = True,
    fallback_thumbnail: bool = True,
) -> dict:
    """Construit une carte publique complète et sûre pour Discord.

    signal_label permet de nommer le phénomène plutôt que la catégorie
    interne (ex. SUPERNOVA au lieu de COSMOS VIOLENT).
    fallback_image=False interdit la photo de catégorie : les anecdotes
    n'affichent que l'image associée à LEUR sujet (demande 16/11)
    fallback_thumbnail=False interdit aussi la vignette de catégorie :
    une anecdote sans image n'affiche alors aucun visuel.

    Les custom emojis radar ne vont QUE dans la description : Discord ne
    les rend ni dans `author.name`, ni dans `title`, ni dans `field.name`.
    """
    champs = []
    for champ in fields or []:
        if not isinstance(champ, dict):
            continue
        champs.append({
            **champ,
            "name": _sans_ancienne_marque(champ.get("name", ""))[:256],
            "value": _sans_ancienne_marque(champ.get("value", ""))[:1024],
        })
    # Ne PAS insérer ici un champ BAR avant « À savoir » : la description
    # « style privé » se termine déjà par une BAR. Sur mobile, le champ
    # vide ajoutait un tiret + une ligne blanche de trop (retour 12/11,
    # carte Hubble). Un seul séparateur suffit.
    titre_propre = _sans_ancienne_marque(titre or "Événement").strip()[:256]
    if style_prive:
        # Le privé met le titre en majuscules ; on garde ce repère visuel,
        # sans casser la casse des mentions d'émojis radar.
        titre_propre = _majuscules_hors_emojis(titre_propre)
    payload = {
        "author": signature(categorie, auteur),
        "title": titre_propre,
        "color": couleur_public(categorie, palier, sous_categorie),
        "fields": champs,
        "footer": footer_public(reference, tagline),
    }
    if style_prive:
        corps = _sans_ancienne_marque(description or "").strip()
        mention = ""
        if corps.startswith("<@&"):
            mention, _, corps = corps.partition("\n\n")
        morceaux = [mention] if mention else []
        bandeau = _bandeau_signal(categorie, palier, signal_label)
        # Le 🚨 d'un dernier palier est un marqueur d'urgence : on le garde
        # devant le radar au lieu de le remplacer par l'émoji de catégorie.
        urgence = "🚨 " if bandeau.startswith("🚨") else ""
        bandeau = prefixe_public(categorie, bandeau)
        if urgence and not bandeau.startswith("🚨"):
            bandeau = f"{urgence}{bandeau}"
        morceaux.extend([BAR, bandeau])
        if corps:
            morceaux.extend(["", corps])
        morceaux.append(BAR)
        payload["description"] = "\n".join(morceaux)[:4096]
    elif description:
        corps = _sans_ancienne_marque(description).strip()
        payload["description"] = _prefixe_description(categorie, corps)[:4096]
    if not image_url and fallback_image:
        # Demande 11/11 : « une photo doit apparaître, dans TOUS les
        # messages ». L'image de l'événement reste prioritaire ; sinon une
        # vraie photo NASA de la catégorie, sans aucun appel API.
        # Exception 16/11 : une anecdote sans image associée ne reçoit
        # AUCUNE photo de catégorie (l'image doit illustrer l'anecdote).
        image_url = photo_categorie(categorie)
    if image_url:
        payload["image"] = {"url": image_url}
    if thumbnail_url:
        payload["thumbnail"] = {"url": thumbnail_url}
    elif categorie != "lancements" and fallback_thumbnail:
        # Une vignette de catégorie donne un repère visuel même sans photo.
        icone = avatar_public(categorie)
        if icone:
            payload["thumbnail"] = {"url": icone}
    return payload


def digest_embed(
    sections: list[tuple[str, list[str]]],
    periode: str,
    reference: str,
    image_url: str | None = None,
    mention: str | None = None,
) -> dict:
    """Le digest du dimanche, façon lettre céleste en sections.

    `mention` est placée dans la description de l'embed, pas dans le
    contenu du message : la demande du 16/11 était de ne plus avoir une
    ligne de rôle détachée au-dessus du digest.
    """
    fields: list[dict] = []
    total = 0
    for categorie, lignes in sections:
        if not lignes:
            continue
        total += len(lignes)
        label = SECTION_LABELS.get(
            str(categorie), f"📡 {str(categorie).replace('_', ' ').upper()}"
        )
        # Le FIELD NAME reste en Unicode (custom emoji non rendu) ; la
        # valeur, elle, rend le radar : il ouvre la première ligne de la
        # section. Une section = un émoji de catégorie visible.
        emoji = emoji_public(categorie)
        lignes = list(lignes)
        if emoji:
            valeur = "\n".join(
                [f"{emoji} {lignes[0]}"]
                + [f"› {ligne}" for ligne in lignes[1:]]
            )
        else:
            valeur = "\n".join(f"› {ligne}" for ligne in lignes)
        fields.append({
            "name": label[:256],
            "value": valeur[:1024],
            "inline": False,
        })

    description = (
        "**LE CIEL A PARLÉ.**\n"
        "Sept jours de signaux, de lumières et de mondes lointains — "
        "voici ce qu'il ne fallait pas manquer.\n\n"
        f"-# {total} événement{'s' if total > 1 else ''} sélectionné"
        f"{'s' if total > 1 else ''} · {periode}"
    )
    if mention:
        description = f"{mention}\n\n{description}"
    return public_embed(
        "recap",
        f"🌌 LA SEMAINE DU CIEL — {periode}",
        description=description,
        fields=fields,
        reference=reference,
        image_url=image_url,
        tagline="Chaque dimanche",
    )


def anecdote_embed(
    titre: str,
    texte: str,
    index: int,
    total: int,
    reference: str,
    image_url: str | None = None,
    image_credit: str | None = None,
    source: dict | None = None,
) -> dict:
    """Une histoire céleste hebdomadaire, habillée comme une carte.

    image_url et image_credit viennent de la table `anecdote_images` :
    sans association explicite avec cette anecdote, la carte n'aura
    AUCUNE image, AUCUNE vignette de catégorie et AUCUN crédit ; avec
    une image Commons, son crédit est affiché en petite ligne.
    """
    corps = str(texte or "").strip()
    credit = str(image_credit or "").strip()[:200]
    description = (
        "**UNE HISTOIRE VRAIE, QUELQUE PART DANS L'UNIVERS.**\n\n"
        f"{corps[:3400]}\n\n"
        f"-# Transmission {index:02d}/{total:02d} · chaque lundi"
    )
    if credit:
        description += f"\n-# Image : {credit}"
    if source:
        try:
            from sentinelle.core.scientific_content import source_en_texte

            description += f"\n-# Source : {source_en_texte(source)}"
        except Exception:
            pass
    return public_embed(
        "anecdotes",
        f"🌠 {titre}",
        description=description,
        reference=reference,
        image_url=image_url,
        tagline="Histoire du ciel",
        fallback_image=False,
        fallback_thumbnail=bool(image_url),
    )
