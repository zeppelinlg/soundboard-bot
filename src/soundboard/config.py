"""Configuration lue dans l'environnement (et, à défaut, dans un fichier `.env` local)."""

from __future__ import annotations

import os
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path


class ConfigError(Exception):
    """Configuration absente ou invalide ; le message est destiné à l'opérateur."""


def read_env_file(path: Path) -> dict[str, str]:
    """Lit des lignes `CLE=valeur` ; ignore les lignes vides et les commentaires."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key.strip()] = value
    return values


def _number(env: Mapping[str, str], key: str, default: float, *, minimum: float) -> float:
    raw = env.get(key, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        raise ConfigError(f"{key} doit être un nombre (reçu : {raw!r}).") from None
    if value < minimum:
        raise ConfigError(f"{key} doit être supérieur ou égal à {minimum:g}.")
    return value


def _load_secret_key(env: Mapping[str, str], data_dir: Path) -> bytes:
    raw = env.get("SOUNDBOARD_SECRET_KEY", "").strip()
    if raw:
        if len(raw) < 32:
            raise ConfigError("SOUNDBOARD_SECRET_KEY doit faire au moins 32 caractères.")
        return raw.encode()
    path = data_dir / "secret.key"
    if path.is_file():
        return path.read_bytes()
    key = secrets.token_bytes(32)
    path.touch(mode=0o600)
    path.write_bytes(key)
    return key


@dataclass(frozen=True, slots=True)
class Config:
    discord_token: str
    public_url: str
    data_dir: Path
    host: str
    port: int
    guild_ids: frozenset[int]
    discreet_user_ids: frozenset[int]
    max_upload_bytes: int
    max_duration_s: float
    max_queue: int
    stop_word: str
    loudness_lufs: float
    join_delay_s: float
    leave_delay_s: float
    secret_key: bytes

    @property
    def sounds_dir(self) -> Path:
        return self.data_dir / "sounds"

    @property
    def tmp_dir(self) -> Path:
        return self.data_dir / "tmp"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "soundboard.sqlite3"

    @property
    def secure_cookies(self) -> bool:
        return self.public_url.startswith("https://")

    def hidden_from(self, sound: object, user_id: int | str) -> bool:
        """Ce son discret doit-il rester invisible de cette personne ?"""
        return (
            bool(getattr(sound, "discreet", False))
            and str(user_id).isdigit()
            and int(user_id) in self.discreet_user_ids
        )

    def guild_allowed(self, guild_id: int) -> bool:
        return not self.guild_ids or guild_id in self.guild_ids

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, *, require_token: bool = True) -> Config:
        if env is None:
            env = {**read_env_file(Path(".env")), **os.environ}

        token = env.get("DISCORD_TOKEN", "").strip()
        if require_token and not token:
            raise ConfigError(
                "DISCORD_TOKEN est vide : crée le bot sur https://discord.com/developers/applications "
                "et renseigne son jeton (voir le README)."
            )

        port = int(_number(env, "SOUNDBOARD_PORT", 8080, minimum=1))
        public_url = env.get("SOUNDBOARD_PUBLIC_URL", "").strip().rstrip("/")
        if not public_url:
            public_url = f"http://localhost:{port}"
        if not public_url.startswith(("http://", "https://")):
            raise ConfigError("SOUNDBOARD_PUBLIC_URL doit commencer par http:// ou https://.")

        data_dir = Path(env.get("SOUNDBOARD_DATA_DIR", "").strip() or "data").resolve()
        try:
            data_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ConfigError(f"Impossible de créer le dossier de données {data_dir} : {exc}") from exc

        guild_ids: set[int] = set()
        for part in env.get("SOUNDBOARD_GUILD_IDS", "").replace(";", ",").split(","):
            part = part.strip()
            if not part:
                continue
            if not part.isdigit():
                raise ConfigError(
                    f"SOUNDBOARD_GUILD_IDS : {part!r} n'est pas un identifiant de serveur."
                )
            guild_ids.add(int(part))

        discreet_user_ids: set[int] = set()
        for part in env.get("SOUNDBOARD_DISCREET_USER_IDS", "").replace(";", ",").split(","):
            part = part.strip()
            if not part:
                continue
            if not part.isdigit():
                raise ConfigError(
                    f"SOUNDBOARD_DISCREET_USER_IDS : {part!r} n'est pas un identifiant Discord."
                )
            discreet_user_ids.add(int(part))

        loudness = -abs(_number(env, "SOUNDBOARD_LOUDNESS_LUFS", 18, minimum=-70))
        if not -40 <= loudness <= -5:
            raise ConfigError("SOUNDBOARD_LOUDNESS_LUFS doit être compris entre -40 et -5.")

        return cls(
            discord_token=token,
            public_url=public_url,
            data_dir=data_dir,
            host=env.get("SOUNDBOARD_HOST", "").strip() or "127.0.0.1",
            port=port,
            guild_ids=frozenset(guild_ids),
            discreet_user_ids=frozenset(discreet_user_ids),
            max_upload_bytes=int(_number(env, "SOUNDBOARD_MAX_UPLOAD_MB", 20, minimum=1) * 1024**2),
            max_duration_s=_number(env, "SOUNDBOARD_MAX_DURATION_S", 30, minimum=1),
            max_queue=int(_number(env, "SOUNDBOARD_MAX_QUEUE", 5, minimum=1)),
            stop_word=env.get("SOUNDBOARD_STOP_WORD", "stop").strip(),
            loudness_lufs=loudness,
            join_delay_s=_number(env, "SOUNDBOARD_JOIN_DELAY_MS", 250, minimum=0) / 1000,
            leave_delay_s=_number(env, "SOUNDBOARD_LEAVE_DELAY_MS", 500, minimum=0) / 1000,
            secret_key=_load_secret_key(env, data_dir),
        )
