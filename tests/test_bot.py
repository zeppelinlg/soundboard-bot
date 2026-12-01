"""Le bot et sa file de lecture, face à de faux objets Discord.

Ce que ces tests ne prouvent pas : la connexion réelle à un salon vocal et le chiffrement
de bout en bout. Ils vérifient l'enchaînement (entrer, jouer, repartir) et les décisions.
"""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import discord
import pytest

from soundboard import audio, triggers
from soundboard.bot import SoundboardBot
from soundboard.link import PlayOutcome
from soundboard.player import opus_file_source


class FakeVoiceClient:
    def __init__(self, channel, log) -> None:
        self.channel = channel
        self._log = log
        self._connected = True
        self._halt = threading.Event()
        self._thread: threading.Thread | None = None

    def is_connected(self) -> bool:
        return self._connected

    def is_playing(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def play(self, source, *, after) -> None:
        self._halt.clear()

        def run() -> None:
            packets = 0
            while not self._halt.is_set() and source.read():
                packets += 1
                self._halt.wait(self.channel.guild.pace)
            source.cleanup()
            self._log.append(("played", self.channel.name, packets))
            after(None)

        self._thread = threading.Thread(target=run)
        self._thread.start()

    def stop(self) -> None:
        self._halt.set()

    async def disconnect(self, *, force: bool = False) -> None:
        self.stop()
        self._connected = False
        self.channel.guild.voice_client = None
        self._log.append(("left", self.channel.name))


class FakeChannel:
    type = discord.ChannelType.voice
    user_limit = 0

    def __init__(self, guild, channel_id: int, name: str, members=()) -> None:
        self.guild, self.id, self.name = guild, channel_id, name
        self.voice_states = {uid: object() for uid in members}
        self.allowed = discord.Permissions(view_channel=True, connect=True, speak=True)

    def permissions_for(self, member):
        return self.allowed

    async def connect(self, **options):
        assert options["self_deaf"] is True
        self.guild.log.append(("joined", self.name))
        self.guild.voice_client = FakeVoiceClient(self, self.guild.log)
        return self.guild.voice_client


class FakeGuild:
    def __init__(self) -> None:
        self.id, self.name = 1, "Serveur"
        self.me = object()
        self.voice_client = None
        self.log: list[tuple] = []
        self.pace = 0.0
        self.voice_channels: list[FakeChannel] = []


class FakeMessage:
    def __init__(self, guild, content: str, channel=None, *, is_bot: bool = False) -> None:
        self.guild, self.content = guild, content
        self.author = SimpleNamespace(bot=is_bot, voice=channel and SimpleNamespace(channel=channel))
        self.reactions: list[str] = []

    async def add_reaction(self, emoji: str) -> None:
        self.reactions.append(emoji)


@pytest.fixture
def guild() -> FakeGuild:
    guild = FakeGuild()
    guild.voice_channels = [
        FakeChannel(guild, 10, "Général", members=[42]),
        FakeChannel(guild, 11, "Jeux"),
    ]
    return guild


@pytest.fixture
async def bot(config, store, signer, guild, tone):
    for index, (trigger, mode) in enumerate([("bruh", "exact"), ("gg", "contains")]):
        sound_id = f"{index:012x}"
        result = await audio.transcode(tone, store.path(sound_id), max_duration_s=5, loudness_lufs=-18)
        store.add(
            sound_id=sound_id,
            name=trigger,
            trigger=trigger,
            trigger_key=triggers.validate(trigger, mode),
            match_mode=mode,
            duration_ms=result.duration_ms,
            size_bytes=result.size_bytes,
            uploader_id="1",
            uploader_name="Test",
        )
    bot = SoundboardBot(config, store, signer, source_factory=opus_file_source)
    bot._connection._guilds = {guild.id: guild}  # ce que la passerelle Discord remplirait
    bot._ready = SimpleNamespace(is_set=lambda: True)
    yield bot
    await bot.players.shutdown()


async def idle(bot, guild) -> None:
    player = bot.players.for_guild(guild)
    for _ in range(400):
        if not player.active:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("la lecture ne s'est pas terminée")


async def test_trigger_word_joins_plays_and_leaves(bot, guild, store):
    general = guild.voice_channels[0]
    await bot.on_message(FakeMessage(guild, "  BRUH ", general))
    await idle(bot, guild)

    joined, played, left = guild.log
    assert joined == ("joined", "Général") and left == ("left", "Général")
    assert played[:2] == ("played", "Général") and played[2] > 40  # ~1 s en trames de 20 ms
    assert guild.voice_client is None
    assert store.match("bruh").play_count == 1


async def test_word_inside_a_sentence_only_in_contains_mode(bot, guild):
    general = guild.voice_channels[0]
    await bot.on_message(FakeMessage(guild, "quel bruh celui-là", general))
    assert guild.log == []
    await bot.on_message(FakeMessage(guild, "allez GG tout le monde", general))
    await idle(bot, guild)
    assert ("joined", "Général") in guild.log


async def test_ignores_bots_and_other_guilds(bot, guild, config):
    general = guild.voice_channels[0]
    await bot.on_message(FakeMessage(guild, "bruh", general, is_bot=True))
    object.__setattr__(config, "guild_ids", frozenset({999}))
    await bot.on_message(FakeMessage(guild, "bruh", general))
    assert guild.log == []


async def test_author_outside_voice_gets_a_reaction_only_on_exact_word(bot, guild):
    exact = FakeMessage(guild, "bruh")
    sentence = FakeMessage(guild, "gg à tous")
    await bot.on_message(exact)
    await bot.on_message(sentence)
    assert exact.reactions == ["🔇"] and sentence.reactions == []
    assert guild.log == []


async def test_missing_permission_and_full_channel(bot, guild, store):
    general = guild.voice_channels[0]
    sound = store.match("bruh")
    general.allowed = discord.Permissions(view_channel=True, connect=True)
    assert bot.request_play(sound, general) is PlayOutcome.NO_PERMISSION
    general.allowed = discord.Permissions(view_channel=True, connect=True, speak=True)
    general.user_limit = 1
    assert bot.request_play(sound, general) is PlayOutcome.CHANNEL_FULL


async def test_queue_plays_in_order_in_one_visit_and_is_bounded(bot, guild, store):
    general = guild.voice_channels[0]
    sound = store.match("bruh")
    outcomes = [bot.request_play(sound, general) for _ in range(4)]
    # File de 2 : le premier son part aussitôt, deux attendent, le quatrième est refusé.
    assert outcomes.count(PlayOutcome.OK) + outcomes.count(PlayOutcome.QUEUE_FULL) == 4
    assert outcomes[-1] is PlayOutcome.QUEUE_FULL
    await idle(bot, guild)
    kinds = [entry[0] for entry in guild.log]
    assert kinds.count("joined") == 1 and kinds.count("left") == 1
    assert kinds.count("played") == outcomes.count(PlayOutcome.OK)


async def test_next_sound_in_another_channel_moves_the_bot(bot, guild, store):
    general, games = guild.voice_channels
    sound = store.match("bruh")
    bot.request_play(sound, general)
    bot.request_play(sound, games)
    await idle(bot, guild)
    assert [e[:2] for e in guild.log] == [
        ("joined", "Général"),
        ("played", "Général"),
        ("left", "Général"),
        ("joined", "Jeux"),
        ("played", "Jeux"),
        ("left", "Jeux"),
    ]


async def test_stop_word_cuts_sound_and_empties_queue(bot, guild, store):
    general = guild.voice_channels[0]
    guild.pace = 0.02  # lecture en temps réel : le son dure ~1 s
    sound = store.match("bruh")
    bot.request_play(sound, general)
    bot.request_play(sound, general)
    await asyncio.sleep(0.2)

    stop = FakeMessage(guild, "STOP", general)
    await bot.on_message(stop)
    await idle(bot, guild)

    assert stop.reactions == ["🛑"]
    played = [entry for entry in guild.log if entry[0] == "played"]
    assert len(played) == 1 and played[0][2] < 40
    assert guild.voice_client is None

    quiet = FakeMessage(guild, "stop", general)
    await bot.on_message(quiet)
    assert quiet.reactions == []


async def test_web_side_follows_the_user(bot, guild, store):
    sound = store.match("bruh")
    assert bot.voice_of("42").channel == "Général"
    assert bot.voice_of("7") is None
    assert bot.play_for(sound, "7") is PlayOutcome.NOT_IN_VOICE
    assert bot.play_for(sound, "42") is PlayOutcome.OK
    await idle(bot, guild)
    assert ("joined", "Général") in guild.log
    assert bot.stop_for("42") is False


async def test_request_arriving_while_leaving_is_not_lost(bot, guild, store):
    general = guild.voice_channels[0]
    sound = store.match("bruh")
    bot.request_play(sound, general)
    player = bot.players.for_guild(guild)
    original = player._leave
    extra = []

    async def slow_leave():
        await original()
        if not extra:
            extra.append(bot.request_play(sound, general))  # arrive pendant la déconnexion

    player._leave = slow_leave
    await idle(bot, guild)
    assert extra == [PlayOutcome.OK]
    assert [e[0] for e in guild.log].count("played") == 2
