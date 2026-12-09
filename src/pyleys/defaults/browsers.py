"""Browser and device identities used by ``SocketConfig``."""

from __future__ import annotations

import platform
import sys
from dataclasses import dataclass
from typing import Literal

BrowserIdentity = tuple[str, str]
DeviceKind = Literal["Desktop", "App"]
AgentPlatform = Literal["WEB", "ANDROID", "IOS", "IPAD", "MACOS"]


@dataclass(frozen=True, slots=True)
class DeviceIdentity:
    """A device profile with the metadata required by the WhatsApp handshake."""

    os_name: str
    browser_name: str
    device_kind: DeviceKind
    agent_platform: AgentPlatform
    platform_type: str

    @property
    def display(self) -> str:
        return f"{self.browser_name} ({self.os_name})"

    @property
    def pairing_display(self) -> str:
        """Browser-style label accepted by the phone-number pairing endpoint."""
        if self.browser_name == "App":
            browser = "Chrome" if self.os_name == "Android" else "Safari"
        elif self.browser_name == "Desktop":
            browser = "Safari" if self.os_name == "Mac OS" else "Chrome"
        else:
            browser = self.browser_name
        os_name = {"Ubuntu": "Linux", "Chrome OS": "Linux", "iPad": "iOS"}.get(
            self.os_name, self.os_name
        )
        return f"{browser} ({os_name})"


_BROWSERS = ("Chrome", "Safari", "Firefox", "Opera", "Edge")
_OPERATING_SYSTEMS = ("Ubuntu", "Mac OS", "Windows", "Android", "iOS", "iPad", "Chrome OS")
_BROWSER_PLATFORM_TYPES = {
    "Chrome": "CHROME",
    "Safari": "SAFARI",
    "Firefox": "FIREFOX",
    "Opera": "OPERA",
    "Edge": "EDGE",
}


class Browsers:
    """Build legacy ``(operating_system, browser_name)`` identities."""

    @staticmethod
    def ubuntu(browser: str = "Chrome") -> BrowserIdentity:
        return "Ubuntu", browser

    @staticmethod
    def linux(browser: str = "Chrome") -> BrowserIdentity:
        return Browsers.ubuntu(browser)

    @staticmethod
    def mac_os(browser: str = "Chrome") -> BrowserIdentity:
        return "Mac OS", browser

    @staticmethod
    def windows(browser: str = "Chrome") -> BrowserIdentity:
        return "Windows", browser

    @staticmethod
    def android(browser: str = "Chrome") -> BrowserIdentity:
        """Build a legacy Android Web identity."""
        return "Android", browser

    @staticmethod
    def ios(browser: str = "Safari") -> BrowserIdentity:
        return "iOS", browser

    @staticmethod
    def ipad(browser: str = "Safari") -> BrowserIdentity:
        return "iPad", browser

    @staticmethod
    def chrome_os(browser: str = "Chrome") -> BrowserIdentity:
        return "Chrome OS", browser

    @staticmethod
    def appropriate(browser: str = "Chrome") -> BrowserIdentity:
        """Use the current OS name; unsupported OS names fall back to Ubuntu."""
        if hasattr(sys, "getandroidapilevel"):
            return "Android", browser
        os_name = {
            "Darwin": "Mac OS",
            "Windows": "Windows",
            "Android": "Android",
            "Linux": "Ubuntu",
        }.get(platform.system(), "Ubuntu")
        return os_name, browser


class _DeviceProfile:
    def __init__(
        self,
        os_name: str,
        device_kind: DeviceKind,
    ) -> None:
        self.os_name = os_name
        self.device_kind = device_kind
        self.browsers: tuple[str, ...] = _BROWSERS

    def _identity(self, browser_name: str) -> DeviceIdentity:
        if self.device_kind != "Desktop":
            raise ValueError(f"{self.os_name} app profiles only support .app()")
        if browser_name not in self.browsers:
            raise ValueError(f"unsupported browser {browser_name!r} for {self.os_name}")
        return DeviceIdentity(
            os_name=self.os_name,
            browser_name=browser_name,
            device_kind=self.device_kind,
            agent_platform="WEB",
            platform_type=_BROWSER_PLATFORM_TYPES[browser_name],
        )

    def chrome(self) -> DeviceIdentity:
        return self._identity("Chrome")

    def safari(self) -> DeviceIdentity:
        return self._identity("Safari")

    def firefox(self) -> DeviceIdentity:
        return self._identity("Firefox")

    def opera(self) -> DeviceIdentity:
        return self._identity("Opera")

    def edge(self) -> DeviceIdentity:
        return self._identity("Edge")


class _DesktopProfile(_DeviceProfile):
    def __init__(self, os_name: str, agent_platform: AgentPlatform = "WEB") -> None:
        super().__init__(os_name, "Desktop")
        self.agent_platform = agent_platform

    def desktop(self) -> DeviceIdentity:
        return DeviceIdentity(
            os_name=self.os_name,
            browser_name="Desktop",
            device_kind="Desktop",
            agent_platform=self.agent_platform,
            platform_type="DESKTOP",
        )


class _AppProfile(_DeviceProfile):
    def __init__(self, os_name: str, agent_platform: AgentPlatform, platform_type: str) -> None:
        self.os_name = os_name
        self.device_kind = "App"
        self.agent_platform = agent_platform
        self.app_platform_type = platform_type
        self.browsers = ("App",)

    def app(self) -> DeviceIdentity:
        return DeviceIdentity(
            os_name=self.os_name,
            browser_name="App",
            device_kind="App",
            agent_platform=self.agent_platform,
            platform_type=self.app_platform_type,
        )


class Devices:
    """Built-in device profiles with their recognized browsers."""

    android = _AppProfile("Android", "ANDROID", "ANDROID_PHONE")
    ios = _AppProfile("iOS", "IOS", "IOS_PHONE")
    ipad = _AppProfile("iPad", "IPAD", "IPAD")
    windows = _DesktopProfile("Windows")
    mac_os = _DesktopProfile("Mac OS", "MACOS")
    linux = _DesktopProfile("Ubuntu")
    chrome_os = _DesktopProfile("Chrome OS")


def validate_device_identity(identity: DeviceIdentity) -> DeviceIdentity:
    """Reject impossible or unknown identities before encoding a handshake."""
    if identity.os_name not in _OPERATING_SYSTEMS:
        raise ValueError(f"unsupported operating system {identity.os_name!r}")
    if identity.device_kind == "App":
        expected = {
            "Android": ("ANDROID", "ANDROID_PHONE"),
            "iOS": ("IOS", "IOS_PHONE"),
            "iPad": ("IPAD", "IPAD"),
        }.get(identity.os_name)
        if (
            expected != (identity.agent_platform, identity.platform_type)
            or identity.browser_name != "App"
        ):
            raise ValueError(f"invalid app identity for {identity.os_name}")
    elif identity.device_kind == "Desktop":
        if identity.os_name in ("Android", "iOS", "iPad"):
            raise ValueError(f"{identity.os_name} identities must use device_kind='App'")
        expected_agent_platform = (
            "MACOS"
            if identity.os_name == "Mac OS" and identity.browser_name == "Desktop"
            else "WEB"
        )
        if identity.agent_platform != expected_agent_platform:
            raise ValueError(
                f"{identity.os_name} {identity.browser_name} identities must use {expected_agent_platform}"
            )
        if identity.browser_name == "Desktop":
            if identity.platform_type != "DESKTOP":
                raise ValueError("desktop identities must use the DESKTOP platform type")
        elif (
            identity.browser_name not in _BROWSERS
            or identity.platform_type != _BROWSER_PLATFORM_TYPES[identity.browser_name]
        ):
            raise ValueError(f"invalid browser identity {identity.browser_name!r}")
    else:
        raise ValueError(f"unsupported device kind {identity.device_kind!r}")
    return identity
