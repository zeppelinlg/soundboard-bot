"""Bibliothèque de sons : métadonnées dans SQLite, fichiers Ogg/Opus sur disque.

La liste tient en mémoire (quelques centaines de sons au plus) : chaque message du
serveur Discord est comparé aux mots déclencheurs sans toucher à la base.
"""

from __future__ import annotations

import logging
import secrets
import sqlite3
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

from .triggers import TriggerIndex

log = logging.getLogger(__name__)

NAME_MAX_LENGTH = 60

SCHEMA = """
CREATE TABLE IF NOT EXISTS sounds (
    id             TEXT PRIMARY KEY,
    name           TEXT NOT NULL,
    trigger_word   TEXT NOT NULL,
    trigger_key    TEXT NOT NULL UNIQUE,
    match_mode     TEXT NOT NULL CHECK (match_mode IN ('exact', 'contains')),
    duration_ms    INTEGER NOT NULL,
    size_bytes     INTEGER NOT NULL,
    uploader_id    TEXT NOT NULL,
    uploader_name  TEXT NOT NULL,
    created_at     TEXT NOT NULL,
    play_count     INTEGER NOT NULL DEFAULT 0,
    last_played_at TEXT
);
CREATE TABLE IF NOT EXISTS panels (
    guild_id    TEXT PRIMARY KEY,
    channel_id  TEXT NOT NULL,
    message_ids TEXT NOT NULL
);
"""


class DuplicateTrigger(Exception):
    """Un autre son utilise déjà ce mot déclencheur."""


@dataclass(frozen=True, slots=True)
class Sound:
    id: str
    name: str
    trigger: str
    trigger_key: str
    match_mode: str
    duration_ms: int
    size_bytes: int
    uploader_id: str
    uploader_name: str
    created_at: str
    play_count: int = 0
    last_played_at: str | None = None
    # Discret : ni montré ni joué en présence des personnes de SOUNDBOARD_DISCREET_USER_IDS.
    discreet: bool = False

    def public(self) -> dict[str, object]:
        data = asdict(self)
        del data["trigger_key"]
        return data


def new_sound_id() -> str:
    return secrets.token_hex(6)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _from_row(row: sqlite3.Row) -> Sound:
    return Sound(
        id=row["id"],
        name=row["name"],
        trigger=row["trigger_word"],
        trigger_key=row["trigger_key"],
        match_mode=row["match_mode"],
        duration_ms=row["duration_ms"],
        size_bytes=row["size_bytes"],
        uploader_id=row["uploader_id"],
        uploader_name=row["uploader_name"],
        created_at=row["created_at"],
        play_count=row["play_count"],
        last_played_at=row["last_played_at"],
        discreet=bool(row["discreet"]),
    )


class SoundStore:
    def __init__(self, db_path: Path, sounds_dir: Path) -> None:
        self._sounds_dir = sounds_dir
        sounds_dir.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(db_path, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.executescript(SCHEMA)
        columns = {row["name"] for row in self._db.execute("PRAGMA table_info(sounds)")}
        if "discreet" not in columns:  # bases créées avant les sons discrets
            self._db.execute("ALTER TABLE sounds ADD COLUMN discreet INTEGER NOT NULL DEFAULT 0")
        self._sounds = {row["id"]: _from_row(row) for row in self._db.execute("SELECT * FROM sounds")}
        self._index = self._build_index()
        self._reconcile_files()

    def _build_index(self) -> TriggerIndex[Sound]:
        return TriggerIndex(
            (sound.trigger_key, sound.match_mode, sound) for sound in self._sounds.values()
        )

    def _reconcile_files(self) -> None:
        """Supprime les fichiers sans fiche (envoi interrompu) et signale les fiches sans fichier."""
        known = {f"{sound_id}.ogg" for sound_id in self._sounds}
        for path in self._sounds_dir.iterdir():
            if path.is_file() and path.name not in known:
                log.info("Fichier orphelin supprimé : %s", path.name)
                path.unlink()
        for sound in self._sounds.values():
            if not self.path(sound.id).is_file():
                log.warning("Le fichier du son « %s » (%s) est introuvable.", sound.name, sound.id)

    def close(self) -> None:
        self._db.close()

    def path(self, sound_id: str) -> Path:
        return self._sounds_dir / f"{sound_id}.ogg"

    def all(self) -> list[Sound]:
        return sorted(self._sounds.values(), key=lambda s: (s.name.casefold(), s.id))

    def get(self, sound_id: str) -> Sound | None:
        return self._sounds.get(sound_id)

    def match(self, text_key: str) -> Sound | None:
        """Son déclenché par un message déjà normalisé (`triggers.normalize`)."""
        return self._index.match(text_key)

    def trigger_taken(self, trigger_key: str, *, except_id: str | None = None) -> bool:
        return any(
            sound.trigger_key == trigger_key and sound.id != except_id
            for sound in self._sounds.values()
        )

    def add(
        self,
        *,
        sound_id: str,
        name: str,
        trigger: str,
        trigger_key: str,
        match_mode: str,
        duration_ms: int,
        size_bytes: int,
        uploader_id: str,
        uploader_name: str,
    ) -> Sound:
        sound = Sound(
            id=sound_id,
            name=name,
            trigger=trigger,
            trigger_key=trigger_key,
            match_mode=match_mode,
            duration_ms=duration_ms,
            size_bytes=size_bytes,
            uploader_id=uploader_id,
            uploader_name=uploader_name,
            created_at=_now(),
        )
        try:
            self._db.execute(
                "INSERT INTO sounds (id, name, trigger_word, trigger_key, match_mode, duration_ms,"
                " size_bytes, uploader_id, uploader_name, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    sound.id,
                    sound.name,
                    sound.trigger,
                    sound.trigger_key,
                    sound.match_mode,
                    sound.duration_ms,
                    sound.size_bytes,
                    sound.uploader_id,
                    sound.uploader_name,
                    sound.created_at,
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise DuplicateTrigger(trigger) from exc
        self._sounds[sound.id] = sound
        self._index = self._build_index()
        return sound

    def update(
        self, sound_id: str, *, name: str, trigger: str, trigger_key: str, match_mode: str
    ) -> Sound | None:
        current = self._sounds.get(sound_id)
        if current is None:
            return None
        try:
            self._db.execute(
                "UPDATE sounds SET name = ?, trigger_word = ?, trigger_key = ?, match_mode = ?"
                " WHERE id = ?",
                (name, trigger, trigger_key, match_mode, sound_id),
            )
        except sqlite3.IntegrityError as exc:
            raise DuplicateTrigger(trigger) from exc
        updated = replace(
            current, name=name, trigger=trigger, trigger_key=trigger_key, match_mode=match_mode
        )
        self._sounds[sound_id] = updated
        self._index = self._build_index()
        return updated

    def set_discreet(self, sound_id: str, discreet: bool) -> Sound | None:
        current = self._sounds.get(sound_id)
        if current is None:
            return None
        self._db.execute("UPDATE sounds SET discreet = ? WHERE id = ?", (int(discreet), sound_id))
        updated = replace(current, discreet=discreet)
        self._sounds[sound_id] = updated
        self._index = self._build_index()
        return updated

    def delete(self, sound_id: str) -> bool:
        if self._sounds.pop(sound_id, None) is None:
            return False
        self._db.execute("DELETE FROM sounds WHERE id = ?", (sound_id,))
        self._index = self._build_index()
        self.path(sound_id).unlink(missing_ok=True)
        return True

    def record_play(self, sound_id: str) -> None:
        current = self._sounds.get(sound_id)
        if current is None:
            return
        now = _now()
        self._db.execute(
            "UPDATE sounds SET play_count = play_count + 1, last_played_at = ? WHERE id = ?",
            (now, sound_id),
        )
        updated = replace(current, play_count=current.play_count + 1, last_played_at=now)
        self._sounds[sound_id] = updated
        # L'index pointe sur les objets Sound : on le reconstruit pour qu'il rende le compteur à jour.
        self._index = self._build_index()

    # --- panneaux de boutons (un par serveur Discord) ---

    def panels(self) -> dict[int, tuple[int, list[int]]]:
        """Par serveur : le salon du panneau et les messages qui le composent."""
        return {
            int(row["guild_id"]): (
                int(row["channel_id"]),
                [int(i) for i in row["message_ids"].split(",") if i],
            )
            for row in self._db.execute("SELECT * FROM panels")
        }

    def set_panel(self, guild_id: int, channel_id: int, message_ids: list[int]) -> None:
        self._db.execute(
            "INSERT INTO panels (guild_id, channel_id, message_ids) VALUES (?, ?, ?)"
            " ON CONFLICT (guild_id) DO UPDATE SET channel_id = excluded.channel_id,"
            " message_ids = excluded.message_ids",
            (str(guild_id), str(channel_id), ",".join(str(i) for i in message_ids)),
        )

    def delete_panel(self, guild_id: int) -> None:
        self._db.execute("DELETE FROM panels WHERE guild_id = ?", (str(guild_id),))
