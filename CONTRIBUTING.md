# Contributing

<p align="center">
  <a href="CONTRIBUTING.md"><b>English</b></a> ·
  <a href="docs/id/CONTRIBUTING.md">Bahasa Indonesia</a>
</p>

Thanks for contributing. PyLeys is a protocol-level WhatsApp Web client, so
safety, privacy, and abuse prevention matter as much as code quality.

PyLeys is maintained at
[`Elang-elang/PyLeys`](https://github.com/Elang-elang/PyLeys). Use GitHub issues
and pull requests, and coordinate large changes with the maintainer before
starting work.

## Ground Rules

- Do not commit WhatsApp auth state, QR codes, session databases, keys, or account data.
- Do not add features that facilitate spam, unsolicited automation, scraping, or abuse at scale.
- Keep runtime dependencies minimal. Dev-only dependencies are fine.
- Keep protocol behavior and public API changes focused; unrelated refactors belong in a separate change.
- Redact secrets from logs, screenshots, issues, and test fixtures. JIDs are usually fine; keys are not.

## Development Setup

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
```

## Quality Gates

Run these before considering a change complete:

```bash
ruff check .
ruff format --check .
python -m mypy src/pyleys
python -m pytest -q
```

Install the optional pre-commit hook when working on a longer change:

```bash
pre-commit install
```

The CI workflow targets Python 3.11 through 3.13.

## Project Structure

The package follows Baileys' layer boundaries. See the table in
[`README.md#project-layout`](README.md#project-layout). In short:

- `pyleys/types/` contains public payload and event types.
- `pyleys/socket/` contains `WASocket`, `SocketConfig`, and community helpers.
- `pyleys/defaults/` contains browser identities and protocol constants.
- `pyleys/utils/` contains shared async, byte, event, and JSON helpers.
- `pyleys/messages/` contains WAProto parsing and message builders.
- `client.py` is the high-level facade; lower layers are implementation details.

Import public objects from `pyleys` when practical. Avoid adding root-level
compatibility shims for internal module moves unless a published release needs
them.

## Generated Files

Two files are generated and excluded from linting/type-checking:

- `src/pyleys/wabinary/constants.py` (token tables vendored from Baileys)
- `src/pyleys/proto/WAProto_pb2.py` (protoc output)

To regenerate:

```bash
git clone https://github.com/WhiskeySockets/Baileys.git /path/to/Baileys
python3 tools/gen_wabinary_constants.py --baileys /path/to/Baileys
python3 tools/patch_waproto_for_protoc.py
protoc -Iproto --python_out=src/pyleys/proto proto/WAProto.proto
```

## API Design Guidelines

- Prefer `async` APIs at the public surface.
- Keep the user-facing API stable in `src/pyleys/client.py` and treat lower layers as internal.
- Follow the existing naming rules: `PascalCase` classes, `snake_case` functions/methods/fields, `SCREAMING_SNAKE_CASE` constants.
- Be conservative with breaking changes, even before 1.0. Document the reason and any migration step.
- Add or update tests when changing protocol handling, message serialization, auth, or media paths.

## Documentation

English is the default root language. The canonical bilingual documents live in
`docs/en/` and `docs/id/`. When behavior changes, update both language versions
or clearly mark the translated page as pending.

## Reporting Bugs

Open a GitHub issue with a minimal report containing:

- Python version and operating system
- `pyleys` version from `pyleys.__version__`
- Minimal reproduction steps
- Expected and actual behavior
- Relevant logs with auth state, keys, QR codes, and personal data removed
