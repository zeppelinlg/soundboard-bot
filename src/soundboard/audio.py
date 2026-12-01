"""Préparation d'un son envoyé : contrôle, rognage des silences, volume homogène, Opus.

Tout fichier reçu est considéré comme hostile. ffmpeg n'ouvre que des fichiers locaux
(`-protocol_whitelist file`) et que des conteneurs audio/vidéo ordinaires
(`-format_whitelist`) : une liste de lecture ou un script de concaténation, qui feraient
lire d'autres fichiers du serveur, sont refusés par libavformat avant toute lecture.

Le résultat est un Ogg/Opus 48 kHz stéréo en trames de 20 ms : exactement ce que Discord
transporte, donc rejoué plus tard sans réencodage.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import re
from dataclasses import dataclass
from pathlib import Path

FORMAT_WHITELIST = "mp3,wav,ogg,flac,mov,matroska,aac,aiff,asf,w64,caf,amr"
ACCEPTED_LABEL = "MP3, WAV, OGG/Opus, FLAC, M4A/MP4, WebM/MKV, AAC, AIFF, WMA"

# Marge laissée à l'entrée pour les silences de début et de fin, qui seront rognés.
SILENCE_ALLOWANCE_S = 15.0
SILENCE_THRESHOLD = "-55dB"
TRUE_PEAK_CEILING_DB = -1.0
MAX_GAIN_DB = 30.0

PROBE_TIMEOUT_S = 15
FFMPEG_TIMEOUT_S = 90

_TRIM = (
    f"silenceremove=start_periods=1:start_threshold={SILENCE_THRESHOLD}:detection=peak,areverse,"
    f"silenceremove=start_periods=1:start_threshold={SILENCE_THRESHOLD}:detection=peak,areverse"
)
_LOUDNORM_JSON = re.compile(r"\{[^{}]*\"input_i\"[^{}]*\}", re.DOTALL)


class AudioError(Exception):
    """Fichier refusé ; le message est affiché tel quel à l'utilisateur."""


@dataclass(frozen=True, slots=True)
class Transcoded:
    duration_ms: int
    size_bytes: int


async def _run(*args: str, timeout: float) -> tuple[int, bytes, bytes]:
    process = await asyncio.create_subprocess_exec(
        *args,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout)
    except TimeoutError:
        process.kill()
        await process.wait()
        raise AudioError("Le traitement du fichier a pris trop de temps.") from None
    except asyncio.CancelledError:
        process.kill()
        await process.wait()
        raise
    return process.returncode or 0, stdout, stderr


def _input_args(path: Path) -> list[str]:
    return ["-protocol_whitelist", "file", "-format_whitelist", FORMAT_WHITELIST, "-i", str(path)]


async def probe_duration(path: Path) -> float | None:
    """Durée en secondes ; lève `AudioError` si le fichier n'est pas un son lisible."""
    code, stdout, _ = await _run(
        "ffprobe",
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_entries",
        "format=duration:stream=codec_type",
        *_input_args(path),
        timeout=PROBE_TIMEOUT_S,
    )
    if code != 0:
        raise AudioError(f"Fichier illisible ou format non pris en charge ({ACCEPTED_LABEL}).")
    try:
        info = json.loads(stdout)
    except ValueError:
        raise AudioError("Fichier illisible.") from None
    if not any(stream.get("codec_type") == "audio" for stream in info.get("streams", [])):
        raise AudioError("Ce fichier ne contient pas de piste audio.")
    try:
        duration = float(info["format"]["duration"])
    except (KeyError, TypeError, ValueError):
        return None
    return duration if math.isfinite(duration) and duration > 0 else None


def _gain_db(stderr: bytes, target_lufs: float) -> float:
    """Gain à appliquer pour atteindre le volume cible, d'après la mesure EBU R128 de ffmpeg.

    Le gain est linéaire (pas de compression) et plafonné pour que les crêtes ne saturent pas.
    Un son trop court pour une mesure de sonie est simplement ramené à une crête de -3 dB.
    """
    found = _LOUDNORM_JSON.findall(stderr.decode("utf-8", "replace"))
    if not found:
        raise AudioError("Ce fichier ne contient que du silence.")
    try:
        measure = json.loads(found[-1])
        loudness = float(measure["input_i"])
        true_peak = float(measure["input_tp"])
    except (ValueError, KeyError, TypeError):
        return 0.0
    if not math.isfinite(true_peak) or true_peak < -70:
        raise AudioError("Ce fichier ne contient que du silence.")
    headroom = TRUE_PEAK_CEILING_DB - true_peak
    if math.isfinite(loudness) and loudness > -60:
        gain = min(target_lufs - loudness, headroom)
    else:
        gain = min(-3.0 - true_peak, headroom)
    return max(-MAX_GAIN_DB, min(MAX_GAIN_DB, gain))


def _seconds(value: float) -> str:
    return f"{value:.0f} s" if value >= 10 else f"{value:.1f} s".replace(".", ",")


async def transcode(src: Path, dst: Path, *, max_duration_s: float, loudness_lufs: float) -> Transcoded:
    """Convertit `src` en Ogg/Opus prêt à jouer dans `dst`.

    Lève `AudioError` (message destiné à l'utilisateur) si le fichier est refusé ; dans ce
    cas `dst` n'existe pas.
    """
    raw_duration = await probe_duration(src)
    if raw_duration is not None and raw_duration > max_duration_s + SILENCE_ALLOWANCE_S:
        raise AudioError(
            f"Son trop long : {_seconds(raw_duration)}, pour {_seconds(max_duration_s)} au plus."
        )

    # On ne lit jamais plus que la durée permise et sa marge, quelle que soit la taille du fichier.
    bounded_input = ["-t", f"{max_duration_s + SILENCE_ALLOWANCE_S:.3f}", *_input_args(src)]
    select = ["-map", "0:a:0", "-vn", "-sn", "-dn"]

    code, _, stderr = await _run(
        "ffmpeg",
        "-hide_banner",
        "-nostdin",
        *bounded_input,
        *select,
        "-af",
        f"{_TRIM},loudnorm=print_format=json",
        "-f",
        "null",
        "-",
        timeout=FFMPEG_TIMEOUT_S,
    )
    if code != 0:
        raise AudioError("Ce fichier n'a pas pu être décodé.")
    gain = _gain_db(stderr, loudness_lufs)

    partial = dst.with_name(dst.name + ".part")
    try:
        code, _, _ = await _run(
            "ffmpeg",
            "-hide_banner",
            "-nostdin",
            "-v",
            "error",
            "-y",
            *bounded_input,
            *select,
            "-map_metadata",
            "-1",
            "-map_chapters",
            "-1",
            "-af",
            f"{_TRIM},volume={gain:.2f}dB",
            "-ar",
            "48000",
            "-ac",
            "2",
            "-c:a",
            "libopus",
            "-b:a",
            "96k",
            "-vbr",
            "on",
            "-application",
            "audio",
            "-frame_duration",
            "20",
            "-f",
            "ogg",
            str(partial),
            timeout=FFMPEG_TIMEOUT_S,
        )
        if code != 0 or not partial.is_file():
            raise AudioError("La conversion du fichier a échoué.")

        duration = await probe_duration(partial)
        if duration is None or duration < 0.05:
            raise AudioError("Ce fichier ne contient que du silence.")
        if duration > max_duration_s + 0.05:
            raise AudioError(
                f"Son trop long : {_seconds(duration)}, pour {_seconds(max_duration_s)} au plus."
            )
        size = partial.stat().st_size
        os.replace(partial, dst)
    finally:
        partial.unlink(missing_ok=True)

    return Transcoded(duration_ms=round(duration * 1000), size_bytes=size)
