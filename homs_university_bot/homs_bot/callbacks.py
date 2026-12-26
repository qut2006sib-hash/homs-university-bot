"""Short, stable Telegram choices. Always resolve against the allowed values."""

from __future__ import annotations

from collections.abc import Iterable
from hashlib import blake2s

MAX_BYTES = 64
MAX_ROW_ID = 2**63 - 1


def choice_data(prefix: str, value: str) -> str:
    """Keep existing short codes readable. A digest is only a lookup key."""
    raw = f"{prefix}:{value}"
    if raw.isascii() and len(raw) <= MAX_BYTES and ":" not in value and not value.startswith("~"):
        return raw
    # Longest prefix: need:<19-digit row id>:specialization_code.
    tag = blake2s(value.encode("utf-8"), digest_size=8).hexdigest()
    return f"{prefix}:~{tag}"


def resolve_choice(data: str, prefix: str, values: Iterable[str]) -> str | None:
    if len(data.encode("utf-8")) > MAX_BYTES:
        return None
    # Accept legacy short Arabic codes as well. Ambiguous choices are stale.
    matches = [
        value for value in values
        if data == choice_data(prefix, value) or data == f"{prefix}:{value}"
    ]
    return matches[0] if len(matches) == 1 else None


def decimal_id(raw: str) -> int | None:
    if not (1 <= len(raw) <= 19 and raw.isascii() and raw.isdecimal()):
        return None
    number = int(raw)
    return number if number <= MAX_ROW_ID else None
