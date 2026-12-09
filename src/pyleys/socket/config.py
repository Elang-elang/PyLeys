from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from ..defaults import DEFAULT_WS_URL, BrowserIdentity, Browsers, DeviceIdentity


@dataclass(slots=True)
class SocketConfig:
    """WebSocket identity, timing, history-sync, and reconnect settings.

    Prefer a typed profile such as ``Devices.windows.desktop()`` or
    ``Devices.android.app()`` for ``browser``. ``Browsers`` helpers remain
    available for legacy ``(operating_system, browser_name)`` identities.
    ``version="latest"`` fetches the current WhatsApp Web revision on first
    connect. Timeout and interval values are expressed in seconds.
    """

    ws_url: str = DEFAULT_WS_URL
    version: tuple[int, int, int] | Literal["latest"] = "latest"
    browser: BrowserIdentity | DeviceIdentity = field(default_factory=Browsers.mac_os)
    country_code: str = "US"

    connect_timeout_s: float = 20.0
    max_size: int | None = 64 * 1024 * 1024
    keep_alive_interval_s: float = 30.0
    auto_reconnect: bool = True
    reconnect_delay_s: float = 1.0
    reconnect_max_delay_s: float = 30.0

    sync_full_history: bool = True
    verify_certificates: bool = True

    headers: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.version != "latest" and (
            not isinstance(self.version, tuple)
            or len(self.version) != 3
            or any(type(part) is not int for part in self.version)
        ):
            raise ValueError("version must be 'latest' or a tuple of three integers")
        if self.max_size is not None and self.max_size <= 0:
            raise ValueError("max_size must be positive or None")
