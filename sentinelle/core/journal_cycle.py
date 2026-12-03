"""
🔇 Journal de CYCLE — « SILENCE RADIO » pour TOUS les modules (02/10/2026)

Avant, seuls 5 modules sur 16 déclaraient leurs mouvements discrets
(`noter_mouvement_discret` + `flush` en fin de cycle) : cometes,
eclipses, meteores, missions et transits (partie Mercure seulement). Un
nouveau transit ISS/Tiangong détecté à 50 km de nos positions, une
comète sous le seuil ou une éclipse non visible ne laissaient donc
AUCUNE trace dans #logs — on ne l'apprenait qu'à l'alerte publique.

Ici la trace est déduite de la RÉALITÉ — la base — et non d'un appel
explicite dans chaque service. Conséquences :

  1. plus rien à câbler module par module (le oubli de `transits`
     stations ne peut plus se reproduire) ;
  2. la définition est la bonne par construction : un événement créé
     pendant le cycle ET sans message dans `posted_messages` est
     littéralement « enregistré mais pas encore annoncé ».

Règles :

  - UN seul message #logs par module et par cycle (le lot est tamponné
    puis posté une fois, comme les 5 modules historiques).
  - Les 5 modules qui écrivent DÉJÀ leurs notes détaillées sont EXCLUS
    (`JOURNAL_EXCLUS`) : leur texte est plus riche, on évite le doublon.
  - Le fichier `journal_silencieux` reste le seul à poster (webhook
    #logs, couleur ardoise = information, pas erreur).
  - Jamais bloquant, jamais en dry-run, jamais d'exception qui remonterait
    dans le cycle d'un module.
"""

import logging
from datetime import datetime

logger = logging.getLogger(__name__)

# Modules qui appellent DÉJÀ noter_mouvement_discret eux-mêmes : on ne les
# double pas (leurs notes sont plus détaillées : visibilité, seuil,
# nombre de rappels…).
JOURNAL_EXCLUS = {"cometes", "eclipses", "meteores", "missions", "transits"}

# Un cycle qui crée 40 événements resterait bruyant : on plafonne, et on
# dit clairement qu'il y en a plus (même convention que le lot).
MAX_LIGNES_PAR_CYCLE = 15


def instantane() -> set | None:
    """Instantané des ids d'événements AVANT le cycle du module.

    Renvoie None si la base est illisible : `journaliser()`"Then ignore
    le cycle. Un ensemble VIDE est un instantané LÉGITIME (base
    neuve = premier événement de l'histoire) — ne pas le confondre.
    """
    from sentinelle.core import database as db

    try:
        return db.get_ids_evenements()
    except Exception:
        logger.warning("Instantané des événements illisible (journal ignoré)",
                       exc_info=True)
        return None


def _jour_fr(iso: str | None) -> str:
    """'2026-10-08T14:49:26+00:00' → '08/10/2026' (jour seul : l'heure
    affichée est celle du palier, pas celle de la détection)."""
    if not iso:
        return ""
    try:
        return datetime.fromisoformat(str(iso)[:19]).strftime("%d/%m/%Y")
    except ValueError:
        return str(iso)[:10]


def decrire(event: dict, nb_rappels: int) -> str:
    """Une ligne lisible pour #logs : quoi, quand, combien de rappels."""
    from sentinelle.core.libelles_evenements import titre_evenement_lisible

    titre = titre_evenement_lisible(event.get("titre"))
    ligne = f"{titre} — {_jour_fr(event.get('date_evenement'))}".rstrip(" —")
    if nb_rappels:
        pluriel = "s" if nb_rappels > 1 else ""
        ligne += f" — {nb_rappels} rappel{pluriel} programmé{pluriel}"
    else:
        ligne += " — aucun rappel programmé"
    return ligne


def journaliser(module: str, avant: set, dry_run: bool = False) -> int:
    """Porte dans #logs les événements créés par le cycle et NON annoncés.

    `avant` = `instantane()` pris avant le module. Retourne le nombre de
    mouvements discrets notés (0 si rien, ou module exclu).
    """
    if module in JOURNAL_EXCLUS or avant is None:
        return 0

    from sentinelle.core import database as db
    from sentinelle.core.journal_silencieux import flush, noter_mouvement_discret

    notes = []
    try:
        for event_id in sorted(db.get_ids_evenements() - avant):
            event = db.get_event(event_id)
            if not event:
                continue
            if db.get_messages_par_event(event_id):
                continue  # déjà annoncé publiquement : ce n'est PAS discret
            rappels = [
                p for p in db.get_paliers_par_event(event_id)
                if not (p.get("envoye") if isinstance(p, dict) else p["envoye"])
            ]
            notes.append((event.get("categorie") or module, decrire(event, len(rappels))))
    except Exception:
        logger.exception("Journal de cycle %s illisible (non bloquant)", module)
        return 0

    if not notes:
        return 0

    for categorie, texte in notes[:MAX_LIGNES_PAR_CYCLE]:
        noter_mouvement_discret(module, texte, categorie=categorie)
    if len(notes) > MAX_LIGNES_PAR_CYCLE:
        noter_mouvement_discret(
            module, f"… et {len(notes) - MAX_LIGNES_PAR_CYCLE} autres mouvements"
        )

    try:
        flush(module, dry_run=dry_run)
    except Exception:
        logger.exception("Journal de cycle %s non postable (non bloquant)", module)
    return len(notes)