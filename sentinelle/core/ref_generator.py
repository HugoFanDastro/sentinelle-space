"""
Générateur de références pour Sentinelle Spatiale
Format : XXX-YYYYMMDD-XXX (ex: LNC-20261001-SPX)
+ références UNIQUES : XXX-YYYYMMDD-AB12CD (retour 30/09 : toutes les
news de missions du jour partageaient MIS-20260930-ESA — la référence
doit identifier UN message, pas une catégorie).
"""

import secrets
import unicodedata
from datetime import datetime, timezone

# Codes courts par catégorie
CATEGORY_CODES = {
    "lancements": "LNC",
    "missions": "MIS",
    "exoplanetes": "EXO",
    "cosmos_violent": "CSV",
    "cometes": "COM",
    "meteores": "MET",
    "eclipses": "ECL",
    "transits": "TRA",
    "aurores": "AUR",
    "geocroiseurs": "GEO",
    "apod": "APD",
    "ciel_du_jour": "CDJ",
    "anecdotes": "ANE",
    "logs": "LOG",
}

# Codes courts par sous-catégorie (fallback = 3 premières lettres upper)
SUBCATEGORY_CODES = {
    "spacex": "SPX",
    "nasa": "NAS",
    "esa": "ESA",
    "ariane": "ARI",
    "autre": "AUT",
    "soleil": "SOL",
    "lune": "LUN",
    "mercure": "MER",
    "venus": "VEN",
    "aurore_boreale": "BOR",
    "aurore_australe": "AUS",
    "pluie_principale": "PPR",
    "pluie_secondaire": "PSE",
    "observable": "OBS",
    "approche_proche": "APP",
}


def generate_ref(category: str, subcategory: str = None, date: datetime = None) -> str:
    """
    Génère une référence unique du type LNC-20261001-SPX

    Args:
        category: clé de catégorie (ex: "lancements")
        subcategory: clé de sous-catégorie (ex: "spacex"), optionnel
        date: datetime à utiliser (défaut = maintenant)

    Returns:
        str: référence formatée
    """
    if date is None:
        # UTC (pas l'heure locale) : les Réf. ne dépendent plus de la
        # machine (retour 30/09 : deux récaps CDJ-20260929 et CDJ-20260930
        # générés à la même seconde par deux machines de TZ différentes).
        date = datetime.now(timezone.utc)

    cat_code = CATEGORY_CODES.get(category.lower(), category.upper()[:3])

    if subcategory:
        sub_code = SUBCATEGORY_CODES.get(subcategory.lower(), subcategory.upper()[:3])
    else:
        sub_code = "GEN"

    date_str = date.strftime("%Y%m%d")

    return f"{cat_code}-{date_str}-{sub_code}"


# Alphabet sans ambiguïté (pas de O/0, I/1) : 32^6 ≈ 1 milliard de
# combinaisons — deux messages du même jour sur le même salon ne se
# côtoient statistiquement jamais.
_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ234567"  # pragma: allowlist secret


def generer_reference_unique(category: str, date: datetime = None) -> str:
    """Référence unique par MESSAGE : MIS-20260930-K7Q2XB.

    Le défaut de l'EmbedBuilder : chaque message reçu sa propre référence,
    même catégorie, même jour. Les modules qui veulent une référence
    STABLE (comètes, lancements, éclipses : la réf survit aux PATCH)
    la passent explicitement — ils restent responsables de sa stabilité.
    """
    if date is None:
        date = datetime.now(timezone.utc)
    cat_code = CATEGORY_CODES.get(category.lower(), category.upper()[:3])
    suffixe = "".join(secrets.choice(_ALPHABET) for _ in range(6))
    return f"{cat_code}-{date.strftime('%Y%m%d')}-{suffixe}"


# ══════════════════════════════════════════════════════════════════
# Référence d'ÉVÉNEMENT = clé primaire de sa catégorie (retour 07/10)
# ══════════════════════════════════════════════════════════════════
# Hugo : « je veux pouvoir faire comme si la ref était une clé primaire
# d'une table d'une BDD » — deux événements différents ne doivent JAMAIS
# partager une réf, même catégorie, même jour. L'ancien format
# XXX-AAAAMMJJ-SUB était une clé de JOUR (TRA-20261013-ISS identique pour
# ISS×Lune ET ISS×Soleil le même jour).
#
# Nouveau format : XXX-AAAAMMJJ-HHMM-DISC
#   • AAAAMMJJ + HHMM : l'instant de l'événement (UTC), discriminant
#     temporel ; deux événements au même endroit à la même MINUTE sont
#     dans la réalité le même événement.
#   • DISC : discriminant d'identité (2-6 car.) fourni par chaque module
#     — cible/court code pour transits, code d'essaim pour météores,
#     aléatoire 6 car. quand rien n'identifie mieux (lancements).
#
# La stabilité (règle specs 5 : détection + rappels partagent la réf)
# est naturelle : ces composantes ne dépendent QUE de l'événement lui-
# même, jamais de l'heure d'envoi. Les refs déjà gravées en BDD/Discord
# restent celles-là (accord 07/10, pas de réécriture historique).


def ref_evenement(
    category: str, quand: datetime, discriminant: str, code: str = None
) -> str:
    """Clé primaire de la catégorie : XXX-AAAAMMJJ-HHMM-DISC.

    `quand` : l'instant clé de l'événement (pic du transit, périhélie…)
    — UTC, à la minute près. `discriminant` : 2-8 car. de l'alphabet
    classique (A-Z, 2-9 ; tout autre caractère est remplacé). Passer
    string vide → suffixe aléatoire 6 car. (cas lancements : deux tirs
    possibles le même jour, le seul discriminateur fiable est le hasard
    — l'external_id LL2 garde la vraie unicité en BDD).
    `code` : surcharge du préfixe (ex : "MER" pour les transits de
    Mercure — catégorie BDD "transits", mais les réfs historiques des
    événements du siècle portent déjà le préfixe MER)."""
    if date_coercee(quand) is None:
        raise ValueError("ref_evenement : instant d'événement requis")
    cat_code = (code or CATEGORY_CODES.get(
        category.lower(), category.upper()[:3]
    )).upper()[:3]
    disc = _assainir_discriminant(discriminant)
    if not disc:
        disc = "".join(secrets.choice(_ALPHABET) for _ in range(6))
    return (
        f"{cat_code}-"
        f"{date_coercee(quand).strftime('%Y%m%d-%H%M')}-{disc}"
    )


def _assainir_discriminant(disc: str, max_len: int = 12) -> str:
    """Ne garde que l'alphanumérique majuscule, plafonne à max_len.

    Contrairement au suffixe ALÉATOIRE (alphabet sans O/0/I/1 pour la
    lisibilité), un discriminant d'identité est une copie de l'identité
    réelle de l'événement (ID GraceDB, designation, code d'essaim) : on
    ne peut PAS se permettre d'en retirer des lettres — sinon deux IDs
    voisins (S250206BO / S250206BW) s'effondreraient sur la même réf."""
    net = "".join(c for c in str(disc or "").upper() if c.isalnum())
    return net[:max_len]


def slug_discriminant(texte: str, max_len: int = 12) -> str:
    """Texte quelconque → discriminant sûr : Géminides → GEMINIDES.

    Accents décomposés et retirés, non-alnum supprimé, majuscule,
    plafonné à max_len (12 par défaut).
    Correction 09/10 : [A-Z0-9] STRICT — NFKD transforme 'β' en BÊTA
    MAJUSCULE GRECQUE (isalnum dit oui) ; un slug de nom doit rester
    ASCII sinon les réfs deviennent ilisibles/Discord casse le footer.
    (La fonction _assainir_discriminant garde, elle, tout alnum : les
    ID réels — GraceDB S250206BO, designations exotiques — doivent
    rester intacts, on n'invente pas leur identité.)
    """
    decomp = unicodedata.normalize("NFKD", str(texte or ""))
    sans_accents = "".join(c for c in decomp if not unicodedata.combining(c))
    net = "".join(c for c in sans_accents.upper() if c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")  # pragma: allowlist secret
    return net[:max_len]


def date_coercee(quand):
    """Datetime quelconque (aware ou naive) → datetime UTC aware."""
    if quand is None:
        return None
    if isinstance(quand, str):
        try:
            quand = datetime.fromisoformat(quand)
        except ValueError:
            return None
    if quand.tzinfo is None:
        return quand.replace(tzinfo=timezone.utc)
    return quand.astimezone(timezone.utc)