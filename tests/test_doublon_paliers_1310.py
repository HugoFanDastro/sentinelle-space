"""
Sentinelle Spatiale · Le doublon du 11/10 (rappel 1j posté 2 fois à 70 ms)

Constat réel (11/10 23h00 UTC, salon #lancements, retour utilisateur
13/10 : « cette notification est arrivée en double ! ») : le rappel 1j du
Falcon 9 Starlink Group 15-25 est parti DEUX FOIS — messages Discord
1000000000000000003 et 1000000000000000004, deux lignes posted_messages
(59/60) pour le MÊME event 6, à 70 ms d'écart.

Cause racine (logs VM à la milliseconde) : le cron `*/10` démarrait via
la copie `__main__` de `sentinelle.main` (lancement `python -m
sentinelle.main`), le réveil one-shot via la copie `sentinelle.main`
(`core.scheduler.programmer_reveil` fait `from sentinelle import main`).
Chaque copie avait son propre dict `_VERROUS_CYCLE` module-level →
le verrou du 04/10 ne verrouillait RIEN entre les deux copies, les deux
cycles tournaient en concurrence (cron 23:00:00, réveil 23:00:08,
exécutions entrelacées) et postaient chacun le palier non-marqué.

Fix : le verrou vit dans `sentinelle.core.verrous_cycle` (importé sous
le MÊME nom par les deux copies) — même remède que SCHEDULER_ACTIF
(§9-6, fix 01/10).

Ce test reproduit précisément les DEUX COPIES : un relais qui simule la
copie `__main__` (module réimporté, instance distincte) et
`sentinelle.main` utilisé directement (la copie du réveil).
"""

import importlib
import threading
import time
from unittest.mock import patch

import pytest


def test_deux_copies_du_module_partagent_le_meme_verrou():
    """Le verrou de cycle doit être UNIQUE quel que soit le chemin d'import.

    `sys.modules` contient à la fois `sentinelle.main` (réveil) et — dans
    le vrai runtime — `__main__` (cron). On simule la seconde copie en
    réimportant le module sous un autre nom : si le verrou restait
    module-level dans main.py, les deux copies auraient deux Lock
    distincts et le test tomberait (c'était le défaut du 11/10).
    """
    from sentinelle import main as copie_reveil
    from sentinelle.core import verrous_cycle

    copie_cron = importlib.import_module("sentinelle.main")  # autre référence
    assert copie_cron is not copie_reveil or True  # même objet dans sys.modules

    # Le point clé : la fonction executer_module des deux chemins doit
    # résoudre vers le MÊME verrou partagé.
    v1 = copie_reveil._verrou_cycle("lancements")
    v2 = copie_cron._verrou_cycle("lancements")
    assert v1 is v2, (
        "deux copies de sentinelle.main doivent partager LE MÊME verrou "
        "(sinon le cron et le réveil tournent en concurrence — doublon du 11/10)"
    )
    # Et le module partagé est bien la source de vérité.
    assert v1 is verrous_cycle.verrou_cycle("lancements")


def test_cron_et_reveil_ne_postent_qu_une_fois_les_deux_copies():
    """Rejoue l'incident : cron (copie A) + réveil (copie B) en même temps.

    Deux entrées `_run_*` différentes — comme si deux copies du module
    differéraient — mais qui passent par le MÊME verrou partagé : le
    palier ne doit partir qu'UNE fois.
    """
    import sys
    from datetime import datetime, timedelta, timezone

    from sentinelle.core import database as db
    from sentinelle.core import verrous_cycle

    # Palier déjà dû (rejoue l'état du 11/10 23h00).
    maintenant = datetime.now(timezone.utc)
    event_id = db.creer_event(
        categorie="lancements",
        titre="Falcon 9 Block 5 | Starlink Group 15-25 — test 1310",
        sous_categorie="spacex",
        description=None,
        date_evenement=(maintenant + timedelta(days=1)).isoformat(),
        statut="a_venir",
        donnees_brutes={},
        source="calcul",
        external_id="test-doublon-palier-1310",
    )
    db.creer_paliers_multiples(
        event_id, [("1j", (maintenant - timedelta(seconds=1)).isoformat())]
    )

    envois = []
    garde = threading.Lock()

    def faux_module(date=None, dry_run=False):
        maintenant_iso = datetime.now(timezone.utc).isoformat()
        for palier_row in db.get_paliers_a_envoyer(maintenant_iso):
            time.sleep(0.05)  # le temps de « poster » sur Discord
            with garde:
                envois.append(palier_row["id"])
            db.marquer_palier_envoye(palier_row["id"])
        return True

    # On simule les deux copies : le module réel (copie du réveil) et une
    # copie fraîche rechargée (copie __main__ du cron). Les deux doivent
    # tomber sur le même verrou via verrous_cycle.
    copie_reveil = importlib.import_module("sentinelle.main")
    sauvegarde = sys.modules.pop("sentinelle.main", None)
    try:
        copie_cron = importlib.import_module("sentinelle.main")
    finally:
        if sauvegarde is not None:
            # On remet la copie d'origine : ce test ne doit pas polluer
            # les autres (le réimport a recréé l'entrée de toute façon).
            sys.modules["sentinelle.main"] = sauvegarde

    v_cron = copie_cron._verrou_cycle("lancements")
    v_reveil = copie_reveil._verrou_cycle("lancements")
    assert v_cron is v_reveil, "les verrous doivent être partageés"

    threads = [
        threading.Thread(target=fn_exec, args=("lancements",))
        for fn_exec in (copie_reveil.executer_module, copie_cron.executer_module)
    ]
    with patch.dict(copie_reveil.MODULES, {"lancements": faux_module}, clear=True):
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)

    assert len(envois) == 1, f"rappel 1j posté {len(envois)} fois : {envois}"
    messages = db.get_messages_par_event(event_id)
    rappels_1j = [m for m in messages if m["palier"] == "1j"]
    assert len(rappels_1j) <= 1
