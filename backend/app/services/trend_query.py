"""Trend-databasen set fra API-laget (lag 3): læsninger og flytning af placeringen. QA-6 (Q-12).

API-modulerne (energi, trends, system/konfiguration) rører ikke `TrendDatabase` direkte (ARCHITECTURE.md, lag 2): de går gennem
denne tynde service. Metoderne slår op på databasen ved hvert kald, så en udskiftet eller testet metode (og en flyttet fil) altid
rammes. Ingen logik her — ren delegering, så adfærden er den samme som før opdelingen.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterator

from ..storage.trends_db import TrendDatabase


class TrendQuery:
    def __init__(self, tdb: TrendDatabase):
        self._tdb = tdb

    @property
    def path(self) -> Path:
        """Databasefilens nuværende placering (ændres af `relocate`)."""
        return self._tdb.path

    def stats(self) -> dict[str, dict[str, Any]]:
        """Antal punkter og ældste tidspunkt pr. tag (gennemløber hele historikken — kald fra en tråd)."""
        return self._tdb.stats()

    def series_ex(self, name: str, start: float, end: float, step: float, *, counter: bool = False) -> tuple[list[list[Any]], list[str]]:
        return self._tdb.series_ex(name, start, end, step, counter=counter)

    def raw(self, names: list[str], start: float, end: float, limit: int) -> Iterator[tuple[str, float, float | None]]:
        return self._tdb.raw(names, start, end, limit)

    def samples_with_prev(self, name: str, start: float, end: float) -> list[tuple[float, float | None]]:
        return self._tdb.samples_with_prev(name, start, end)

    def size_bytes(self) -> int:
        return self._tdb.size_bytes()

    def relocate(self, new_path: Path) -> Path:
        """Flyt trend-databasen online til en anden fil/disk; den gamle fil bevares som `.moved`."""
        return self._tdb.relocate(new_path)
