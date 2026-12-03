# 🔒 VERROUS DE CYCLE — MODULE PARTAGÉ (fix doublon 13/10)
#
# Incident réel 11/10 23h00 UTC (retour utilisateur 13/10 : « cette
# notification est arrivée en double ! ») : le rappel 1j du Falcon 9
# Starlink 15-25 est parti DEUX FOIS à 70 ms d'écart (messages Discord
# 1000000000000000003 et 1000000000000000004, deux lignes posted_messages
# 59/60 pour le même event 6).
#
# CAUSE RACINE : le verrou anti-doublon du 04/10 vivait dans
# `sentinelle/main.py`, comme dict module-level. Or le bot tourne via
# `python -m sentinelle.main` — le module y est importé sous le nom
# `__main__` — PENDANT QUE le réveil one-shot (`core.scheduler.
# programmer_reveil`) importe la copie `sentinelle.main``. DEUX copies
# du module = DEUX dicts `_VERROUS_CYCLE` = deux verrous différents :
# le cron et le réveil ont tourné EN CONCURRENCE (logs précisés à la ms :
# cron démarré 23:00:00.016, one-shot 23:00:08.007 — exécutions
# entrelacées, chaque cycle a lu « envoye = 0 » et posté).
# C'est le MÊME piège que SCHEDULER_ACTIF (§9-6, fix 01/10) — la leçon
# n'était pas généralisée.
#
# FIX : le verrou vit ICI, dans `sentinelle.core.verrous_cycle`. Les deux
# copies importent CE module sous le MÊME nom → une seule instance en
# mémoire, donc une seule exclusion mutuelle, quelle que soit la copie
# qui exécute le cycle.

import threading

_VERROUS_CYCLE: dict[str, threading.Lock] = {}
_VERROUS_CYCLE_GARDE = threading.Lock()

# Filet de sécurité : APScheduler n'a que 10 threads. On borne l'attente
# pour qu'un cycle pathologique ne puisse jamais affamer le pool. Très
# au-dessus de la durée d'un cycle réel (< 60 s) → en pratique on attend
# toujours.
ATTENTE_VERROU_MAX_S = 300.0


def verrou_cycle(module_name: str) -> threading.Lock:
    """Verrou d'un module (créé à la demande, un par module)."""
    with _VERROUS_CYCLE_GARDE:
        verrou = _VERROUS_CYCLE.get(module_name)
        if verrou is None:
            verrou = threading.Lock()
            _VERROUS_CYCLE[module_name] = verrou
        return verrou
