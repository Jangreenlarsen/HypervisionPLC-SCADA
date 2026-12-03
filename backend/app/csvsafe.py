"""Fælles CSV-hjælper (SIK-9, fund S-10): formel-neutralisering af tekstceller i alle eksporter. Kun stdlib."""

from __future__ import annotations

from typing import Any

_FORMULA_START = ("=", "+", "-", "@", "\t", "\r", "\n")


def cell(value: Any) -> Any:
    """CSV-celle: tekst der starter som en formel (=, +, -, @, tab, CR, LF) får ' foran, så Excel ikke udfører den.
    Kun tekst — tal (også negative) står uændret, så de stadig er tal i regnearket."""
    if isinstance(value, str) and value[:1] in _FORMULA_START:
        return "'" + value
    return value
