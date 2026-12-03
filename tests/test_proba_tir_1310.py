"""
Sentinelle Spatiale · Le champ « Probabilité de tir » manquait sur
certains lancements

Retour 13/10 : « Ce matin, elle y était sur ce lancement là (Dragon
CRS-2 SpX-35, 99 %), mais pas sur celui de Starlink Group 15-25 ».

Cause : `probability` LL2 vaut souvent null tant que le tir est éloigné
(ils la publient ~3-5 jours avant), et la factory n'ajoutait le field
QUE si weather_prob est fourni → fiches inégales. Le champ est désormais
toujours présent, « Pas encore communiquée » tant que LL2 n'a rien.

Et OUI la probabilité est DYNAMIQUE entre les paliers : à chaque
`*/10`, `cles_suivies` inclut weather_prob (fiche mise à jour), et
chaque palier J-7/J-1/T-15 relit construire_embed au moment de son
envoi → chaque message reflète la valeur de son instant.
"""

from sentinelle.modules.lancements.launch_service import construire_embed
from sentinelle.core import embed_templates as et


_LAISON_BASE = {
    "mission_name": "Falcon 9 Block 5 | Starlink Group 15-25",
    "rocket": "Falcon 9 Block 5",
    "payload": "Starlink Group 15-25",
    "launch_site": "Vandenberg SFB",
    "orbit": "LEO",
    "operator": "SpaceX",
    "net_utc": "2026-10-13T01:00:00Z",
    "window_start": "2026-10-12T23:00:00Z",
    "window_end": "2026-10-13T03:00:00Z",
    "sous_categorie": "spacex",
}


def _proba_payload(proba):
    l = dict(_LAISON_BASE)
    if proba is not None:
        l["weather_prob"] = proba
    return construire_embed(l)


def _field_proba(payload):
    for f in payload.get("fields", []):
        if f.get("name") == "🎯 Probabilité de tir":
            return f.get("value")
    return None


def test_la_proba_apparait_meme_sans_valeur_ll2():
    """Le grief exact : la fiche Starlink doit avoir le champ, avec un
    libellé honnête tant que LL2 n'a pas de valeur."""
    assert _field_proba(_proba_payload(None)) == "Pas encore communiquée"


def test_la_proba_connue_est_affichee_telle_quelle():
    assert _field_proba(_proba_payload("99 %")) == "99 %"


def test_le_libelle_est_uniforme_sur_tous_les_lancements():
    """La factory seule : impossible de construire un lancement sans le
    champ (non-régression au niveau de la maquette)."""
    builder = et.launch_embed(
        mission_name="x", rocket="R", payload="P",
        launch_site="S", orbit="O", operator="Op",
    )
    payload = builder.to_dict()
    valeurs = [f["name"] for f in payload["fields"]]
    assert "🎯 Probabilité de tir" in valeurs
