"""Ticker symbol normalization and validation."""

from __future__ import annotations

import re

_VALID = re.compile(r"^[A-Z][A-Z0-9]{0,6}([.][A-Z]{1,2})?$")


class InvalidSymbol(ValueError):
    pass


def normalize_symbol(raw: str) -> str:
    """Upper-case, trim, and turn class-share separators into a dot (brk-b, BRK/B -> BRK.B)."""
    if not isinstance(raw, str):
        raise InvalidSymbol("symbol must be text")
    symbol = raw.strip().upper().lstrip("$")
    symbol = re.sub(r"[/\- ]", ".", symbol)
    if not _VALID.match(symbol):
        raise InvalidSymbol(f"'{raw}' is not a valid US ticker symbol")
    return symbol
