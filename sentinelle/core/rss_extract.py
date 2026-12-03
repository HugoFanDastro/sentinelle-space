"""Nettoyage commun des extraits RSS et des liens sources.

Retour 17/11 : le repli Gemini publiait le début brut du communiqué. Sur
certains flux NASA, cela commençait par la navigation du site
(« APOD Science APOD APOD: … ») ou répétait le titre, et les liens
pouvaient encore contenir des entités HTML ou des paramètres de tracking.

Ce module est volontairement sans dépendance projet : les modules
`missions` et `diffusion_temps_reel` partagent ainsi exactement la même
définition d'un extrait publiable et d'un lien source propre.
"""

from __future__ import annotations

import html
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

#: Préfixe affiché devant un extrait non traduit. Le public francophone
#: doit savoir que le texte vient de la source, en anglais.
EXTRAIT_PREFIX = "**Extrait de la source (anglais) :**"

MAX_EXTRAIT_DEFAUT = 600

#: Bruits de navigation observés sur les flux NASA/ESA.
_PREFIXES_SITE = (
    "skip to main content",
    "skip to content",
    "menu",
    "search",
    "news & events",
    "news and events",
    "nasa science",
    "science.nasa.gov",
)

#: Paramètres de campagne sans valeur pour un lien éditorial.
_PARAMS_TRACKING = {
    "fbclid",
    "gclid",
    "dclid",
    "msclkid",
    "mc_cid",
    "mc_eid",
    "igshid",
}
_PREFIXES_TRACKING = ("utm_",)


def _normaliser_titre(titre: str) -> str:
    return " ".join(html.unescape(str(titre or "")).lower().split())


def _retirer_prefixes(texte: str) -> str:
    """Retire les en-têtes de navigation connus, sans toucher au contenu."""
    for _ in range(3):
        avant = texte
        bas = texte.lower()
        for prefixe in _PREFIXES_SITE:
            if bas.startswith(prefixe):
                texte = texte[len(prefixe):].lstrip(" :-|·—")
                break
        # Le flux APOD concatène plusieurs fois « APOD Science APOD ».
        texte = re.sub(
            r"^(?:APOD\s+Science\s+)?(?:APOD\s*:?\s*)+",
            "",
            texte,
            flags=re.I,
        ).lstrip(" :-|·—")
        if texte == avant:
            break
    return texte


def extraire_extrait(
    description: str,
    titre: str = "",
    max_len: int = MAX_EXTRAIT_DEFAUT,
) -> str:
    """Extrait lisible d'un communiqué RSS, sans bruit de page ni HTML.

    On supprime les balises, les entités, les en-têtes de navigation
    répétés et le titre recopié en tête. La coupe se fait au dernier mot
    entier avant `max_len`, avec une ellipse.
    """
    texte = html.unescape(re.sub(r"<[^>]+>", " ", str(description or "")))
    texte = re.sub(r"\s+", " ", texte).strip()
    texte = _retirer_prefixes(texte)

    titre_propre = " ".join(html.unescape(str(titre or "")).split())
    if titre_propre:
        # Le titre est parfois repris tel quel en tête du communiqué.
        if _normaliser_titre(texte).startswith(_normaliser_titre(titre_propre)):
            texte = texte[len(titre_propre):].lstrip(" :-|·—")

    # Formules de fin de page, sans rapport avec l'actualité.
    texte = re.sub(
        r"\s*(?:Read more|Lire la suite|Continue reading)\s*[.…]*\s*$",
        "",
        texte,
        flags=re.I,
    ).strip()

    if len(texte) > max_len:
        coupe = texte[:max_len].rsplit(" ", 1)[0].rstrip(" ,;:")
        return f"{coupe}…"
    return texte


def lien_source(brut) -> str | None:
    """URL HTTP(S) du communiqué, nettoyée, ou None.

    Le `guid` RSS peut être un simple titre (repli de certains flux) : on
    ne fabrique jamais de lien dans ce cas. Les entités HTML sont décodées
    et les paramètres de tracking retirés.
    """
    url = html.unescape(str(brut or "")).strip()
    if not url.lower().startswith(("http://", "https://")):
        return None
    try:
        morceaux = urlsplit(url)
    except ValueError:
        return None
    if not morceaux.netloc:
        return None

    query = [
        (cle, valeur)
        for cle, valeur in parse_qsl(morceaux.query, keep_blank_values=True)
        if cle.lower() not in _PARAMS_TRACKING
        and not cle.lower().startswith(_PREFIXES_TRACKING)
    ]
    return urlunsplit(
        (
            morceaux.scheme.lower(),
            morceaux.netloc,
            morceaux.path,
            urlencode(query, doseq=True),
            "",  # un fragment ne désigne pas un article
        )
    )
