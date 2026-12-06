from __future__ import annotations

import asyncio
import re
from urllib.request import Request, urlopen

from ..exceptions import TransportError

_SW_URL = "https://web.whatsapp.com/sw.js"
_SW_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _fetch_latest_version() -> tuple[int, int, int]:
    request = Request(
        _SW_URL,
        headers={
            "User-Agent": _SW_USER_AGENT,
            "sec-fetch-site": "none",
            "Accept": "*/*",
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    try:
        with urlopen(request, timeout=20) as response:
            script = response.read(2_000_000).decode("utf-8", "replace")
    except OSError as error:
        raise TransportError(
            "failed to fetch the latest WhatsApp Web version from sw.js"
        ) from error

    match = re.search(r'client_revision\\?":\s*(\d+)', script)
    if match is None:
        raise TransportError("WhatsApp Web sw.js did not contain client_revision")
    return 2, 3000, int(match.group(1))


async def get_latest_version() -> tuple[int, int, int]:
    """Fetch the current WhatsApp Web version tuple from its public ``sw.js``."""
    return await asyncio.to_thread(_fetch_latest_version)
