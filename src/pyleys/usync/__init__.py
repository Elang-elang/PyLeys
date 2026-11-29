"""USync queries, mirroring Baileys' WAUSync layer."""

from __future__ import annotations

from .query import (
    USyncDevice,
    USyncDevicesResult,
    USyncUserResult,
    build_usync_iq,
    extract_device_jids,
    parse_usync_result,
)

__all__ = [
    "USyncDevice",
    "USyncDevicesResult",
    "USyncUserResult",
    "build_usync_iq",
    "extract_device_jids",
    "parse_usync_result",
]
