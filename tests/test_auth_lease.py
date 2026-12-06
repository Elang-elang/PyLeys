from __future__ import annotations

import pytest

from pyleys.auth.lease import AuthLease
from pyleys.exceptions import AuthError


@pytest.mark.asyncio
async def test_auth_lease_allows_only_one_live_owner(tmp_path) -> None:
    auth_path = tmp_path / "auth.json"
    first = AuthLease(auth_path)
    second = AuthLease(auth_path)

    await first.acquire()
    with pytest.raises(AuthError, match="already in use"):
        await first.acquire()
    with pytest.raises(AuthError, match="already in use"):
        await second.acquire()

    await first.release()
    await second.acquire()
    await second.release()
