"""Le bot Discord : mots déclencheurs dans le chat, commandes, lien avec l'interface web."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import discord
from aiohttp import web
from discord import app_commands

from . import panel
from .auth import Signer
from .config import Config
from .link import PlayOutcome, VoicePresence
from .player import Players, SourceFactory, opus_file_source
from .store import Sound, SoundStore
from .triggers import normalize
from .web import create_app, start_web

log = logging.getLogger(__name__)

# Voir les salons, s'y connecter, y parler ; réagir aux messages (retour d'erreur) ;
# écrire dans un salon (panneau de boutons).
INVITE_PERMISSIONS = discord.Permissions(
    view_channel=True,
    connect=True,
    speak=True,
    add_reactions=True,
    read_message_history=True,
    send_messages=True,
)

# Délai avant de réécrire les panneaux : plusieurs changements rapprochés n'en font qu'un.
PANEL_REFRESH_DELAY_S = 2.0

REACTIONS = {
    PlayOutcome.NOT_IN_VOICE: "🔇",
    PlayOutcome.NO_PERMISSION: "🚫",
    PlayOutcome.CHANNEL_FULL: "🚫",
    PlayOutcome.QUEUE_FULL: "⏳",
}


class SoundboardBot(discord.Client):
    def __init__(
        self,
        config: Config,
        store: SoundStore,
        signer: Signer,
        *,
        source_factory: SourceFactory = opus_file_source,
    ) -> None:
        intents = discord.Intents.none()
        intents.guilds = True
        intents.voice_states = True  # savoir dans quel salon vocal se trouve l'auteur
        intents.guild_messages = True
        intents.message_content = True  # privilégié : à activer dans le portail développeur
        super().__init__(
            intents=intents,
            allowed_mentions=discord.AllowedMentions.none(),
            max_messages=None,
        )
        self.config = config
        self.store = store
        self.signer = signer
        self.players = Players(
            store=store,
            max_queue=config.max_queue,
            join_delay_s=config.join_delay_s,
            leave_delay_s=config.leave_delay_s,
            source_factory=source_factory,
            may_play=lambda sound, channel: not self._discreet_blocked(sound, channel),
        )
        self.tree = app_commands.CommandTree(self)
        self._stop_key = normalize(config.stop_word)
        self._web_runner: web.AppRunner | None = None
        self._panel_refresh: asyncio.Task[None] | None = None
        self._register_commands()

    # --- cycle de vie -------------------------------------------------------------------

    async def setup_hook(self) -> None:
        self._web_runner = await start_web(
            create_app(self.config, self.store, self.signer, self),
            self.config.host,
            self.config.port,
        )
        self.add_dynamic_items(panel.PlayButton, panel.StopButton)
        try:
            await self.tree.sync()
        except discord.HTTPException:
            log.exception("Enregistrement des commandes / impossible")

    async def close(self) -> None:
        if self._panel_refresh is not None:
            self._panel_refresh.cancel()
        await self.players.shutdown()
        runner, self._web_runner = self._web_runner, None
        if runner is not None:
            await runner.cleanup()
        await super().close()

    async def on_ready(self) -> None:
        served = [g.name for g in self.guilds if self.config.guild_allowed(g.id)]
        ignored = [g.name for g in self.guilds if not self.config.guild_allowed(g.id)]
        log.info("Connecté à Discord en tant que %s ; serveurs servis : %s", self.user, served)
        self.sounds_changed()  # un changement fait juste avant un redémarrage n'a pas été affiché
        if ignored:
            log.warning("Serveurs ignorés (absents de SOUNDBOARD_GUILD_IDS) : %s", ignored)
        if not served and self.application_id:
            log.warning(
                "Le bot n'est sur aucun serveur. Lien d'invitation : %s",
                discord.utils.oauth_url(
                    self.application_id,
                    permissions=INVITE_PERMISSIONS,
                    scopes=("bot", "applications.commands"),
                ),
            )

    # --- commandes ----------------------------------------------------------------------

    def _register_commands(self) -> None:
        @self.tree.command(
            name="soundboard",
            description="Ouvre l'interface web du soundboard (lien personnel).",
        )
        @app_commands.guild_only()
        @app_commands.guild_install()
        async def soundboard(interaction: discord.Interaction) -> None:
            await self._send_login_link(interaction)

        @self.tree.command(name="stop", description="Coupe le son en cours et vide la file d'attente.")
        @app_commands.guild_only()
        @app_commands.guild_install()
        async def stop(interaction: discord.Interaction) -> None:
            stopped = interaction.guild_id is not None and self.players.stop(interaction.guild_id)
            await interaction.response.send_message(
                "Son coupé." if stopped else "Rien n'est en cours de lecture.", ephemeral=True
            )

        @self.tree.command(name="son", description="Joue un son dans ton salon vocal.")
        @app_commands.describe(nom="Nom du son ou mot déclencheur")
        @app_commands.guild_only()
        @app_commands.guild_install()
        async def son(interaction: discord.Interaction, nom: str) -> None:
            sound = self.store.get(nom) or self._find_sound(nom)
            if sound is None or self.config.hidden_from(sound, interaction.user.id):
                await interaction.response.send_message(
                    f"Aucun son ne s'appelle « {nom} ».", ephemeral=True
                )
                return
            await panel.play_from_interaction(interaction, sound.id, ack=f"▶ {sound.name}")

        @son.autocomplete("nom")
        async def son_autocomplete(
            interaction: discord.Interaction, current: str
        ) -> list[app_commands.Choice[str]]:
            needle = normalize(current)
            return [
                app_commands.Choice(name=f"{sound.name} ({sound.trigger})"[:100], value=sound.id)
                for sound in self.store.all()
                if (needle in normalize(sound.name) or needle in sound.trigger_key)
                and not self.config.hidden_from(sound, interaction.user.id)
            ][:25]

        @self.tree.command(
            name="panneau",
            description="Pose ici le panneau de boutons du soundboard (il se met à jour tout seul).",
        )
        @app_commands.guild_only()
        @app_commands.guild_install()
        async def panneau(interaction: discord.Interaction) -> None:
            if not (interaction.permissions.manage_guild or self._is_owner(interaction.user.id)):
                await interaction.response.send_message(
                    "Seuls les gestionnaires du serveur et les propriétaires du bot peuvent "
                    "poser le panneau.",
                    ephemeral=True,
                )
                return
            await self._place_panel(interaction)

    def _is_owner(self, user_id: int) -> bool:
        """Propriétaire de l'application Discord, ou membre de l'équipe qui la détient."""
        application = self.application
        if application is None:
            return False
        if application.team is not None:
            return any(member.id == user_id for member in application.team.members)
        return application.owner.id == user_id

    def _find_sound(self, text: str) -> Sound | None:
        key = normalize(text)
        for sound in self.store.all():
            if key in (sound.trigger_key, normalize(sound.name)):
                return sound
        return None

    async def _place_panel(self, interaction: discord.Interaction) -> None:
        guild_id, channel = interaction.guild_id, interaction.channel
        if guild_id is None or channel is None or not self.config.guild_allowed(guild_id):
            await interaction.response.send_message(
                "Ce serveur n'est pas autorisé à utiliser ce bot.", ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=True)
        previous = self.store.panels().get(guild_id)
        try:
            # Même salon : on réécrit en place. Autre salon : nouveau panneau, l'ancien est retiré.
            reuse = previous[1] if previous and previous[0] == channel.id else []
            message_ids = await panel.render(channel, self._panel_sounds(), reuse)
        except discord.Forbidden:
            await interaction.followup.send(
                "Je n'ai pas le droit d'écrire ici : donne-moi « Voir le salon » et « Envoyer des "
                "messages » dans ce salon, puis relance `/panneau`.",
                ephemeral=True,
            )
            return
        self.store.set_panel(guild_id, channel.id, message_ids)
        if previous and previous[0] != channel.id:
            await self._remove_messages(previous[0], previous[1])
        await interaction.followup.send(
            "Panneau en place. Il suivra tout seul les sons ajoutés, renommés ou supprimés.",
            ephemeral=True,
        )

    async def _remove_messages(self, channel_id: int, message_ids: list[int]) -> None:
        channel = self.get_channel(channel_id)
        if channel is None:
            return
        for message_id in message_ids:
            try:
                await channel.get_partial_message(message_id).delete()
            except discord.HTTPException:
                pass

    async def _refresh_panels(self) -> None:
        await asyncio.sleep(PANEL_REFRESH_DELAY_S)
        for guild_id, (channel_id, message_ids) in self.store.panels().items():
            channel = self.get_channel(channel_id)
            if channel is None:
                continue  # salon supprimé ou bot retiré : le panneau reviendra avec `/panneau`
            try:
                kept = await panel.render(channel, self._panel_sounds(), message_ids)
            except discord.HTTPException as exc:
                log.warning("Panneau du serveur %s non mis à jour : %s", guild_id, exc)
                continue
            if kept != message_ids:
                self.store.set_panel(guild_id, channel_id, kept)

    async def _send_login_link(self, interaction: discord.Interaction) -> None:
        if interaction.guild_id is None or not self.config.guild_allowed(interaction.guild_id):
            await interaction.response.send_message(
                "Ce serveur n'est pas autorisé à utiliser ce bot.", ephemeral=True
            )
            return
        user = interaction.user
        url = self.signer.login_url(self.config.public_url, uid=str(user.id), name=user.display_name)
        view = discord.ui.View()
        view.add_item(discord.ui.Button(label="Ouvrir le soundboard", url=url))
        await interaction.response.send_message(
            "Voici ton lien personnel, valable 10 minutes. Ne le partage pas : il ouvre "
            "l'interface à ton nom.",
            view=view,
            ephemeral=True,
        )

    # --- mots déclencheurs --------------------------------------------------------------

    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or message.guild is None:
            return
        if not self.config.guild_allowed(message.guild.id):
            return
        key = normalize(message.content)
        if not key:
            return

        if self._stop_key and key == self._stop_key:
            if self.players.stop(message.guild.id):
                await self._react(message, "🛑")
            return

        sound = self.store.match(key)
        if sound is None or self.config.hidden_from(sound, message.author.id):
            return
        voice = getattr(message.author, "voice", None)
        outcome = self.request_play(sound, voice.channel if voice else None)
        # On ne commente que les demandes explicites (message égal au mot) : un mot repéré
        # au milieu d'une phrase ne doit pas couvrir le chat de réactions.
        if outcome in REACTIONS and key == sound.trigger_key:
            await self._react(message, REACTIONS[outcome])

    async def _react(self, message: discord.Message, emoji: str) -> None:
        try:
            await message.add_reaction(emoji)
        except discord.HTTPException:
            pass  # pas le droit de réagir, ou message déjà supprimé : sans importance

    def request_play(self, sound: Sound, channel: Any) -> PlayOutcome:
        """Met le son en attente pour ce salon vocal (ou dit pourquoi c'est impossible)."""
        if channel is None or channel.type is not discord.ChannelType.voice:
            return PlayOutcome.NOT_IN_VOICE
        me = channel.guild.me
        if me is None:
            return PlayOutcome.OFFLINE
        permissions = channel.permissions_for(me)
        if not (permissions.view_channel and permissions.connect and permissions.speak):
            return PlayOutcome.NO_PERMISSION
        if (
            channel.user_limit
            and len(channel.voice_states) >= channel.user_limit
            and not permissions.move_members
        ):
            return PlayOutcome.CHANNEL_FULL
        if self._discreet_blocked(sound, channel):
            return PlayOutcome.DISCREET
        if not self.players.for_guild(channel.guild).enqueue(sound, channel):
            return PlayOutcome.QUEUE_FULL
        return PlayOutcome.OK

    # --- sons discrets ------------------------------------------------------------------

    def _discreet_blocked(self, sound: Sound, channel: Any) -> bool:
        """Un son discret ne part pas dans un salon où se trouve une personne à qui le cacher."""
        if not sound.discreet:
            return False
        return any(uid in channel.voice_states for uid in self.config.discreet_user_ids)

    def _panel_sounds(self) -> list[Sound]:
        # Le panneau est vu de tout le serveur : les sons discrets n'y figurent jamais.
        return [sound for sound in self.store.all() if not sound.discreet]

    async def on_voice_state_update(self, member: Any, before: Any, after: Any) -> None:
        """Coupe un son discret dès qu'une personne à qui le cacher entre dans le salon."""
        if member.id not in self.config.discreet_user_ids or after.channel is None:
            return
        arrived = after.channel
        if self.players.drop(
            arrived.guild.id, lambda sound, channel: sound.discreet and channel.id == arrived.id
        ):
            log.info("Son discret coupé : une personne désignée a rejoint « %s »", arrived.name)

    # --- côté interface web (protocole BotLink) -----------------------------------------

    def _voice_channel_of(self, user_id: str) -> Any:
        if not user_id.isdigit():
            return None
        uid = int(user_id)
        for guild in self.guilds:
            if not self.config.guild_allowed(guild.id):
                continue
            for channel in guild.voice_channels:
                if uid in channel.voice_states:
                    return channel
        return None

    def status(self) -> dict[str, Any]:
        ready = self.is_ready() and not self.is_closed()
        return {
            "ready": ready,
            "name": self.user.display_name if self.user else None,
            "guilds": sorted(g.name for g in self.guilds if self.config.guild_allowed(g.id)),
        }

    def voice_of(self, user_id: str) -> VoicePresence | None:
        channel = self._voice_channel_of(user_id)
        if channel is None:
            return None
        return VoicePresence(guild=channel.guild.name, channel=channel.name)

    def play_for(self, sound: Sound, user_id: str) -> PlayOutcome:
        if not self.is_ready() or self.is_closed():
            return PlayOutcome.OFFLINE
        return self.request_play(sound, self._voice_channel_of(user_id))

    def sounds_changed(self) -> None:
        if self._panel_refresh is not None and not self._panel_refresh.done():
            self._panel_refresh.cancel()
        self._panel_refresh = asyncio.create_task(self._refresh_panels())

    def stop_for(self, user_id: str) -> bool:
        channel = self._voice_channel_of(user_id)
        return channel is not None and self.players.stop(channel.guild.id)
