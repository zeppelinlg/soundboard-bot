from __future__ import annotations

import json
import re
import subprocess

import pytest

from soundboard import audio
from soundboard.player import opus_file_source

from .conftest import make_tone


def loudness(path) -> float:
    """Sonie intégrée (LUFS) mesurée par ffmpeg."""
    result = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-i",
            str(path),
            "-af",
            "loudnorm=print_format=json",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return float(json.loads(re.findall(r"\{[^{}]*\}", result.stderr)[-1])["input_i"])


async def convert(src, tmp_path, **options):
    options = {"max_duration_s": 5, "loudness_lufs": -18, **options}
    dst = tmp_path / "sortie.ogg"
    return dst, await audio.transcode(src, dst, **options)


async def test_transcode_produces_discord_ready_opus(tone, tmp_path):
    dst, result = await convert(tone, tmp_path)
    probe = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "stream=codec_name,sample_rate,channels",
            "-of",
            "csv=p=0",
            str(dst),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert probe.stdout.strip() == "opus,48000,2"
    assert 900 <= result.duration_ms <= 1100
    assert result.size_bytes == dst.stat().st_size
    assert not dst.with_name(dst.name + ".part").exists()


@pytest.mark.parametrize("volume", [0.2, 6])
async def test_transcode_evens_out_loudness(tmp_path, volume):
    src = make_tone(tmp_path / "src.wav", 3, volume=volume)
    dst, _ = await convert(src, tmp_path)
    assert loudness(dst) == pytest.approx(-18, abs=1.5)


async def test_transcode_trims_leading_silence(tmp_path):
    src = make_tone(tmp_path / "src.wav", 1, lead_silence=2)
    _, result = await convert(src, tmp_path)
    assert 900 <= result.duration_ms <= 1150


async def test_transcode_rejects_too_long(tmp_path):
    src = make_tone(tmp_path / "long.mp3", 8)
    with pytest.raises(audio.AudioError, match="trop long"):
        await convert(src, tmp_path)
    assert not (tmp_path / "sortie.ogg").exists()


async def test_transcode_rejects_silence_and_garbage(tmp_path):
    silent = tmp_path / "silence.wav"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "anullsrc=d=1", str(silent)],
        check=True,
    )
    with pytest.raises(audio.AudioError, match="silence"):
        await convert(silent, tmp_path)

    garbage = tmp_path / "faux.mp3"
    garbage.write_bytes(b"ceci n'est pas un son" * 100)
    with pytest.raises(audio.AudioError, match="illisible"):
        await convert(garbage, tmp_path)


async def test_transcode_rejects_playlist_pointing_at_local_files(tone, tmp_path):
    """Une liste de lecture ferait lire d'autres fichiers du serveur : refusée d'emblée."""
    playlist = tmp_path / "piege.m3u8"
    playlist.write_text(f"#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:1,\n{tone}\n#EXT-X-ENDLIST\n")
    with pytest.raises(audio.AudioError):
        await convert(playlist, tmp_path)
    concat = tmp_path / "piege.txt"
    concat.write_text(f"ffconcat version 1.0\nfile '{tone}'\n")
    with pytest.raises(audio.AudioError):
        await convert(concat, tmp_path)


async def test_video_file_keeps_only_audio(tmp_path):
    src = tmp_path / "clip.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc=d=1:s=64x64:r=10",
            "-f",
            "lavfi",
            "-i",
            "sine=d=1",
            "-shortest",
            str(src),
        ],
        check=True,
    )
    dst, result = await convert(src, tmp_path)
    assert 800 <= result.duration_ms <= 1200


async def test_converted_file_feeds_discord_player_in_20ms_packets(tone, tmp_path):
    """Le fichier produit passe tel quel dans la source audio de discord.py."""
    dst, result = await convert(tone, tmp_path)
    source = opus_file_source(dst)
    try:
        packets = 0
        while source.read():
            packets += 1
    finally:
        source.cleanup()
    assert source.is_opus()
    # Deux paquets d'en-tête Ogg, puis une trame par tranche de 20 ms.
    assert packets == pytest.approx(result.duration_ms / 20 + 2, abs=3)
