<h1 align="center">PyLeys</h1>

<p align="center">
  <em>Async Python client for the WhatsApp Web Multi-Device protocol, inspired by Baileys.</em>
</p>

<p align="center">
  <a href="https://github.com/Elang-elang/PyLeys/blob/master/docs/en/README.md"><b>English</b></a> ·
  <a href="https://github.com/Elang-elang/PyLeys/blob/master/docs/id/README.md">Bahasa Indonesia</a>
</p>

<p align="center">
  <a href="https://pypi.org/project/pyleys"><img src="https://img.shields.io/pypi/v/pyleys.svg?label=PyPI"></a>
  <br>
  <img alt="Python 3.11+" src="https://img.shields.io/badge/Python-3.11%2B-3776ab?style=for-the-badge&logo=python&logoColor=white">
  <a href="https://github.com/Elang-elang/PyLeys/blob/master/LICENSE"><img alt="MIT License" src="https://img.shields.io/badge/License-MIT-22c55e?style=for-the-badge"></a>
  <img alt="Actively developed" src="https://img.shields.io/badge/Status-actively%20developed-16a34a?style=for-the-badge">
  <a href="https://github.com/astral-sh/ruff"><img alt="Ruff" src="https://img.shields.io/badge/Style-ruff-261230?style=for-the-badge"></a>
</p>

PyLeys is an async Python client for the WhatsApp Web Multi-Device protocol,
inspired by Baileys and focused on a broad, Pythonic public API and event model.

## Contents

- [What this is](#what-this-is)
- [Capabilities and limitations](#capabilities-and-limitations)
- [Installation](#installation)
- [Quickstart](#quickstart)
- [Events](#events)
- [Sending messages](#sending-messages)
- [Authentication and cache](#authentication-and-cache)
- [Groups, communities, and calls](#groups-communities-and-calls)
- [Project layout](#project-layout)
- [Examples](#examples)
- [Development](#development)
- [Project links](#project-links)
- [Credits](#credits)

## What this is

- WebSocket protocol client with no browser automation
- QR and phone-number pairing with multi-device session persistence
- `asyncio` API for receiving stanzas/events and sending messages
- Minimal runtime dependencies: `websockets`, `protobuf`, `cryptography`
- Pythonic message builders and typed public payloads
- Durable local cache for chats, contacts, and message text

## Capabilities and limitations

What works today:

- MD session login and QR pairing
- Automatic reconnect after unexpected transport/server closes
- 1:1 and group Signal E2E message encryption/decryption
- Text, media, interactive, poll, location, contact, reaction, edit, delete, and pin sends
- Media download/decrypt for images, audio, documents, video, and stickers
- Group, community, newsletter, business-profile, catalog, profile, and app-state helpers
- Best-effort contact/profile metadata and history sync

Important limitations:

- Missing voice-note and audio-sticker waveforms are generated when FFmpeg is
  available; video thumbnails still need to be supplied with `jpeg_thumbnail`
- FFmpeg and ffprobe are optional external tools for outgoing media normalization;
  without them, PyLeys keeps the current input handling
- App-state sync is best-effort and depends on keys from the primary phone
- Chat history requires an anchored per-chat request; full history export is disabled
- Rich HTML/Rich Response uses an undocumented WhatsApp format and **may not work
  on some devices or WhatsApp versions**
- Protocol behavior can change when WhatsApp updates its services

## Legal and safety

PyLeys is not affiliated with WhatsApp or Meta. Unofficial clients may violate
the WhatsApp Terms of Service. You are responsible for compliance and for
preventing abuse such as spam or unsolicited automation.

## Installation

Install from PyPI:

```bash
python -m pip install pyleys
```

Install the separate terminal CLI when you want the setup wizard and REPL:

```bash
python -m pip install pyleys-cli
```

The `examples/login_qr.py` and `examples/simple_cli.py` examples can also render
QR codes as terminal art and SVG with `python -m pip install "pyleys[qrcode]"`.
The core package's `pyleys[all]` extra includes its optional library dependencies;
it does not install the separate CLI package.

## Quickstart

```python
import asyncio

from pyleys import Devices, SocketConfig, make_wa_client


async def main() -> None:
    client = await make_wa_client(
        auth_folder="./auth",
        config=SocketConfig(browser=Devices.mac_os.chrome(), country_code="ID"),
    )

    async def on_update(update) -> None:
        if update.qr:
            print("QR string:", update.qr)
        if update.connection:
            print("connection:", update.connection)

    async def on_messages(upsert) -> None:
        for message in upsert.messages:
            print(upsert.type, message.key.remote_jid, message.message)

    client.on("connection.update", on_update)
    client.on("messages.upsert", on_messages)
    await client.connect()
    await asyncio.Event().wait()


asyncio.run(main())
```

For phone-number pairing, call `await client.request_pairing_code(phone_number)`
after the socket opens, then enter the code in WhatsApp → Linked devices.

## Events

`messages.upsert` emits a `MessageUpsert` with a `type` of `"notify"` for live
messages or `"append"` for offline/history messages. The earlier
`message.decrypted` event remains available.

```python
from pyleys import ConnectionUpdate, MessageUpsert


async def on_messages(event: MessageUpsert) -> None:
    for message in event.messages:
        print(message.key.remote_jid, message.key.id, message.key.from_me)


async def on_connection(event: ConnectionUpdate) -> None:
    print(event.connection, event.qr, event.last_disconnect)


client.on("messages.upsert", on_messages)
client.on("connection.update", on_connection)
```

`MessageUpsert.messages` contains `WAMessage` objects. Their `key` is a
`WAMessageKey`; `message_timestamp` is a Unix timestamp; `message` is the
decoded WAProto protobuf; and `push_name` is the sender display name when
available. `quoted_message` contains the quoted key, text, and protobuf.

`iter_messages()` is an async-iterator alternative to callbacks:

```python
incoming = client.iter_messages()  # register before connect()
await client.connect()

async for batch in incoming:
    for message in batch.messages:
        print(message.key.remote_jid, message.message)
```

## Sending messages

`send_message()` accepts one `MessageContent` mapping; use `{"text": ...}` for text. Media inputs may be bytes-like values, `pathlib.Path`, a local path string, or an HTTP(S) URL.

```python
await client.send_message(jid, {"text": "Hello"})
await client.send_message(jid, {"image": Path("photo.jpg"), "caption": "Hi"})
await client.send_message(jid, {"audio": Path("song.mp3")})
await client.send_message(jid, {"audio": audio_bytes, "ptt": True})
await client.send_message(jid, {"location": {"latitude": -6.2, "longitude": 106.8}})
await client.send_message(
    jid, {"buttons": {"text": "Choose", "buttons": [{"text": "Yes", "id": "yes"}]}}
)
# Experimental internal format: may not work on some devices or WhatsApp versions.
await client.send_message(jid, {"rich_html": {"html": "<b>Hello</b>"}})
```

For interactive replies, listen to `messages.upsert`;
`extract_message_text(message.message)` returns the selected button/list text
where available. Rich HTML and Rich Response use an undocumented internal
WhatsApp format and **may not work on some devices or WhatsApp versions**.
JavaScript is not guaranteed to run, so examples use static HTML.

### Message builders

`MessageBuilder` and chainable builders such as `ButtonMessage`,
`ListMessage`, and `ImageMessage` return plain mappings ready for
`send_message()`. Media upload, validation, and quoting still happen in the
send path.

```python
from pyleys import MessageBuilder
from pyleys.messages import ButtonMessage

payload = ButtonMessage().text("Choose an answer").button("Yes", "yes").button("No", "no").build()
await client.send_message(jid, payload)

payload = MessageBuilder.image(Path("photo.jpg"), caption="Photo", quoted=incoming)
await client.send_message(jid, payload)
```

Quoted replies accept a `WAMessage`, `QuotedMessage`, or `WAMessageKey` through
the common `quoted=` option. Quoting is not applied to newsletter messages.

## Authentication and cache

`make_wa_client()` supports three auth layouts:

- `auth_folder`: Baileys-compatible multi-file folder
- `auth_file`: one JSON file
- `auth_database`: SQLite database

```python
client = await make_wa_client(auth_file="./session.json")
client = await make_wa_client(auth_database="./session.sqlite3")
```

The chat cache remains separate for folder/JSON auth and defaults to
`pyleys.sqlite3` beside the auth location. SQLite auth can share its database
with the chat cache; pass `store_path` to place it elsewhere. The cache stores
chat/contact metadata and extracted plaintext text, not raw protobufs or
downloaded media.

Auth files contain login secrets. Keep them private and out of version control.

Unexpected WebSocket/server closes reconnect automatically by default. Retries
start after one second and back off to 30 seconds. Calling `disconnect()` stops
retrying; set `SocketConfig(auto_reconnect=False)` to opt out.

## Groups, communities, and calls

```python
community = await client.create_community("Team", "Team announcements")
groups = await client.fetch_community_groups(community.id)
if groups.linked_groups:
    await client.send_message(groups.linked_groups[0].id, {"text": "Hello community"})
```

Incoming call offers arrive as `stanza.call` nodes. PyLeys sends the protocol
ACK and offer receipt automatically; pass the offer node to `reject_call()` to
reject it:

```python
async def reject_incoming_call(stanza) -> None:
    if any(getattr(child, "tag", None) == "offer" for child in (stanza.content or [])):
        await client.reject_call(stanza)


client.on("stanza.call", reject_incoming_call)
```

Call-link creation is supported; outgoing calls and WebRTC media negotiation are
not implemented.

## Project layout

The package follows Baileys' layer boundaries instead of keeping every module at
the package root:

| Path | Responsibility | Baileys analog |
|---|---|---|
| `defaults/` | Browser identities and protocol constants | `Defaults` |
| `socket/` | `WASocket`, `SocketConfig`, group/community helpers | `Socket` |
| `types/` | Public payload, event, and message builder types | `Types` |
| `utils/` | Async helpers, byte helpers, event emitter, JSON | `Utils` |
| `media/` | Media encryption/decryption and metadata probes | `Utils/messages-media` |
| `usync/` | Device and LID resolution queries | `WAUSync` |
| `wabinary/` | Binary node codec and JID helpers | `WABinary` |
| `signal/` | Signal protocol, sessions, and Sender Keys | `Signal` |
| `auth/` | Credential and key persistence backends | Auth utilities |
| `appstate/` | App-state snapshot and patch processing | App-state utilities |
| `messages/` | WAProto decode/encode and message builders | `Utils/messages` |
| `connection/` | WebSocket transport and login payloads | `Socket/socket` |
| `proto/` | Generated `WAProto` bindings | `WAProto` |
| `client.py` | High-level public facade | `makeWASocket` surface |
| `store.py` | Local chat, contact, and message cache | Local store |

Keep public imports through `pyleys` where possible. Lower layers are grouped so
the socket, type, utility, and protocol boundaries stay visible.

## Examples

Install and initialize the separate CLI package:

```bash
python -m pip install pyleys-cli
pyleys-cli init
pyleys-cli run --mode repl
```

`init` creates `PyLeys.toml`; edit its auth, socket, and callback settings before
running. Use `pyleys-cli run --mode listen` to disable the interactive REPL while
still listening for messages and dispatching configured callbacks. Callback
functions receive `(client, MessageUpsert)` and run trusted local Python code.

For a source example that uses the Python API directly, see
`examples/simple_cli.py`.

QR-only helper:

```bash
python examples/login_qr.py
```

Automated end-to-end smoke test against a real linked account:

```bash
tools/e2e_smoke.sh --jid <your-jid> --auth ./auth
```

### Fetching older chat history safely

Do not request a full phone-history export. Run `appsync`, leave the client
connected so recent messages populate the local cache, then use
`sync_chat <jid> <count>` from the CLI. The request needs one locally stored
message in that chat as an anchor, matching Baileys' history API.

## Development

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"

ruff check .
ruff format .
python -m mypy src/pyleys
python -m pytest -q
```

Optional pre-commit hooks:

```bash
pre-commit install
```

## Project links

- GitHub: [Elang-elang/PyLeys](https://github.com/Elang-elang/PyLeys)
- PyPI: [pyleys](https://pypi.org/project/pyleys/)

## Regenerating generated files

`wabinary` token tables are generated from a Baileys checkout:

```bash
git clone https://github.com/WhiskeySockets/Baileys.git /path/to/Baileys
python3 tools/gen_wabinary_constants.py --baileys /path/to/Baileys
```

`proto/WAProto.proto` is vendored from Baileys and patched for `protoc`:

```bash
python3 tools/patch_waproto_for_protoc.py
protoc -Iproto --python_out=src/pyleys/proto proto/WAProto.proto
```

## Documentation

- [English API reference](https://github.com/Elang-elang/PyLeys/blob/master/docs/en/API_REFERENCE.md)
- [Referensi API Bahasa Indonesia](https://github.com/Elang-elang/PyLeys/blob/master/docs/id/API_REFERENCE.md)

## Credits

- Inspired by the Baileys TypeScript library (MIT): https://github.com/WhiskeySockets/Baileys
- Maintained by Elang Muhammad

## Contributing

See [`CONTRIBUTING.md`](https://github.com/Elang-elang/PyLeys/blob/master/CONTRIBUTING.md), [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md),
and [`SECURITY.md`](https://github.com/Elang-elang/PyLeys/blob/master/SECURITY.md).
