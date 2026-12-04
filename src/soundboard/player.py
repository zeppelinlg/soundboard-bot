"""Lecture dans les salons vocaux : une file d'attente par serveur.

Le bot ne reste jamais dans un salon : il entre, joue ce qui attend, puis repart.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import discord

from .store import Sound, SoundStore

log = logging.getLogger(__name__)

CONNECT_TIMEOUT_S = 10.0
ENCRYPTION_WAIT_S = 3.0
PLAYBACK_MARGIN_S = 15.0

SourceFactory = Callable[[Path], discord.AudioSource]
# Dernier contrôle juste avant de jouer : (son, salon) -> le son peut-il partir maintenant ?
MayPlay = Callable[[Sound, Any], bool]


def opus_file_source(path: Path) -> discord.AudioSource:
    """Les fichiers sont déjà en Opus : ffmpeg les dépaquette sans les réencoder."""
    return discord.FFmpegOpusAudio(str(path), codec="copy")


def _resolve(future: asyncio.Future[Exception | None], error: Exception | None) -> None:
    if not future.done():
        future.set_result(error)


@dataclass(frozen=True, slots=True)
class _Item:
    sound: Sound
    channel: Any  # discord.VoiceChannel


class GuildPlayer:
    """Joue les sons demandés sur un serveur, l'un après l'autre."""

    def __init__(
        self,
        guild: Any,
        *,
        store: SoundStore,
        max_queue: int,
        join_delay_s: float,
        leave_delay_s: float,
        source_factory: SourceFactory,
        may_play: MayPlay,
    ) -> None:
        self._guild = guild
        self._store = store
        self._max_queue = max_queue
        self._join_delay_s = join_delay_s
        self._leave_delay_s = leave_delay_s
        self._source_factory = source_factory
        self._may_play = may_play
        self._current: _Item | None = None
        self._queue: deque[_Item] = deque()
        self._wakeup = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._voice: Any = None  # discord.VoiceClient
        # Incrémenté par stop() : un son en cours de préparation s'aperçoit qu'il est annulé.
        self._generation = 0

    @property
    def active(self) -> bool:
        return self._task is not None and not self._task.done()

    def enqueue(self, sound: Sound, channel: Any) -> bool:
        """Met un son en attente ; False si la file est pleine."""
        if len(self._queue) >= self._max_queue:
            return False
        self._queue.append(_Item(sound, channel))
        self._wakeup.set()
        if not self.active:
            self._task = asyncio.create_task(self._run(), name=f"lecture-{self._guild.id}")
        return True

    def stop(self) -> bool:
        """Vide la file et coupe le son en cours ; False s'il n'y avait rien à arrêter."""
        if not self.active:
            return False
        self._generation += 1
        self._queue.clear()
        voice = self._voice
        if voice is not None and voice.is_playing():
            voice.stop()
        self._wakeup.set()
        return True

    def drop(self, unwanted: Callable[[Sound, Any], bool]) -> bool:
        """Retire de la file les sons désignés et coupe celui qui joue s'il en fait partie."""
        before = len(self._queue)
        self._queue = deque(item for item in self._queue if not unwanted(item.sound, item.channel))
        dropped = len(self._queue) != before
        current, voice = self._current, self._voice
        if current is not None and unwanted(current.sound, current.channel):
            if voice is not None and voice.is_playing():
                voice.stop()
            dropped = True
        return dropped

    async def shutdown(self) -> None:
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._queue.clear()
        await self._leave()

    async def _run(self) -> None:
        while True:
            while self._queue:
                item = self._queue.popleft()
                try:
                    await self._play(item)
                except Exception:
                    log.exception("Lecture de « %s » impossible", item.sound.name)
            # File vide : on laisse la fin du son arriver aux auditeurs (et une chance à un
            # son suivant d'enchaîner sans reconnexion), puis on quitte le salon.
            self._wakeup.clear()
            if self._leave_delay_s > 0:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._wakeup.wait(), self._leave_delay_s)
                if self._queue:
                    continue
            await self._leave()
            # Aucun `await` entre ce test et le retour : une demande arrivée pendant la
            # déconnexion est vue ici, et une demande ultérieure relancera une tâche.
            if not self._queue:
                return

    async def _play(self, item: _Item) -> None:
        generation = self._generation
        path = self._store.path(item.sound.id)
        if self._store.get(item.sound.id) is None or not path.is_file():
            return  # supprimé pendant qu'il attendait
        if not self._may_play(item.sound, item.channel):
            return  # son discret : quelqu'un à qui il doit rester caché est arrivé entre-temps

        voice, fresh = await self._join(item.channel)
        if fresh:
            await self._wait_until_audible(voice)
        if generation != self._generation:
            return  # stop() est passé pendant la connexion

        loop = asyncio.get_running_loop()
        finished: asyncio.Future[Exception | None] = loop.create_future()

        def after(error: Exception | None) -> None:
            # Appelé depuis le fil d'envoi audio de discord.py.
            loop.call_soon_threadsafe(_resolve, finished, error)

        source = self._source_factory(path)
        try:
            voice.play(source, after=after)
        except Exception:
            source.cleanup()
            raise
        self._current = item
        self._store.record_play(item.sound.id)

        timeout = item.sound.duration_ms / 1000 + PLAYBACK_MARGIN_S
        try:
            error = await asyncio.wait_for(finished, timeout)
        except TimeoutError:
            self._current = None
            log.warning("« %s » n'a pas fini dans le temps imparti : arrêt forcé", item.sound.name)
            voice.stop()
            return
        self._current = None
        if error is not None:
            log.warning("Lecture de « %s » interrompue : %s", item.sound.name, error)

    async def _join(self, channel: Any) -> tuple[Any, bool]:
        """Rend la connexion vocale vers `channel`, et si elle vient d'être établie."""
        voice = self._voice
        if voice is not None and voice.is_connected():
            if voice.channel.id == channel.id:
                return voice, False
            await self._leave()
        leftover = self._guild.voice_client
        if leftover is not None:
            await leftover.disconnect(force=True)
        self._voice = await channel.connect(timeout=CONNECT_TIMEOUT_S, reconnect=False, self_deaf=True)
        return self._voice, True

    async def _wait_until_audible(self, voice: Any) -> None:
        """Attend que le chiffrement de bout en bout (DAVE) soit établi avant d'émettre.

        `connect()` rend la main avant la fin de l'échange de clés : émettre tout de suite
        ferait perdre le début du son aux auditeurs. discord.py n'expose pas cet état
        publiquement, d'où la lecture prudente de `_connection` ; à défaut, on se contente
        du délai fixe.
        """
        loop = asyncio.get_running_loop()
        connection = getattr(voice, "_connection", None)
        deadline = loop.time() + ENCRYPTION_WAIT_S
        while connection is not None and loop.time() < deadline:
            if not getattr(connection, "dave_protocol_version", 0):
                break  # salon sans chiffrement de bout en bout
            if getattr(connection, "can_encrypt", True):
                break
            await asyncio.sleep(0.05)
        if self._join_delay_s > 0:
            await asyncio.sleep(self._join_delay_s)

    async def _leave(self) -> None:
        voice, self._voice = self._voice, None
        if voice is None:
            return
        try:
            await voice.disconnect(force=True)
        except Exception:
            log.exception("Déconnexion du salon vocal impossible")


class Players:
    """Un `GuildPlayer` par serveur, créé à la première demande."""

    def __init__(
        self,
        *,
        store: SoundStore,
        max_queue: int,
        join_delay_s: float,
        leave_delay_s: float,
        source_factory: SourceFactory = opus_file_source,
        may_play: MayPlay = lambda sound, channel: True,
    ) -> None:
        self._options = {
            "store": store,
            "max_queue": max_queue,
            "join_delay_s": join_delay_s,
            "leave_delay_s": leave_delay_s,
            "source_factory": source_factory,
            "may_play": may_play,
        }
        self._players: dict[int, GuildPlayer] = {}

    def for_guild(self, guild: Any) -> GuildPlayer:
        player = self._players.get(guild.id)
        if player is None:
            player = self._players[guild.id] = GuildPlayer(guild, **self._options)
        return player

    def drop(self, guild_id: int, unwanted: Callable[[Sound, Any], bool]) -> bool:
        player = self._players.get(guild_id)
        return player.drop(unwanted) if player is not None else False

    def stop(self, guild_id: int) -> bool:
        player = self._players.get(guild_id)
        return player.stop() if player is not None else False

    async def shutdown(self) -> None:
        for player in self._players.values():
            await player.shutdown()
