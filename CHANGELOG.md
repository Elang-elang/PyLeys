# Changelog

<p align="center">
  <a href="CHANGELOG.md"><b>English</b></a> ·
  <a href="docs/id/CHANGELOG.md">Bahasa Indonesia</a>
</p>

All notable changes to PyLeys are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/), and versioning follows
[Semantic Versioning](https://semver.org/).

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

