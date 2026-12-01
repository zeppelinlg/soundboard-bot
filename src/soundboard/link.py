"""Ce que l'interface web attend du bot, sans dépendre de discord.py.

`OfflineBot` tient ce rôle quand on lance l'interface seule (`--web-only`) : on peut gérer
la bibliothèque de sons sans que le bot soit connecté à Discord.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

from .store import Sound


class PlayOutcome(StrEnum):
    OK = "ok"
    NOT_IN_VOICE = "not_in_voice"
    NO_PERMISSION = "no_permission"
    CHANNEL_FULL = "channel_full"
    QUEUE_FULL = "queue_full"
    OFFLINE = "offline"


@dataclass(frozen=True, slots=True)
class VoicePresence:
    guild: str
    channel: str


class BotLink(Protocol):
    def status(self) -> dict[str, Any]:
        """État du bot : `ready`, `name`, `guilds` (noms des serveurs servis)."""

    def voice_of(self, user_id: str) -> VoicePresence | None:
        """Salon vocal où se trouve cette personne, s'il y en a un."""

    def play_for(self, sound: Sound, user_id: str) -> PlayOutcome:
        """Joue le son dans le salon vocal où se trouve cette personne."""

    def stop_for(self, user_id: str) -> bool:
        """Coupe le son sur le serveur où se trouve cette personne ; False s'il n'y avait rien."""


class OfflineBot:
    def status(self) -> dict[str, Any]:
        return {"ready": False, "name": None, "guilds": []}

    def voice_of(self, user_id: str) -> VoicePresence | None:
        return None

    def play_for(self, sound: Sound, user_id: str) -> PlayOutcome:
        return PlayOutcome.OFFLINE

    def stop_for(self, user_id: str) -> bool:
        return False
