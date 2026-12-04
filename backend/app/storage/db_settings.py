"""Database-metoder: interne nøgler (meta), indstillinger og gemte trend-visninger. Mixin til `Database` (db.py) — ren flytning, ingen ændret adfærd."""

from __future__ import annotations

import json
from typing import Any

from .db_common import META_TRENDVIEW, prefix_range


class SettingsMixin:
    def get_meta(self, key: str) -> str | None:
        rows = self._query("SELECT value FROM meta WHERE key = ?", (key,))
        return rows[0]["value"] if rows else None

    def set_meta(self, key: str, value: str | None) -> None:
        """Sæt (eller fjern med None/tom tekst) en intern nøgle i meta — ikke en brugerindstilling."""
        with self._lock:
            if not value:
                self._conn.execute("DELETE FROM meta WHERE key = ?", (key,))
            else:
                self._conn.execute("INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                                   (key, value))
            if not self._nested():   # (inde i transaction()/savepoint() er det den yderste, der gemmer)
                self._conn.commit()

    def get_setting(self, key: str) -> str | None:
        rows = self._query("SELECT value FROM meta WHERE key = ?", (f"setting.{key}",))
        return rows[0]["value"] if rows else None

    def set_setting(self, key: str, value: str | None) -> None:
        """Sæt (eller fjern med None) én indstilling — én række, så samtidige ændringer af andre nøgler ikke røres."""
        with self._lock:
            if value is None:
                self._conn.execute("DELETE FROM meta WHERE key = ?", (f"setting.{key}",))
            else:
                self._conn.execute("INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                                   (f"setting.{key}", value))
            if not self._nested():   # (inde i transaction()/savepoint() er det den yderste, der gemmer)
                self._conn.commit()

    @staticmethod
    def _trendview_key(name: str) -> str:
        return f"trendview.{name.strip().casefold()}"

    def list_trend_views(self) -> list[dict[str, Any]]:
        out = []
        for r in self._query("SELECT value FROM meta WHERE key >= ? AND key < ?", prefix_range(META_TRENDVIEW)):
            try:
                out.append(json.loads(r["value"]))
            except ValueError:
                continue   # beskadiget række — springes over
        return sorted(out, key=lambda v: str(v.get("name", "")).casefold())

    def set_trend_view(self, name: str, view: dict[str, Any] | None) -> bool:
        """Gem (view) eller slet (None) én visning. → om der var noget at slette (ved gem altid True)."""
        key = self._trendview_key(name)
        if view is None:
            had = self.get_setting(key) is not None
            self.set_setting(key, None)
            return had
        self.set_setting(key, json.dumps(view, ensure_ascii=False))
        return True
