from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Literal

from ..exceptions import MediaConversionError

MediaTarget = Literal["image", "voice_note", "video", "sticker", "sticker_audio"]


def _toolchain() -> tuple[str, str] | None:
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    return (ffmpeg, ffprobe) if ffmpeg and ffprobe else None


def ffmpeg_available() -> bool:
    return _toolchain() is not None


def _probe(path: Path, ffprobe: str) -> tuple[str, set[str], float | None]:
    result = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=format_name,duration:stream=codec_type,codec_name",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if result.returncode:
        raise MediaConversionError(result.stderr.strip() or "ffprobe could not read media")
    try:
        data = json.loads(result.stdout)
        fmt = str(data.get("format", {}).get("format_name", ""))
        codecs = {
            str(stream.get("codec_name", ""))
            for stream in data.get("streams", [])
            if stream.get("codec_name")
        }
        duration_raw = data.get("format", {}).get("duration")
        duration = float(duration_raw) if duration_raw is not None else None
    except (AttributeError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise MediaConversionError("ffprobe returned invalid media metadata") from exc
    return fmt, codecs, duration


def _matches(target: MediaTarget, fmt: str, codecs: set[str]) -> bool:
    names = set(fmt.lower().split(","))
    if target == "image":
        return any("jpeg" in name for name in names) or "mjpeg" in codecs
    if target in {"voice_note", "sticker_audio"}:
        return any(name.startswith("ogg") for name in names) and "opus" in codecs
    if target == "video":
        return (
            any(name in {"mov", "mp4", "3gp", "3g2", "mj2"} for name in names) and "h264" in codecs
        )
    return any(name.startswith("webp") for name in names) or "webp" in codecs


def _write_input(source: bytes | bytearray | memoryview) -> Path:
    fd, name = tempfile.mkstemp(prefix="pyleys-source-", suffix=".media")
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(source)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise
    return Path(name)


def _normalize_sync(
    source: bytes | bytearray | memoryview | Path,
    *,
    target: MediaTarget,
    animated: bool,
    ffmpeg: str,
    ffprobe: str,
) -> Path | bytes | bytearray | memoryview:
    own_input = not isinstance(source, Path)
    input_path = _write_input(source) if own_input else source
    output_suffix = {
        "image": ".jpg",
        "voice_note": ".ogg",
        "sticker_audio": ".ogg",
        "video": ".mp4",
        "sticker": ".webp",
    }[target]
    output_fd, output_name = tempfile.mkstemp(prefix="pyleys-converted-", suffix=output_suffix)
    os.close(output_fd)
    output_path = Path(output_name)
    try:
        fmt, codecs, _duration = _probe(input_path, ffprobe)
        if _matches(target, fmt, codecs):
            output_path.unlink(missing_ok=True)
            return source
        if target == "image":
            args = ["-vf", "format=rgb24", "-frames:v", "1", "-q:v", "2"]
        elif target in {"voice_note", "sticker_audio"}:
            args = ["-vn", "-c:a", "libopus", "-b:a", "64k", "-application", "voip", "-f", "ogg"]
        elif target == "video":
            args = [
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-movflags",
                "+faststart",
                "-f",
                "mp4",
            ]
        elif animated:
            args = ["-c:v", "libwebp_anim", "-loop", "0", "-q:v", "75", "-f", "webp"]
        else:
            args = ["-frames:v", "1", "-c:v", "libwebp", "-q:v", "75", "-f", "webp"]
        result = subprocess.run(
            [
                ffmpeg,
                "-nostdin",
                "-v",
                "error",
                "-y",
                "-i",
                str(input_path),
                *args,
                str(output_path),
            ],
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
        if result.returncode or output_path.stat().st_size == 0:
            detail = result.stderr.strip() or "ffmpeg produced no output"
            raise MediaConversionError(f"failed to convert media to {target}: {detail}")
        return output_path
    except MediaConversionError:
        output_path.unlink(missing_ok=True)
        raise
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        output_path.unlink(missing_ok=True)
        raise MediaConversionError(f"failed to convert media to {target}: {exc}") from exc
    finally:
        if own_input:
            input_path.unlink(missing_ok=True)


async def normalize_media(
    source: bytes | bytearray | memoryview | Path,
    *,
    target: MediaTarget,
    animated: bool = False,
) -> bytes | bytearray | memoryview | Path:
    """Normalize supported send media when FFmpeg and ffprobe are installed."""
    tools = _toolchain()
    if tools is None:
        return source
    ffmpeg, ffprobe = tools
    return await asyncio.to_thread(
        _normalize_sync,
        source,
        target=target,
        animated=animated,
        ffmpeg=ffmpeg,
        ffprobe=ffprobe,
    )


def _waveform_sync(source: bytes | bytearray | memoryview | Path, ffmpeg: str) -> bytes:
    own_input = not isinstance(source, Path)
    path = _write_input(source) if own_input else source
    try:
        result = subprocess.run(
            [
                ffmpeg,
                "-nostdin",
                "-v",
                "error",
                "-i",
                str(path),
                "-filter_complex",
                "aformat=channel_layouts=mono,showwavespic=s=64x64:scale=lin:colors=white",
                "-frames:v",
                "1",
                "-an",
                "-f",
                "rawvideo",
                "-pix_fmt",
                "rgb24",
                "pipe:1",
            ],
            capture_output=True,
            timeout=120,
            check=False,
        )
        if result.returncode or len(result.stdout) != 64 * 64 * 3:
            raise MediaConversionError(
                result.stderr.decode("utf-8", "replace").strip()
                or "ffmpeg waveform generation failed"
            )
        image = result.stdout
        return bytes(
            min(100, max(0, round(max(image[(y * 64 + x) * 3] for y in range(64)) * 100 / 255)))
            for x in range(64)
        )
    finally:
        if own_input:
            path.unlink(missing_ok=True)


async def generate_waveform(
    source: bytes | bytearray | memoryview | Path,
) -> bytes | None:
    """Return a 64-level waveform when the optional FFmpeg toolchain is available."""
    tools = _toolchain()
    if tools is None:
        return None
    return await asyncio.to_thread(_waveform_sync, source, tools[0])


async def probe_duration(source: bytes | bytearray | memoryview | Path) -> int | None:
    tools = _toolchain()
    if tools is None:
        return None
    own_input = not isinstance(source, Path)
    path = _write_input(source) if own_input else source
    try:
        _fmt, _codecs, duration = await asyncio.to_thread(_probe, path, tools[1])
        return max(0, round(duration)) if duration is not None else None
    finally:
        if own_input:
            path.unlink(missing_ok=True)
