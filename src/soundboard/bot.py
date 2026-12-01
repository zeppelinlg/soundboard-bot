"""Le bot Discord : mots déclencheurs dans le chat, commandes, lien avec l'interface web."""

from __future__ import annotations

import logging
from typing import Any

import discord
from aiohttp import web
from discord import app_commands

from .auth import Signer
from .config import Config
from .link import PlayOutcome, VoicePresence
from .player import Players, SourceFactory, opus_file_source
from .store import Sound, SoundStore
from .triggers import normalize
from .web import create_app, start_web

log = logging.getLogger(__name__)

# Voir les salons, s'y connecter, y parler ; réagir aux messages (retour d'erreur).
INVITE_PERMISSIONS = discord.Permissions(
    view_channel=True, connect=True, speak=True, add_reactions=True, read_message_history=True
)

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
        )
        self.tree = app_commands.CommandTree(self)
        self._stop_key = normalize(config.stop_word)
        self._web_runner: web.AppRunner | None = None
        self._register_commands()

    # --- cycle de vie -------------------------------------------------------------------

    async def setup_hook(self) -> None:
        self._web_runner = await start_web(
            create_app(self.config, self.store, self.signer, self),
            self.config.host,
            self.config.port,
        )
        try:
            await self.tree.sync()
        except discord.HTTPException:
            log.exception("Enregistrement des commandes / impossible")

    async def close(self) -> None:
        await self.players.shutdown()
        runner, self._web_runner = self._web_runner, None
        if runner is not None:
            await runner.cleanup()
        await super().close()

    async def on_ready(self) -> None:
        served = [g.name for g in self.guilds if self.config.guild_allowed(g.id)]
        ignored = [g.name for g in self.guilds if not self.config.guild_allowed(g.id)]
        log.info("Connecté à Discord en tant que %s ; serveurs servis : %s", self.user, served)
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
        if sound is None:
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
        if not self.players.for_guild(channel.guild).enqueue(sound, channel):
            return PlayOutcome.QUEUE_FULL
        return PlayOutcome.OK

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

    def stop_for(self, user_id: str) -> bool:
        channel = self._voice_channel_of(user_id)
        return channel is not None and self.players.stop(channel.guild.id)
