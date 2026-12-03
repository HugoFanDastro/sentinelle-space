"""Libellés lisibles des traces publiques (`posted_messages`).

Les copies envoyées sur le serveur communautaire sont stockées avec des
valeurs techniques préfixées par `public:` :

  - `webhook_utilise = public:<salon>` ;
  - `palier = public:<palier>`.

Ces préfixes servent au routage et à l'anti-doublon, jamais à l'affichage.
Ce module est la source unique des libellés destinés aux lecteurs.
"""

from __future__ import annotations

#: Salons publics : clé = suffixe de `public:<salon>`.
SALONS_PUBLICS = {
    "lancements": "lancements",
    "eclipses": "éclipses",
    "meteores": "météores",
    "cometes": "comètes",
    "missions": "missions",
    "apod": "APOD",
    "anecdotes": "anecdotes",
    "recap": "récaps",
    "alertes": "alertes",
    "detections": "détections",
    "niveaux": "niveaux",
    "logs": "logs",
}

#: Paliers publics générés par les modules actuels.
#: Les clés correspondent au suffixe de `public:<palier>`.
PALIERS_PUBLICS = {
    "message": "Publication publique",
    "1an": "Annonce un an avant",
    "1mois": "Annonce un mois avant",
    "30j": "Annonce à J-30",
    "10j": "Annonce à J-10",
    "7j": "Annonce à J-7",
    "matin": "Annonce du matin (nuit à venir)",
    "3j": "Rappel à J-3",
    "1j": "Annonce de la veille",
    "1h": "Rappel à 1 heure",
    "T-15min": "Rappel à 15 minutes",
    "report": "Horaire du lancement modifié",
    "resultat": "Résultat du lancement",
    "maj": "Mise à jour",
    "detection": "Nouvelle détection",
    "alerte": "Alerte",
    "paquet": "Nouvelles exoplanètes",
    "news": "Actualité de mission",
    "approche": "Approche détectée",
}


def _suffixe_public(valeur: str | None) -> str:
    """Retire le préfixe technique `public:` s'il est présent."""
    texte = str(valeur or "").strip()
    if texte.startswith("public:"):
        return texte.split(":", 1)[1]
    return texte


def libelle_salon_public(valeur: str | None) -> str:
    """Nom lisible d'un salon public, avec ou sans préfixe `public:`."""
    suffixe = _suffixe_public(valeur)
    return SALONS_PUBLICS.get(suffixe, suffixe.replace("_", " ") or "salon public")


def libelle_palier_public(valeur: str | None) -> str:
    """Texte lisible d'un palier public, avec ou sans préfixe `public:`.

    Un palier inconnu reste générique : on n'invente pas sa signification.
    """
    suffixe = _suffixe_public(valeur)
    return PALIERS_PUBLICS.get(suffixe, "Publication publique")
