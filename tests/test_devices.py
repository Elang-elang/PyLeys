from __future__ import annotations

from pyleys import DeviceIdentity, Devices
from pyleys.connection.handshake import build_login_payload, build_registration_payload
from pyleys.proto import WAProto_pb2 as proto
from pyleys.socket.socket import _companion_platform_id


def _registration_props(identity: DeviceIdentity) -> proto.DeviceProps:
    payload = build_registration_payload(
        registration_id=1,
        signed_identity_public=b"identity",
        signed_pre_key_id=1,
        signed_pre_key_public=b"pre-key",
        signed_pre_key_signature=b"signature",
        version=(2, 3000, 1043857760),
        browser=identity,
        country_code="US",
        sync_full_history=True,
    )
    props = proto.DeviceProps()
    props.ParseFromString(payload.devicePairingData.deviceProps)
    return props


def test_devices_expose_browser_catalog_and_device_profiles() -> None:
    assert Devices.android.browsers == ("App",)
    assert Devices.windows.browsers == ("Chrome", "Safari", "Firefox", "Opera", "Edge")
    assert Devices.android.app().device_kind == "App"
    assert Devices.windows.desktop().device_kind == "Desktop"
    assert Devices.chrome_os.chrome().os_name == "Chrome OS"
    assert Devices.mac_os.safari().browser_name == "Safari"
    assert Devices.linux.desktop().os_name == "Ubuntu"


def test_app_identity_builds_mobile_payload() -> None:
    identity = Devices.android.app()
    login = build_login_payload(
        user_jid="6285794219177@s.whatsapp.net",
        version=(2, 3000, 1043857760),
        browser=identity,
        country_code="ID",
        sync_full_history=True,
    )
    props = _registration_props(identity)

    assert login.userAgent.platform == proto.ClientPayload.UserAgent.Platform.ANDROID
    assert login.userAgent.device == "Desktop"
    assert not login.HasField("webInfo")
    assert props.os == "Android"
    assert props.platformType == proto.DeviceProps.PlatformType.ANDROID_PHONE
    assert identity.pairing_display == "Chrome (Android)"
    assert _companion_platform_id(identity) == "9"


def test_ios_and_ipad_app_profiles_use_matching_proto_platforms() -> None:
    for identity, expected_platform, expected_device_type in (
        (Devices.ios.app(), proto.ClientPayload.UserAgent.Platform.IOS, "IOS_PHONE"),
        (Devices.ipad.app(), proto.ClientPayload.UserAgent.Platform.IPAD, "IPAD"),
    ):
        login = build_login_payload(
            user_jid="6285794219177@s.whatsapp.net",
            version=(2, 3000, 1043857760),
            browser=identity,
            country_code="ID",
            sync_full_history=True,
        )
        props = _registration_props(identity)

        assert login.userAgent.platform == expected_platform
        assert login.userAgent.device == "Desktop"
        assert not login.HasField("webInfo")
        assert props.platformType == proto.DeviceProps.PlatformType.Value(expected_device_type)


def test_browser_identity_builds_desktop_payload_and_pairing_label() -> None:
    identity = Devices.mac_os.safari()
    login = build_login_payload(
        user_jid="6285794219177@s.whatsapp.net",
        version=(2, 3000, 1043857760),
        browser=identity,
        country_code="ID",
        sync_full_history=True,
    )
    props = _registration_props(identity)

    assert login.webInfo.webSubPlatform == proto.ClientPayload.WebInfo.WebSubPlatform.WEB_BROWSER
    assert login.userAgent.platform == proto.ClientPayload.UserAgent.Platform.WEB
    assert props.os == "Mac OS"
    assert props.platformType == proto.DeviceProps.PlatformType.SAFARI
    assert identity.display == "Safari (Mac OS)"
    assert _companion_platform_id(identity) == "6"


def test_windows_desktop_and_browser_have_distinct_handshake_profiles() -> None:
    desktop = Devices.windows.desktop()
    browser = Devices.windows.chrome()

    desktop_payload = build_login_payload(
        user_jid="6285794219177@s.whatsapp.net",
        version=(2, 3000, 1043857760),
        browser=desktop,
        country_code="ID",
        sync_full_history=True,
    )
    browser_payload = build_login_payload(
        user_jid="6285794219177@s.whatsapp.net",
        version=(2, 3000, 1043857760),
        browser=browser,
        country_code="ID",
        sync_full_history=True,
    )

    assert desktop_payload.userAgent.platform == proto.ClientPayload.UserAgent.Platform.WEB
    assert (
        desktop_payload.webInfo.webSubPlatform
        == proto.ClientPayload.WebInfo.WebSubPlatform.WIN_HYBRID
    )
    assert (
        browser_payload.webInfo.webSubPlatform
        == proto.ClientPayload.WebInfo.WebSubPlatform.WEB_BROWSER
    )
    assert _registration_props(desktop).platformType == proto.DeviceProps.PlatformType.DESKTOP
    assert _registration_props(browser).platformType == proto.DeviceProps.PlatformType.CHROME
    assert desktop.pairing_display == "Chrome (Windows)"
    assert _companion_platform_id(desktop) == "8"


def test_macos_desktop_uses_native_platform_and_darwin_subplatform() -> None:
    identity = Devices.mac_os.desktop()
    login = build_login_payload(
        user_jid="6285794219177@s.whatsapp.net",
        version=(2, 3000, 1043857760),
        browser=identity,
        country_code="ID",
        sync_full_history=True,
    )

    assert login.userAgent.platform == proto.ClientPayload.UserAgent.Platform.MACOS
    assert login.webInfo.webSubPlatform == proto.ClientPayload.WebInfo.WebSubPlatform.DARWIN
    assert identity.pairing_display == "Safari (Mac OS)"
    assert _companion_platform_id(identity) == "c"


def test_pairing_display_uses_common_os_names_for_ipad_and_chrome_os() -> None:
    assert Devices.ipad.app().pairing_display == "Safari (iOS)"
    assert Devices.chrome_os.desktop().pairing_display == "Chrome (Linux)"


def test_legacy_browser_tuple_still_builds_desktop_payload() -> None:
    payload = build_login_payload(
        user_jid="6285794219177@s.whatsapp.net",
        version=(2, 3000, 1043857760),
        browser=("Windows", "Edge"),
        country_code="US",
        sync_full_history=True,
    )

    assert payload.userAgent.platform == proto.ClientPayload.UserAgent.Platform.WEB
    assert payload.webInfo.webSubPlatform == proto.ClientPayload.WebInfo.WebSubPlatform.WEB_BROWSER


def test_invalid_device_and_browser_profiles_fail_before_encoding() -> None:
    import pytest

    with pytest.raises(ValueError, match=r"only support \.app"):
        Devices.android.chrome()
    with pytest.raises(ValueError, match="unsupported browser"):
        build_login_payload(
            user_jid="6285794219177@s.whatsapp.net",
            version=(2, 3000, 1043857760),
            browser=("Mac OS", "Chromium"),
            country_code="ID",
            sync_full_history=True,
        )
    with pytest.raises(ValueError, match="must use device_kind='App'"):
        build_login_payload(
            user_jid="6285794219177@s.whatsapp.net",
            version=(2, 3000, 1043857760),
            browser=DeviceIdentity("Android", "Chrome", "Desktop", "WEB", "CHROME"),
            country_code="ID",
            sync_full_history=True,
        )


def test_legacy_mobile_browser_tuple_remains_supported() -> None:
    payload = build_login_payload(
        user_jid="6285794219177@s.whatsapp.net",
        version=(2, 3000, 1043857760),
        browser=("Android", "Chrome"),
        country_code="ID",
        sync_full_history=True,
    )
    assert payload.userAgent.platform == proto.ClientPayload.UserAgent.Platform.WEB
