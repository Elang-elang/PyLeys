from __future__ import annotations

from pyleys.socket import SocketConfig


def test_default_config_advertises_current_baileys_web_version() -> None:
    assert SocketConfig().version == (2, 3000, 1043857760)


def test_default_config_uses_current_baileys_mac_chrome_fingerprint() -> None:
    assert SocketConfig().browser == ("Mac OS", "Chrome")


def test_websocket_frame_size_is_bounded_and_configurable() -> None:
    assert SocketConfig().max_size == 64 * 1024 * 1024
    assert SocketConfig(max_size=None).max_size is None


def test_websocket_frame_size_must_be_positive() -> None:
    import pytest

    with pytest.raises(ValueError, match="max_size"):
        SocketConfig(max_size=0)
