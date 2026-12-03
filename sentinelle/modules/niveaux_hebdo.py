"""Récap hebdomadaire des niveaux (lundi 9h, serveur public).

Le module ne lit aucune API : il agrège `membres_niveaux` et
`membres_niveaux_hebdo`, puis publie dans `🏅-niveaux` via
`WEBHOOK_PUBLIC_NIVEAUX`. La semaine résumée est la semaine ISO précédente.
"""

import logging

from sentinelle.core import niveaux
from sentinelle.core import niveaux_public

logger = logging.getLogger(__name__)

MODULE = "niveaux_hebdo"


def run_niveaux_hebdo(dry_run: bool = False, semaine: str | None = None) -> bool:
    """Publie le récap du lundi. Retourne True si le message est parti."""
    cle = semaine or niveaux.semaine_precedente()
    if dry_run:
        logger.info("[DRY-RUN] Récap hebdomadaire des niveaux (%s)", cle)
        return True
    ok = niveaux_public.envoyer_recap_hebdo(cle)
    if not ok:
        logger.warning("Récap hebdomadaire des niveaux non envoyé (%s)", cle)
    return ok
