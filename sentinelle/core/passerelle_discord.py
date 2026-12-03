"""
🛰️ SENTINELLE SPATIALE — Passerelle discord.py (jour J uniquement)

Le bot nominal est 100 % webhooks : il ne peut ni purger des salons ni
recevoir un clic de bouton. Cette passerelle ajoute, pour le démarrage
officiel uniquement, une petite connexion gateway discord.py qui :

  1. purge les salons publics (jour J) ;
  2. publie le message inaugural (bouton 🚀 LANCER LA MISSION) ;
  3. attend le clic (une seule fois — bouton désactivé après).

Sans DISCORD_TOKEN dans le .env, cette passerelle n'est JAMAIS instanciée
et le bot tourne exactement comme avant (webhooks seuls).
"""

import asyncio
import logging
from datetime import timedelta

import discord

from sentinelle.core.config import config

logger = logging.getLogger("passerelle_discord")


def _log_tache_morte(tache: asyncio.Task) -> None:
    """Le task du client (token invalide, réseau…) ne doit pas mourir
    en silence : l'exception serait sinon levée au wait_until_ready."""
    if tache.cancelled():
        return
    exc = tache.exception()
    if exc:
        logger.error("❌ Connexion gateway interrompue : %s", exc)


class PasserelleDiscord:
    """Mini-client gateway pour l'inauguration (aucun cron, aucune commande).

    Le clic sur le bouton inaugural est géré UNIQUEMENT par la vue du
    message (VueInauguration) : aucun handler on_interaction global, donc
    zéro double-dispatch.
    """

    def __init__(self):
        self._client: discord.Client | None = None
        self._tache_client: asyncio.Task | None = None
        self._feu_vert: asyncio.Event | None = None
        self._clic_recu = False

    # ── Cycle de vie du client ───────────────────────────────────

    def _creer_client(self) -> discord.Client:
        intents = discord.Intents.none()  # ni messages, ni membres : minimal
        client = discord.Client(intents=intents)

        @client.event
        async def on_ready():
            logger.info("🛰️  Passerelle connectée : %s", client.user)

        return client

    async def _demarrer_client(self) -> discord.Client:
        """Connecte le client gateway (une seule instance, réutilisée).

        Fix 01/10 (jour J RÉEL) : l'ancien code appelait wait_until_ready()
        immédiatement après create_task — course temporelle : l'Event
        interne `_ready` du client n'existe qu'APRÈS login() ; si le
        wait gagnait la course → AttributeError « _MissingSentinel » →
        purge impossible + crash du service en boucle systemd.
        On sonde is_ready() (sûr, gère MISSING) avec garde-moufles :
        tâche morte (token invalide, réseau) → erreur CLAIRE ; 60 s sans
        ready → timeout explicite.
        """
        if self._client and not self._client.is_closed():
            client = self._client          # déjà en cours de connexion
        else:
            client = self._client = self._creer_client()
            self._tache_client = asyncio.create_task(
                client.start(config.DISCORD_TOKEN)
            )
            self._tache_client.add_done_callback(_log_tache_morte)

        for _ in range(600):               # 60 s max (600 × 0,1 s)
            if client.is_ready():
                return client
            if self._tache_client.done():
                exc = self._tache_client.exception()
                self._client = None
                raise RuntimeError(
                    f"Connexion gateway Discord impossible : {exc} "
                    "(token invalide ou réseau coupé ?)"
                )
            await asyncio.sleep(0.1)
        self._client = None
        raise TimeoutError("Gateway Discord toujours pas prête après 60 s")

    async def fermer(self) -> None:
        """Ferme la connexion gateway (fin du jour J)."""
        if self._client and not self._client.is_closed():
            await self._client.close()
        self._client = None
        self._tache_client = None

    # ── Helpers serveur / salon ──────────────────────────────────

    async def _guild(self) -> discord.Guild:
        client = await self._demarrer_client()
        guild = client.get_guild(config.DISCORD_GUILD_ID)
        if guild is None:
            guild = await client.fetch_guild(config.DISCORD_GUILD_ID)
        if guild is None:
            raise RuntimeError(
                f"Serveur {config.DISCORD_GUILD_ID} introuvable — le bot est-il "
                "invité sur le serveur ? (oauth2 → scope bot)"
            )
        return guild

    async def _salon_par_webhook(self, categorie: str):
        """Retrouve le salon Discord derrière le webhook d'une catégorie."""
        client = await self._demarrer_client()
        url = config.get_webhook(categorie)
        webhook_id = int(url.rstrip("/").split("/")[-2])
        webhook = await client.fetch_webhook(webhook_id)
        salon = client.get_channel(webhook.channel_id)
        if salon is None:
            salon = await client.fetch_channel(webhook.channel_id)
        return salon

    # ── 1. Purge des salons ──────────────────────────────────────

    async def purger_salon(self, categorie: str) -> int:
        """Supprime TOUS les messages d'un salon (bulk si < 14 jours)."""
        from discord.utils import utcnow

        salon = await self._salon_par_webhook(categorie)
        if not isinstance(salon, discord.TextChannel):
            logger.warning("'%s' n'est pas un salon textuel — purge ignorée", categorie)
            return 0

        limite_bulk = utcnow() - timedelta(days=14)
        nb = 0
        while True:
            # Bulk delete : tout ce qui a moins de 14 jours (par lots de 100)
            recents = [
                m async for m in salon.history(limit=100)
                if m.created_at > limite_bulk
            ]
            if recents:
                await salon.delete_messages(recents)
                nb += len(recents)
                continue
            # Au-delà de 14 jours : suppression une à une (webhooks non datés)
            vieux = [m async for m in salon.history(limit=100)]
            if not vieux:
                break
            for m in vieux:
                try:
                    await m.delete()
                    nb += 1
                except discord.NotFound:
                    pass
        return nb

    # ── 2. Message inaugural + bouton ────────────────────────────

    async def publier_inauguration(self, salon_id, embed: dict) -> str | None:
        """Poste le message inaugural avec bouton ; retourne son ID."""
        client = await self._demarrer_client()
        salon = client.get_channel(int(salon_id)) or await client.fetch_channel(int(salon_id))
        vue = VueInauguration(self)
        message = await salon.send(embed=discord.Embed.from_dict(embed), view=vue)
        logger.info("📢 Message inaugural publié dans #%s", salon.name)
        return str(message.id)

    # ── 3. Attente du feu vert ───────────────────────────────────

    async def attendre_feu_vert(self, timeout: float | None = None) -> None:
        """Bloque jusqu'au clic sur le bouton (retour immédiat si déjà clic)."""
        if self._clic_recu:
            return
        self._feu_vert = asyncio.Event()
        await asyncio.wait_for(self._feu_vert.wait(), timeout=timeout)

    def marquer_feu_vert(self) -> None:
        """Appelé par la vue quand le bouton est pressé."""
        self._clic_recu = True
        if self._feu_vert:
            self._feu_vert.set()


class VueInauguration(discord.ui.View):
    """La vue du message inaugural : un bouton, une seule mission.

    Toute la logique de clic vit ici (pas de handler global) : le clic
    grave l'état 'lancée' en BDD, désactive le bouton sur Discord puis
    lève le feu vert.
    """

    def __init__(self, passerelle: PasserelleDiscord):
        super().__init__(timeout=None)  # le bouton reste actif des heures
        self.passerelle = passerelle

    @discord.ui.button(
        label="LANCER LA MISSION", emoji="🚀",
        style=discord.ButtonStyle.success,
    )
    async def lancer(self, interaction: discord.Interaction, button: discord.ui.Button):
        from sentinelle.core import lancement_officiel as lo
        from sentinelle.core.lancement_officiel import (
            _graver_mission_lancee,
            construire_embed_mission_lancee,
            mission_deja_lancee,
        )

        # P08 : même un ancien message inaugural encore présent ne doit
        # plus pouvoir graver un état ni relancer un cycle. Le bouton est
        # neutralisé au niveau du callback, pas seulement au démarrage.
        if lo.PROTOCOLE_NEUTRALISE:
            await interaction.response.send_message(
                "Protocole d'inauguration neutralisé : la mission est déjà "
                "en service. Aucun salon ni événement n'a été modifié.",
                ephemeral=True,
            )
            return

        if mission_deja_lancee() or self.passerelle._clic_recu:
            # Double-clic / re-press after the fact : ignorer silencieusement
            await interaction.response.defer()
            return

        # 1. Graver l'état AVANT toute réponse : même si le processus
        #    crashe juste après, l'inauguration ne se rejouera jamais.
        _graver_mission_lancee(str(interaction.message.id))

        # 2. Désactiver le bouton (plus jamais re-cliquable) + libeller.
        button.disabled = True
        button.label = "MISSION LANCÉE"
        button.style = discord.ButtonStyle.secondary
        self.stop()

        # 3. L'embed passe aussi en mode « mission lancée » : le texte
        #    « le réseau attend VOTRE feu vert » n'a plus de sens ici.
        #    Un échec d'édition ne doit jamais perdre le feu vert : repli
        #    sur l'endpoint d'édition direct du message, puis on continue.
        try:
            await interaction.response.edit_message(
                embed=discord.Embed.from_dict(construire_embed_mission_lancee()),
                view=self,
            )
        except discord.HTTPException as exc:
            logger.error("❌ Édition via l'interaction impossible : %s", exc)
            try:
                await interaction.message.edit(
                    embed=discord.Embed.from_dict(construire_embed_mission_lancee()),
                    view=self,
                )
            except discord.HTTPException as exc2:
                logger.error("❌ Message inaugural non édité : %s (le bouton reste désactivé)", exc2)

        # 4. Lever le feu vert → la suite du protocole reprend.
        self.passerelle.marquer_feu_vert()
        logger.info("🚀 Feu vert reçu — la mission commence")


# Instance unique importable : `from sentinelle.core.passerelle_discord import passerelle`
passerelle = PasserelleDiscord()
