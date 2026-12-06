from __future__ import annotations

import os
import stat

import pytest

from pyleys.auth.backends import SingleFileAuthState, SQLiteAuthState, _SingleFileDocument
from pyleys.auth.store import MultiFileAuthState


@pytest.mark.asyncio
@pytest.mark.skipif(os.name != "posix", reason="POSIX file permissions only")
async def test_auth_files_are_private(tmp_path) -> None:
    single_file = tmp_path / "auth.json"
    single = await SingleFileAuthState.load(single_file)
    await single.save_creds()
    assert stat.S_IMODE(single_file.stat().st_mode) == 0o600

    auth_dir = tmp_path / "auth"
    multi = await MultiFileAuthState.load(auth_dir)
    await multi.save_creds()
    await multi.keys.set({"session": {"key": {"value": "secret"}}})
    assert stat.S_IMODE(auth_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE((auth_dir / "creds.json").stat().st_mode) == 0o600
    key_file = next(auth_dir.glob("session-*.json"))
    assert stat.S_IMODE(key_file.stat().st_mode) == 0o600

    sqlite_file = tmp_path / "auth.sqlite3"
    await SQLiteAuthState.load(sqlite_file)
    assert stat.S_IMODE(sqlite_file.stat().st_mode) == 0o600


@pytest.mark.asyncio
async def test_single_file_writer_ignores_legacy_predictable_temp_symlink(tmp_path) -> None:
    target = tmp_path / "target.txt"
    target.write_text("untouched")
    auth_file = tmp_path / "auth.json"
    legacy_temp = tmp_path / f".{auth_file.name}.{os.getpid()}.tmp"
    try:
        legacy_temp.symlink_to(target)
    except OSError:
        pytest.skip("symlinks are unavailable")

    document = _SingleFileDocument(auth_file)
    async with document.lock:
        await document.write({"creds": {"registered": False}})

    assert target.read_text() == "untouched"
    assert auth_file.exists()
