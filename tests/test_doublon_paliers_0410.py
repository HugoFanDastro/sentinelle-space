"""
Sentinelle Spatiale · Le doublon de rappel du 04/10 (palier posté 2 fois)

Constat réel (04/10 à 01h00 Paris, salon #lancements) : le rappel 7j du
Falcon 9 Starlink Group 15-25 est parti EN DOUBLE — messages
1000000000000000001 et 1000000000000000002 à 1,4 s d'intervalle, et deux
lignes dans `posted_messages` pour le palier 301.

Cause : le réveil one-shot est planifié à `échéance + marge`, or
l'échéance du palier tombait sur le même tick que le cron `lancements`
(`*/10`). Les deux cycles ont lu « palier envoye = 0 » dans la même
fenêtre (classique TOCTOU) et l'ont posté tous les deux. Le second
message affichait en plus une image noire.

Ces deux tests rejouent le mécanisme et prouvent que deux cycles du même
module ne se recouvrent plus.
"""

import threading
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from sentinelle import main
from sentinelle.core import database as db


def _palier_du_dans_7_jours():
    """Crée un événement + un palier 7j déjà dû (le rappel est dû)."""
    maintenant = datetime.now(timezone.utc)
    ev = db.creer_event(
        categorie="lancements",
        titre="Falcon 9 Block 5 | Starlink Group 15-25 — test",
        sous_categorie="spacex",
        description=None,
        date_evenement=(maintenant + timedelta(days=7)).isoformat(),
        statut="a_venir",
        donnees_brutes={},
        source="calcul",
        external_id="test-doublon-palier-0410",
    )
    db.creer_paliers_multiples(
        ev, [("7j", (maintenant - timedelta(seconds=1)).isoformat())]
    )
    return ev


def test_deux_cycles_du_meme_module_ne_se_superposent_pas():
    """Deux cycles du même module ne doivent JAMAIS tourner en parallèle.

    Un module qui lit la BDD, envoie sur Discord puis écrit son résultat
    n'est pas réentrant : le second cycle voit l'état d'AVANT le premier.
    """
    etat = {"en_cours": 0, "max": 0, "appels": 0}
    garde = threading.Lock()

    def faux_module(date=None, dry_run=False):
        with garde:
            etat["en_cours"] += 1
            etat["max"] = max(etat["max"], etat["en_cours"])
            etat["appels"] += 1
        time.sleep(0.20)                     # un vrai cycle dure bien plus
        with garde:
            etat["en_cours"] -= 1
        return True

    with patch.dict(main.MODULES, {"fauxmodule": faux_module}, clear=True):
        threads = [
            threading.Thread(target=main.executer_module, args=("fauxmodule",))
            for _ in range(2)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)

    assert etat["appels"] == 2, "un cycle ne doit JAMAIS être sauté"
    assert etat["max"] == 1, "les deux cycles se sont recouverts (fenêtre TOCTOU)"


def test_le_cron_et_le_reveil_ne_posent_qu_une_seule_alerte():
    """Le rappel 7j ne doit partir QU'UNE fois, même par deux cycles.

    Reproduit le mécanisme de production : lire les paliers dus, envoyer,
    puis marquer « envoyé ». Sans sérialisation, les deux cycles lisent
    `envoye = 0` et postent deux fois (le défaut du 04/10).
    """
    event_id = _palier_du_dans_7_jours()
    envois = []
    garde = threading.Lock()

    def faux_module(date=None, dry_run=False):
        maintenant = datetime.now(timezone.utc).isoformat()
        for palier_row in db.get_paliers_a_envoyer(maintenant):
            time.sleep(0.05)                  # le temps de « poster »
            with garde:
                envois.append(palier_row["id"])
            db.marquer_palier_envoye(palier_row["id"])
        return True

    with patch.dict(main.MODULES, {"lancements": faux_module}, clear=True):
        threads = [
            threading.Thread(target=main.executer_module, args=("lancements",))
            for _ in range(2)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)

    assert len(envois) == 1, f"rappel 7j posté {len(envois)} fois : {envois}"

    # Et la trace en BDD doit elle aussi être unique (c'est ce que le
    # contrôle d'audit du 03/10 comptait).
    messages = db.get_messages_par_event(event_id)
    rappels_7j = [m for m in messages if m["palier"] == "7j"]
    assert len(rappels_7j) <= 1