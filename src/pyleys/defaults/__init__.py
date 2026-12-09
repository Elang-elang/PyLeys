"""Protocol defaults and client identities, mirroring Baileys' Defaults layer."""

from __future__ import annotations

from .browsers import BrowserIdentity, Browsers, DeviceIdentity, Devices
from .constants import (
    DEFAULT_CLIENT_DEVICE,
    DEFAULT_CLIENT_OS_BUILD_NUMBER,
    DEFAULT_CLIENT_OS_VERSION,
    DEFAULT_DEVICE_PROPS_VERSION,
    DEFAULT_ORIGIN,
    DEFAULT_WS_URL,
    DICT_VERSION,
    KEY_BUNDLE_TYPE,
    NOISE_MODE,
    NOISE_WA_HEADER,
    STATUS_JID,
    WA_ADV_ACCOUNT_SIG_PREFIX,
    WA_ADV_DEVICE_SIG_PREFIX,
    WA_ADV_HOSTED_ACCOUNT_SIG_PREFIX,
    WA_ADV_HOSTED_DEVICE_SIG_PREFIX,
    WA_CERT_ISSUER,
    WA_CERT_PUBLIC_KEY,
    WA_CERT_SERIAL,
)

__all__ = [
    "DEFAULT_CLIENT_DEVICE",
    "DEFAULT_CLIENT_OS_BUILD_NUMBER",
    "DEFAULT_CLIENT_OS_VERSION",
    "DEFAULT_DEVICE_PROPS_VERSION",
    "DEFAULT_ORIGIN",
    "DEFAULT_WS_URL",
    "DICT_VERSION",
    "KEY_BUNDLE_TYPE",
    "NOISE_MODE",
    "NOISE_WA_HEADER",
    "STATUS_JID",
    "WA_ADV_ACCOUNT_SIG_PREFIX",
    "WA_ADV_DEVICE_SIG_PREFIX",
    "WA_ADV_HOSTED_ACCOUNT_SIG_PREFIX",
    "WA_ADV_HOSTED_DEVICE_SIG_PREFIX",
    "WA_CERT_ISSUER",
    "WA_CERT_PUBLIC_KEY",
    "WA_CERT_SERIAL",
    "BrowserIdentity",
    "Browsers",
    "DeviceIdentity",
    "Devices",
]
