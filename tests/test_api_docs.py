from __future__ import annotations

import inspect
from pathlib import Path

from pyleys.client import WhatsAppClient


def test_public_client_methods_are_in_both_api_references() -> None:
    root = Path(__file__).parents[1]
    public_methods = tuple(
        name
        for name, member in inspect.getmembers(WhatsAppClient, callable)
        if not name.startswith("_")
    )

    for language in ("en", "id"):
        reference = (root / "docs" / language / "API_REFERENCE.md").read_text(encoding="utf-8")
        missing = sorted(name for name in public_methods if f"{name}(" not in reference)
        assert not missing, f"{language} API reference is missing: {missing}"
