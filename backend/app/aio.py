"""Asyncio-hjælpere.

`asyncio.wait_for` i Python 3.11 (Debian 12 / Raspberry Pi OS bookworm) kan sluge en annullering: bliver det ventede
færdigt i samme øjeblik, som opgaven annulleres, returnerer den resultatet i stedet for at kaste CancelledError
(cpython gh-86296, rettet i 3.12). En baggrundsløkke kører så videre efter `cancel()`, og nedlukningen, der venter på
den, hænger for evigt (fundet i CI 2026-12-01). `asyncio.timeout()` tæller annulleringer korrekt.
"""

from __future__ import annotations

import asyncio
from typing import Awaitable, TypeVar

T = TypeVar("T")


async def wait_for(aw: Awaitable[T], timeout: float | None) -> T:
    """Som `asyncio.wait_for`, men en annullering går aldrig tabt. Kaster TimeoutError ved timeout."""
    async with asyncio.timeout(timeout):
        return await aw
