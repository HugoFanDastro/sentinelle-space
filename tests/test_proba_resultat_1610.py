"""
🎯 Le champ « Probabilité de tir » ne s'affiche PLUS sur les messages de
RESULTAT (succès / échec) — retour 16/10, screenshot du résultat USSF-481
(16/10 06h20) : le champ y disait « Pas encore communiquée » sur un froid
« Lancement réussi », absurde (le tir est FAIT : la probabilité n'a plus
de sens) ET faux (LL2 n'a jamais communiqué de proba pour cette mission
militaire ; elle restera « Pas encore communiquée » jusqu'au bout).

Cause : construire_embed_resultat ne passe pas de weather_prob, et le
template launch_embed (retour 13/10 : champ sur TOUS les lancements)
posait son fallback partout. Fix : paramètre result=True → champ retiré.
Les fiches normales (annonce, paliers, report) le conservent inchangées.
"""

from sentinelle.modules.lancements.launch_service import (
    construire_embed,
    construire_embed_resultat,
)
from sentinelle.core.embed_templates import launch_embed


def _lancement() -> dict:
    return {
        "mission_name": "USSF-481",
        "rocket": "Falcon 9 Block 5",
        "payload": "USSF-481",
        "launch_site": "Vandenberg SFB, CA, USA",
        "orbit": "Orbite polaire",
        "operator": "SpaceX",
        "net_utc": "2026-10-16T00:01:00Z",
        "window_start": "2026-10-16T00:01:00Z",
        "window_end": "2026-10-16T00:01:00Z",
        "sous_categorie": "spacex",
        "patch": None,
        "image": None,
        "weather_prob": None,
    }


def _noms(payload: dict) -> list[str]:
    return [f["name"] for f in payload["fields"]]


def test_le_message_de_succes_naffiche_plus_la_proba():
    """Retour 16/10 : sur un « LANCEMENT RÉUSSI », la proba de tir ne
    veut plus rien dire — champ supprimé, même quand LL2 ne l'a jamais
    communiquée (cas USSF-481 : « Pas encore communiquée » absurde)."""
    payload = construire_embed_resultat(_lancement(), succes=True)
    assert "🎯 Probabilité de tir" not in _noms(payload)


def test_le_message_dechec_naffiche_plus_la_proba():
    payload = construire_embed_resultat(_lancement(), succes=False)
    assert "🎯 Probabilité de tir" not in _noms(payload)


def test_les_fiches_normales_conservent_le_champ():
    """Non-régression du retour 13/10 : les annonces / paliers / reports
    affichent toujours la proba (ou son fallback « Pas encore
    communiquée » tant que LL2 ne la publie pas)."""
    payload = construire_embed(_lancement(), palier=None)
    noms = _noms(payload)
    assert "🎯 Probabilité de tir" in noms
    valeur = next(f["value"] for f in payload["fields"]
                  if f["name"] == "🎯 Probabilité de tir")
    assert valeur == "Pas encore communiquée"


def test_au_niveau_du_template_result_est_vue_comme_absence():
    """Contrat au niveau template : result=True supprime le champ même si
    weather_prob est fourni (le résultat n'a jamais de météo future)."""
    b = launch_embed(
        mission_name="X", rocket="R", payload="P", launch_site="S",
        orbit="O", operator="Op", weather_prob="99 %", result=True,
    )
    assert "🎯 Probabilité de tir" not in [f[0] for f in b.fields]
