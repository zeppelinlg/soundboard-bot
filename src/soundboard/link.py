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
    DISCREET = "discreet"
    OFFLINE = "offline"


PLAY_ERRORS = {
    PlayOutcome.NOT_IN_VOICE: "Rejoins d'abord un salon vocal sur Discord.",
    PlayOutcome.NO_PERMISSION: "Le bot n'a pas le droit d'entrer ou de parler dans ce salon.",
    PlayOutcome.CHANNEL_FULL: "Ce salon vocal est complet.",
    PlayOutcome.QUEUE_FULL: "Trop de sons en attente, réessaie dans un instant.",
    PlayOutcome.OFFLINE: "Le bot n'est pas connecté à Discord.",
    PlayOutcome.DISCREET: "Ce son ne peut pas être joué pour l'instant.",
}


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

    def sounds_changed(self) -> None:
        """La bibliothèque a changé : les panneaux de boutons sont à réécrire."""


class OfflineBot:
    def status(self) -> dict[str, Any]:
        return {"ready": False, "name": None, "guilds": []}

    def voice_of(self, user_id: str) -> VoicePresence | None:
        return None

    def play_for(self, sound: Sound, user_id: str) -> PlayOutcome:
        return PlayOutcome.OFFLINE

    def stop_for(self, user_id: str) -> bool:
        return False

    def sounds_changed(self) -> None:
        return None
