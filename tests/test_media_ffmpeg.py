from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from pyleys.exceptions import MediaConversionError
from pyleys.media import ffmpeg


@pytest.mark.asyncio
async def test_normalize_falls_back_when_ffmpeg_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = b"legacy media payload"
    monkeypatch.setattr(ffmpeg, "_toolchain", lambda: None)

    assert await ffmpeg.normalize_media(source, target="image") is source
    assert await ffmpeg.generate_waveform(source) is None


def test_video_is_normalized_unless_it_uses_h264() -> None:
    assert not ffmpeg._matches("video", "mov,mp4", {"hevc", "aac"})
    assert ffmpeg._matches("video", "mov,mp4", {"h264", "aac"})


@pytest.mark.asyncio
async def test_normalize_converts_input_and_returns_owned_temp_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ffmpeg, "_toolchain", lambda: ("ffmpeg", "ffprobe"))
    monkeypatch.setattr(ffmpeg, "_probe", lambda *_args: ("png", {"png"}, None))
    command: list[str] = []

    def fake_run(args, **_kwargs):
        command.extend(args)
        Path(args[-1]).write_bytes(b"jpeg")
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(ffmpeg.subprocess, "run", fake_run)
    result = await ffmpeg.normalize_media(b"png input", target="image")

    assert isinstance(result, Path)
    try:
        assert result.suffix == ".jpg"
        assert result.read_bytes() == b"jpeg"
        assert "format=rgb24" in command
    finally:
        result.unlink(missing_ok=True)


def test_conversion_failure_is_reported_and_output_is_removed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ffmpeg, "_probe", lambda *_args: ("png", {"png"}, None))
    output_paths: list[Path] = []

    def fail_run(args, **_kwargs):
        path = Path(args[-1])
        output_paths.append(path)
        return subprocess.CompletedProcess(args, 1, "", "missing codec")

    monkeypatch.setattr(ffmpeg.subprocess, "run", fail_run)
    with pytest.raises(MediaConversionError, match="missing codec"):
        ffmpeg._normalize_sync(
            b"png input", target="image", animated=False, ffmpeg="ffmpeg", ffprobe="ffprobe"
        )

    assert output_paths and not output_paths[0].exists()
