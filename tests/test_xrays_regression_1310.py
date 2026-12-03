"""
Sentinelle Spatiale · Le module aurores plantait à CHAQUE cycle (11-13/10)

Constat réel (prod, journalctl du 14/10 21:30 : « Le module aurores a
planté : '>' not supported between instances of 'str' and
'datetime.datetime' ») : depuis la refactorisation du 11/10 (commit
ca98ee7 « parseur SWPC X-rays robuste »), fetch_xrays() renvoyait les
lignes JSON BRUTES de SWPC — time_tag en CHAÎNE, sans filtre canal
0.1-0.8nm — et la détection aval (devenue pic_eruption_courant le
04/11) d'une chaîne à un curseur datetime
datetime chargé de source_state (m["time_tag"] > depuis).

Le commit du 11/10 n'a pas été vu par ses propres tests : ils mockaient
des dicts DÉJÀ normalisés {"time_tag": datetime, "flux": float}, donc
si l'on mocke la fonction EN AMONT du parse, le bug passait au travers.
Le test ci-dessous mocke le JSON SWPC comme il sort VRAIMENT de
services.swpc.noaa.gov (time_tag chaîne + 2 canaux), puis appelle
fetch_xrays : c'est le parse qui doit normaliser.
"""

from datetime import datetime, timedelta, timezone

import pytest

from sentinelle.modules.aurores import aurores_service as asv


# Lignes JSON EXACTES comme SWPC les sert (2 canaux entrelacés,
# time_tag en chaîne ISO avec 'Z' final).
_maintenant = datetime.now(timezone.utc)
_SWPC_BRUT = [
    {"time_tag": _maintenant.strftime("%Y-%m-%dT%H:%M:%S.000Z"), "flux": 3.1e-7,
     "observed_flux": "3.1e-07", "energy": "0.05-0.4nm"},
    {"time_tag": _maintenant.strftime("%Y-%m-%dT%H:%M:%S.000Z"), "flux": 7.8e-7,
     "observed_flux": "7.8e-07", "energy": "0.1-0.8nm"},
    {"time_tag": (_maintenant + timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
     "flux": 3.2e-7, "observed_flux": "3.2e-07", "energy": "0.05-0.4nm"},
    {"time_tag": (_maintenant + timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
     "flux": 2.4e-4, "observed_flux": "2.4e-04", "energy": "0.1-0.8nm"},
]


def test_fetch_xrays_normalise_les_lignes_swpc_brutes(monkeypatch):
    """fetch_xrays doit renvoyer time_tag=datetime aware + flux=float,
    canal 0.1-0.8nm ONLY — c'est le contrat d'avant le 11/10."""
    monkeypatch.setattr(
        asv, "_requete_flux_json_robuste",
        lambda url, timeout, label: list(_SWPC_BRUT),
    )
    mesures = asv.fetch_xrays()
    assert len(mesures) == 2, "les lignes de l'AUTRE canal (0.05-0.4nm) doivent être filtrées"
    m = mesures[-1]
    assert isinstance(m["time_tag"], datetime)
    assert m["time_tag"].tzinfo is not None          # aware (§5 : jamais naïf vs aware)
    assert abs(m["flux"] - 2.4e-4) < 1e-12           # float réel, pas str


def test_pic_eruption_courant_survit_aux_mesures_datetime():
    """Le scénario de prod exact (fix 13/10, réaligné le 04/11 sur le
    contrat pic_eruption_courant) : mesures de fetch_xrays — time_tag
    datetime — avalées par la détection. Avant fix : TypeError
    '>' str vs datetime.
    (Le premier test du fichier vérifie déjvi la normalisation en amont ;
    celui-ci garde le garde-fou en aval.)"""
    eruption = asv.pic_eruption_courant(
        [{"time_tag": datetime.now(timezone.utc), "flux": 2.4e-4}],
    )
    assert eruption is not None
    assert eruption["classe"].startswith("X")


def test_pic_eruption_courant_recoit_des_lignes_brutes_plante_plus(monkeypatch):
    """Garde-fou du bug réel : si la chaîne de fetch redevient brute,
    ce test DOIT échouer (le parse aval ne doit pas revervoir des str)."""
    monkeypatch.setattr(
        asv, "_requete_flux_json_robuste",
        lambda url, timeout, label: list(_SWPC_BRUT),
    )
    mesures = asv.fetch_xrays()
    eruption = asv.pic_eruption_courant(mesures)
    # 2.4e-4 = classe X2.4 → pic identifié ; la vieille comparaison au
    # curseur (ancien detecter) n'a PAS levé de TypeError (time_tag
    # est bien un datetime) — le maximum de la fenêtre est à nouveau
    # trié sans crash.
    assert eruption and eruption["classe"].startswith("X")
