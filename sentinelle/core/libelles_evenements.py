"""Libellés d'événements sûrs pour l'affichage et la rediffusion.

Certains événements Scouts créés avant le correctif P09-A portent encore
un titre « Impact imminent — … » en base. On ne modifie pas massivement
l'historique SQLite ni les messages Discord : on réécrit le libellé au
moment de l'affichage, dans tous les consommateurs qui relisent un titre
d'événement (commandes, récaps, journal, digest, miroir public).

Le titre technique et l'`external_id` restent inchangés : la déduplication
et les liens vers les messages existants ne sont pas cassés.
"""

from __future__ import annotations

import re

_PREFIXE_IMPACT_IMMINENT = re.compile(
    r"^\s*impact\s+imminent\b[\s:—–-]*",
    re.IGNORECASE,
)


def titre_evenement_lisible(titre: str | None) -> str:
    """Titre débarrassé d'une affirmation d'impact certaine historique.

    - « Impact imminent — TST1XPL » → « Candidat sous surveillance — TST1XPL »
    - « Impact imminent » → « Candidat sous surveillance — données orbitales préliminaires »
    - tout autre titre est rendu tel quel (espaces normalisés).
    """
    texte = " ".join(str(titre or "").split())
    if not texte:
        return "Événement sans titre"
    if not _PREFIXE_IMPACT_IMMINENT.match(texte):
        return texte
    suffixe = _PREFIXE_IMPACT_IMMINENT.sub("", texte, count=1).strip()
    if suffixe:
        return f"Candidat sous surveillance — {suffixe}"
    return "Candidat sous surveillance — données orbitales préliminaires"
