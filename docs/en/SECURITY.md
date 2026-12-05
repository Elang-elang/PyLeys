# Security Policy

<p align="center">
  <a href="SECURITY.md"><b>English</b></a> ·
  <a href="../id/SECURITY.md">Bahasa Indonesia</a>
</p>

## Security Updates

PyLeys is maintained at
[`Elang-elang/PyLeys`](https://github.com/Elang-elang/PyLeys) and distributed as
`pyleys`.

Security fixes are applied to the latest source snapshot on a best-effort basis.

## Reporting a Vulnerability

Do not publish vulnerability details, auth state, keys, QR codes, or account
data in a public place.

Use GitHub private vulnerability reporting or a private maintainer contact
rather than a public issue. Include:

- affected file or protocol path
- steps to reproduce
- impact and whether account data is exposed
- a minimal proof of concept with secrets removed

## Sensitive Data

Treat the following as secrets:

- auth folders and session JSON/SQLite files
- Signal identity, session, sender-key, and pre-key material
- pairing codes and QR payloads
- message keys and decrypted media

Never commit these files or attach them to reports. Keep auth directories out of
version control and restrict filesystem permissions on shared machines.

Auth files and SQLite databases use restrictive permissions, but PyLeys does not encrypt their contents. Treat filesystem access, backups, and copied sessions as credential exposure risks.

## Abuse and Safety

This is an unofficial WhatsApp Web client implementation. Features that could
facilitate spam, unsolicited automation, scraping, or account compromise may be
declined even if they are technically possible. Maintainers may also remove
features that create unacceptable abuse or security risk.
