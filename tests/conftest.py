from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from soundboard.auth import Signer
from soundboard.config import Config
from soundboard.store import SoundStore


def make_tone(path: Path, seconds: float = 1.0, *, lead_silence: float = 0.0, volume: float = 0.2):
    """Fabrique un fichier de test avec ffmpeg : silence éventuel, puis une note."""
    source = f"sine=frequency=440:duration={seconds},volume={volume}"
    if lead_silence:
        source += f",adelay={int(lead_silence * 1000)}:all=1"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", source, "-ac", "2", str(path)],
        check=True,
    )
    return path


@pytest.fixture
def config(tmp_path: Path) -> Config:
    return Config.from_env(
        {
            "DISCORD_TOKEN": "jeton-de-test",
            "SOUNDBOARD_DATA_DIR": str(tmp_path / "data"),
            "SOUNDBOARD_PUBLIC_URL": "http://soundboard.test",
            "SOUNDBOARD_MAX_DURATION_S": "5",
            "SOUNDBOARD_MAX_UPLOAD_MB": "1",
            "SOUNDBOARD_MAX_QUEUE": "2",
            "SOUNDBOARD_JOIN_DELAY_MS": "0",
            "SOUNDBOARD_LEAVE_DELAY_MS": "0",
        }
    )


@pytest.fixture
def store(config: Config):
    store = SoundStore(config.db_path, config.sounds_dir)
    yield store
    store.close()


@pytest.fixture
def signer(config: Config) -> Signer:
    return Signer(config.secret_key)


@pytest.fixture
def tone(tmp_path: Path) -> Path:
    return make_tone(tmp_path / "note.mp3")
