from __future__ import annotations

import hashlib
from typing import Any

from ..defaults import (
    DEFAULT_CLIENT_DEVICE,
    DEFAULT_CLIENT_OS_BUILD_NUMBER,
    DEFAULT_CLIENT_OS_VERSION,
    DEFAULT_DEVICE_PROPS_VERSION,
    KEY_BUNDLE_TYPE,
    BrowserIdentity,
    DeviceIdentity,
)
from ..defaults.browsers import validate_device_identity
from ..exceptions import HandshakeError
from ..wabinary.jid import jid_decode


def encode_big_endian(value: int, length: int = 4) -> bytes:
    v = value
    out = bytearray(length)
    for i in range(length - 1, -1, -1):
        out[i] = v & 0xFF
        v >>= 8
    return bytes(out)


def _get_proto() -> Any:
    try:
        from ..proto import WAProto_pb2 as proto

        return proto
    except Exception as e:  # pragma: no cover
        raise HandshakeError(f"failed to import WAProto protobufs: {e}") from e


def _get_web_subplatform(proto: Any, *, identity: DeviceIdentity, sync_full_history: bool) -> int:
    # Mirrors Baileys' PLATFORM_MAP heuristic.
    web_subplatform = proto.ClientPayload.WebInfo.WebSubPlatform.WEB_BROWSER
    platform_map = {
        "Mac OS": proto.ClientPayload.WebInfo.WebSubPlatform.DARWIN,
        "Windows": proto.ClientPayload.WebInfo.WebSubPlatform.WIN_HYBRID,
    }
    if (
        sync_full_history
        and identity.browser_name == "Desktop"
        and identity.os_name in platform_map
    ):
        web_subplatform = platform_map[identity.os_name]
    return int(web_subplatform)


def _device_identity(browser: BrowserIdentity | DeviceIdentity) -> DeviceIdentity:
    if isinstance(browser, DeviceIdentity):
        return validate_device_identity(browser)
    os_name, browser_name = browser
    platform_type = {
        "Chrome": "CHROME",
        "Safari": "SAFARI",
        "Firefox": "FIREFOX",
        "Opera": "OPERA",
        "Edge": "EDGE",
        "Desktop": "DESKTOP",
    }.get(browser_name)
    if os_name not in ("Ubuntu", "Mac OS", "Windows", "Android", "iOS", "iPad", "Chrome OS"):
        raise ValueError(f"unsupported operating system {os_name!r}")
    if platform_type is None:
        raise ValueError(f"unsupported browser {browser_name!r}")
    # Keep old tuples usable as explicit web identities, including mobile OS labels.
    return DeviceIdentity(
        os_name=os_name,
        browser_name=browser_name,
        device_kind="Desktop",
        agent_platform="WEB",
        platform_type=platform_type,
    )


def build_login_payload(
    *,
    user_jid: str,
    version: tuple[int, int, int],
    browser: BrowserIdentity | DeviceIdentity,
    country_code: str,
    sync_full_history: bool,
) -> Any:
    proto = _get_proto()

    decoded = jid_decode(user_jid)
    if not decoded or not decoded.user:
        raise HandshakeError(f"invalid user jid for login payload: {user_jid}")

    identity = _device_identity(browser)
    user_agent = proto.ClientPayload.UserAgent(
        appVersion=proto.ClientPayload.UserAgent.AppVersion(
            primary=version[0], secondary=version[1], tertiary=version[2]
        ),
        platform=getattr(proto.ClientPayload.UserAgent.Platform, identity.agent_platform),
        releaseChannel=proto.ClientPayload.UserAgent.ReleaseChannel.RELEASE,
        osVersion=DEFAULT_CLIENT_OS_VERSION,
        device=DEFAULT_CLIENT_DEVICE,
        osBuildNumber=DEFAULT_CLIENT_OS_BUILD_NUMBER,
        localeLanguageIso6391="en",
        mnc="000",
        mcc="000",
        localeCountryIso31661Alpha2=country_code,
    )

    payload = proto.ClientPayload(
        connectType=proto.ClientPayload.ConnectType.WIFI_UNKNOWN,
        connectReason=proto.ClientPayload.ConnectReason.USER_ACTIVATED,
        userAgent=user_agent,
        passive=True,
        pull=True,
        username=int(decoded.user),
        # A pending phone-number pairing has a user JID without a device suffix.
        # Baileys omits this proto field in that case; protobuf's default is 0.
        device=int(decoded.device or 0),
        lidDbMigrated=False,
    )
    if identity.device_kind != "App":
        payload.webInfo.webSubPlatform = _get_web_subplatform(
            proto,
            identity=identity,
            sync_full_history=sync_full_history,
        )
    return payload


def build_registration_payload(
    *,
    registration_id: int,
    signed_identity_public: bytes,
    signed_pre_key_id: int,
    signed_pre_key_public: bytes,
    signed_pre_key_signature: bytes,
    version: tuple[int, int, int],
    browser: BrowserIdentity | DeviceIdentity,
    country_code: str,
    sync_full_history: bool,
) -> Any:
    """
    Build the ClientPayload used when linking a new companion device.

    This mirrors Baileys' `generateRegistrationNode` shape.
    """

    proto = _get_proto()

    app_version_md5 = hashlib.md5(".".join(map(str, version)).encode("utf-8")).digest()

    identity = _device_identity(browser)
    try:
        platform_type = proto.DeviceProps.PlatformType.Value(identity.platform_type)
    except ValueError as exc:
        raise HandshakeError(f"unsupported device platform type: {identity.platform_type}") from exc

    # Keep this intentionally small; WhatsApp may add fields frequently.
    props_version = proto.DeviceProps.AppVersion(
        primary=DEFAULT_DEVICE_PROPS_VERSION[0],
        secondary=DEFAULT_DEVICE_PROPS_VERSION[1],
        tertiary=DEFAULT_DEVICE_PROPS_VERSION[2],
    )
    device_props = proto.DeviceProps(
        os=identity.os_name,
        platformType=platform_type,
        requireFullSync=sync_full_history,
        historySyncConfig=proto.DeviceProps.HistorySyncConfig(
            storageQuotaMb=10240,
            inlineInitialPayloadInE2EeMsg=True,
            supportCallLogHistory=False,
            supportBotUserAgentChatHistory=True,
            supportCagReactionsAndPolls=True,
            supportBizHostedMsg=True,
            supportRecentSyncChunkMessageCountTuning=True,
            supportHostedGroupMsg=True,
            supportFbidBotChatHistory=True,
            supportMessageAssociation=True,
            supportGroupHistory=False,
        ),
        version=props_version,
    )
    device_props_bytes = device_props.SerializeToString()

    user_agent = proto.ClientPayload.UserAgent(
        appVersion=proto.ClientPayload.UserAgent.AppVersion(
            primary=version[0], secondary=version[1], tertiary=version[2]
        ),
        platform=getattr(proto.ClientPayload.UserAgent.Platform, identity.agent_platform),
        releaseChannel=proto.ClientPayload.UserAgent.ReleaseChannel.RELEASE,
        osVersion=DEFAULT_CLIENT_OS_VERSION,
        device=DEFAULT_CLIENT_DEVICE,
        osBuildNumber=DEFAULT_CLIENT_OS_BUILD_NUMBER,
        localeLanguageIso6391="en",
        mnc="000",
        mcc="000",
        localeCountryIso31661Alpha2=country_code,
    )

    pairing_data = proto.ClientPayload.DevicePairingRegistrationData(
        buildHash=app_version_md5,
        deviceProps=device_props_bytes,
        eRegid=encode_big_endian(registration_id),
        eKeytype=KEY_BUNDLE_TYPE,
        eIdent=signed_identity_public,
        eSkeyId=encode_big_endian(signed_pre_key_id, 3),
        eSkeyVal=signed_pre_key_public,
        eSkeySig=signed_pre_key_signature,
    )

    payload = proto.ClientPayload(
        connectType=proto.ClientPayload.ConnectType.WIFI_UNKNOWN,
        connectReason=proto.ClientPayload.ConnectReason.USER_ACTIVATED,
        userAgent=user_agent,
        passive=False,
        pull=False,
        devicePairingData=pairing_data,
    )
    if identity.device_kind != "App":
        payload.webInfo.webSubPlatform = _get_web_subplatform(
            proto,
            identity=identity,
            sync_full_history=sync_full_history,
        )
    return payload
