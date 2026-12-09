# Changelog

<p align="center">
  <a href="CHANGELOG.md"><b>English</b></a> ·
  <a href="docs/id/CHANGELOG.md">Bahasa Indonesia</a>
</p>

All notable changes to PyLeys are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/), and versioning follows
[Semantic Versioning](https://semver.org/).

## [0.1.5b5] - 2026-12-09

### Changed

- Device and browser profiles have been tested successfully for WhatsApp linking. Documentation now recommends `Devices` for `SocketConfig.browser` and retains `Browsers` as the legacy tuple API.
- Public API documentation and examples use `WAClient` as the high-level client name.

## [0.1.5b0] - 2026-12-06

### Added

- `Devices` profiles for desktop, app, and browser identities across Windows, Mac OS, Ubuntu/Linux, Chrome OS, Android, iOS, and iPad; legacy `Browsers` tuples remain supported.
- Standalone `pyleys-cli` distribution with `init`/`run`, a TOML configuration, and message callbacks.
- `get_latest_version()` fetches the current WhatsApp Web version from `sw.js`; `SocketConfig.version` now resolves `"latest"` on first connection.
- `EventError` replaces the old `EventEmitterError` public name.
- Optional FFmpeg-based media normalization and waveform generation for outgoing media.
- `MediaConversionError` for FFmpeg probing, conversion, and waveform failures.

### Changed

- Package metadata now identifies PyLeys as Beta.
- `MessageBuilder.sticker()` accepts sticker audio fields; the separate `sticker_audio()` builder was removed.
- Incoming message processing is bounded and applies receive backpressure; background task failures are reported through the hierarchical error events.
- Failed socket handshakes now close and reset the partial connection; persistent auth stores use an exclusive cross-process lease while connected.
- Auth file writes use unpredictable, exclusive temporary files. Outgoing media paths are staged, encrypted, and uploaded using bounded file chunks.
- With FFmpeg and ffprobe available, outgoing images, voice notes, videos, raster stickers, and sticker audio are normalized to compatible formats. Without them, existing behavior remains; media downloads are unchanged.

### Fixed

- Windows Desktop now advertises `WIN_HYBRID`; browser profiles stay on `WEB_BROWSER`, App payloads omit `webInfo`, and pairing displays use browser/OS labels.
- Signal session lookup now resolves mapped phone-number JIDs to LIDs for every message variant and reports failed pre-key setup before encryption.

## [0.1.0a3] - 2026-11-30

### Changed

- Auth constructors now use `config=` consistently, and client mixins import focused dependencies instead of the shared import bag.
- Listener failures use hierarchical `error.*` events with typed `EventError` payloads; internal protocol-handler failures are reported before being re-raised.
- Public event and handshake queues now have bounded delivery, drain on client shutdown, and expose queue depth. `flush()` is asynchronous to preserve backpressure.
- Media downloads verify MACs by default, reject local/private URL targets, enforce a 256 MiB default limit, and use configurable timeouts.
- WebSocket frames default to a configurable 64 MiB limit; auth storage uses restrictive permissions and atomic file updates.
- App-state decoding now raises typed errors for invalid versions and index JSON instead of silently resetting or skipping them.
- `SQLiteStore` reads remain memory-backed while writes run asynchronously in a worker thread; client factories load the initial cache off-loop.
- Media requests pin the validated DNS address through the HTTP/TLS connection and expose `download_message_media_stream()` for chunked decrypted output.
- Pairing-code requests now return `None` unless the auth state is both unregistered and missing a linked identity.
- `download_message_media(..., stream=True)` now returns the typed media async iterator while preserving the default bytes result.
- Client, Signal, and app-state exceptions now share the public `PyLeysError` hierarchy; `WAClient` is exported as the high-level client name.
- `send_message()` now follows Baileys' content mapping shape; text uses `{"text": ...}`.
- Sticker audio is sent through the `sticker` content with optional sibling `audio` fields.
- Split the high-level client into domain mixins under `pyleys.client`.

### Added

- `relay_message()` for sending a prepared WAProto `Message`.
- Sticker pack EXIF fields (`creator`, `name_pack`, `pack_id`, and `emojis`) and
  protobuf sticker flags for Lottie, accessibility labels, and AI-created stickers.

## [0.1.0a2] - 2026-11-29

### Fixed

- Documentation code, README.md is problematic for displaying documentation.

## [0.1.0a1] - 2026-11-29

### Added

- PyLeys package and public API
- QR and phone-number pairing with multi-device auth persistence
- Automatic reconnect with capped backoff after unexpected transport closes
- One-to-one and group Signal E2E message encryption/decryption
- Unified `send_message()` API for text, media, buttons, lists, native flows,
  carousels, events, products, polls, locations, contacts, reactions, edits,
  deletes, pins, and raw protobuf messages
- Fluent message builders in `pyleys.messages` for common send payloads
- Quoted-message extraction and `quoted=` send support
- Media send/download support for images, video, audio, voice notes, stickers,
  sticker-audio, and documents
- SQLite auth backends and a durable local chat/contact/message cache
- Group, community, newsletter, business-profile, catalog, profile, call-link,
  and app-state helper APIs
- Typed public payloads and event types under `pyleys.types`
- Experimental Rich HTML/Rich Response builders with an explicit compatibility
  warning for unsupported devices and WhatsApp versions
- Bilingual documentation with English defaults and Indonesian translations

### Changed

- Package layout grouped into Baileys-like layers: `defaults`, `socket`,
  `types`, `utils`, `media`, `usync`, `wabinary`, `signal`, `auth`, `appstate`,
  `messages`, `connection`, and `proto`
- Runtime helpers moved from `pyleys.util` to `pyleys.utils`
- Socket configuration and community helpers moved under `pyleys.socket`
- Handshake helpers moved under `pyleys.connection`
- Media helpers moved under `pyleys.media`
- USync helpers moved under `pyleys.usync`

### Fixed

- Rich HTML documentation now uses static HTML and warns that JavaScript is not
  guaranteed to run
- Rich message sends emit a runtime warning when they rely on the internal
  WhatsApp Rich Response format
- Readable text extraction covers button, list, native-flow, and rich-response
  messages

### Security

- Auth state, keys, QR codes, and account data must not be committed or shared
- Rich HTML is treated as experimental because it uses an undocumented internal
  WhatsApp format

