"""Browser identity builders matching the ``SocketConfig.browser`` tuple."""

from __future__ import annotations

import platform
import sys

BrowserIdentity = tuple[str, str]


class Browsers:
    """Build common ``(operating_system, browser_name)`` identities."""

    @staticmethod
    def ubuntu(browser: str = "Chrome") -> BrowserIdentity:
        return "Ubuntu", browser

    @staticmethod
    def mac_os(browser: str = "Chrome") -> BrowserIdentity:
        return "Mac OS", browser

    @staticmethod
    def windows(browser: str = "Chrome") -> BrowserIdentity:
        return "Windows", browser

    @staticmethod
    def android(browser: str = "Chrome") -> BrowserIdentity:
        """Build an experimental Android identity; WhatsApp compatibility is not guaranteed."""
        return "Android", browser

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
