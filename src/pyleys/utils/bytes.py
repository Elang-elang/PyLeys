from __future__ import annotations

import base64
from dataclasses import dataclass


def b64encode(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def b64decode(data: str) -> bytes:
    return base64.b64decode(data.encode("ascii"))


def b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64url_decode(data: str) -> bytes:
    pad = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode((data + pad).encode("ascii"))


@dataclass(frozen=True, slots=True)
class Crockford32:
    """Minimal Crockford Base32 helpers used for pairing-code style flows."""

    alphabet: str = "123456789ABCDEFGHJKLMNPQRSTVWXYZ"

    def encode(self, data: bytes) -> str:
        value = 0
        bit_count = 0
        output: list[str] = []
        for byte in data:
            value = (value << 8) | byte
            bit_count += 8
            while bit_count >= 5:
                output.append(self.alphabet[(value >> (bit_count - 5)) & 31])
                bit_count -= 5
            value &= (1 << bit_count) - 1
        if bit_count:
            output.append(self.alphabet[(value << (5 - bit_count)) & 31])
        return "".join(output)
