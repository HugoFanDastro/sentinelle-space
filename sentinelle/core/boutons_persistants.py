"""Socle des boutons persistants routés uniquement par `on_interaction`.

`discord.py` enregistre automatiquement dans son `ViewStore` toute vue
passée à `send_message(view=...)`. Sans `is_dispatchable=False`, un clic
peut donc appeler le callback de la vue ET `router_composant` : deux ACK
concurrents, dont le second échoue en 40060 « interaction already
acknowledged ». Le quiz avait déjà ce garde-fou ; ce socle l'étend aux
autres panneaux persistants (tickets, rôles, boutique, saisons, événements)
qui sont tous présents dans `commandes.vues_persistantes()`.
"""

from __future__ import annotations

import discord


class BoutonPersistant(discord.ui.Button):
    """Bouton dont `on_interaction` est l'unique route de dispatch."""

    def is_dispatchable(self) -> bool:
        return False
