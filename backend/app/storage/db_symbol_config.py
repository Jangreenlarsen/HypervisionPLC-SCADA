"""Database-metoder: symbolopsætning, PIN-koder og valgt tilstand. Mixin til `Database` (db.py) — ren flytning, ingen ændret adfærd."""

from __future__ import annotations

import json
import time
from typing import Any



class SymbolConfigMixin:
    def get_symbol_config(self, drawing_id: str, element: str) -> dict[str, Any] | None:
        rows = self._query("SELECT config, updated_at, updated_by FROM symbol_config WHERE drawing_id = ? AND element = ?",
                           (drawing_id, element))
        if not rows:
            return None
        return {**rows[0], "config": json.loads(rows[0]["config"])}

    def list_symbol_configs(self, drawing_id: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT drawing_id, element, config, updated_at, updated_by FROM symbol_config"
        rows = (self._query(sql + " WHERE drawing_id = ? ORDER BY element", (drawing_id,)) if drawing_id is not None
                else self._query(sql + " ORDER BY drawing_id, element"))
        for r in rows:
            r["config"] = json.loads(r["config"])
        return rows

    def set_symbol_config(self, drawing_id: str, element: str, config: dict[str, Any], username: str) -> None:
        self._execute("INSERT INTO symbol_config(drawing_id, element, config, updated_at, updated_by) VALUES (?,?,?,?,?) "
                      "ON CONFLICT(drawing_id, element) DO UPDATE SET config = excluded.config, "
                      "updated_at = excluded.updated_at, updated_by = excluded.updated_by",
                      (drawing_id, element, json.dumps(config, ensure_ascii=False), time.time(), username))

    def delete_symbol_config(self, drawing_id: str, element: str) -> bool:
        with self._lock:
            cur = self._conn.cursor()
            self._begin(cur)
            try:
                n = cur.execute("DELETE FROM symbol_config WHERE drawing_id = ? AND element = ?",
                                (drawing_id, element)).rowcount
                cur.execute("DELETE FROM symbol_pins WHERE drawing_id = ? AND element = ?", (drawing_id, element))
                cur.execute("DELETE FROM symbol_state WHERE drawing_id = ? AND element = ?", (drawing_id, element))
                self._commit(cur)
            except Exception:
                self._rollback(cur)
                raise
        return n > 0

    def get_symbol_pin_hash(self, drawing_id: str, element: str) -> str | None:
        rows = self._query("SELECT pin_hash FROM symbol_pins WHERE drawing_id = ? AND element = ?", (drawing_id, element))
        return rows[0]["pin_hash"] if rows else None

    def set_symbol_pin_hash(self, drawing_id: str, element: str, pin_hash: str, username: str) -> None:
        self._execute("INSERT INTO symbol_pins(drawing_id, element, pin_hash, set_by, set_at) VALUES (?,?,?,?,?) "
                      "ON CONFLICT(drawing_id, element) DO UPDATE SET pin_hash = excluded.pin_hash, "
                      "set_by = excluded.set_by, set_at = excluded.set_at",
                      (drawing_id, element, pin_hash, username, time.time()))

    def delete_symbol_pin(self, drawing_id: str, element: str) -> bool:
        return self._execute("DELETE FROM symbol_pins WHERE drawing_id = ? AND element = ?", (drawing_id, element)) > 0

    def symbol_pin_keys(self) -> set[tuple[str, str]]:
        return {(r["drawing_id"], r["element"]) for r in self._query("SELECT drawing_id, element FROM symbol_pins")}

    def get_symbol_state(self, drawing_id: str, element: str) -> dict[str, Any] | None:
        rows = self._query("SELECT chosen, chosen_at, chosen_by FROM symbol_state WHERE drawing_id = ? AND element = ?",
                           (drawing_id, element))
        return rows[0] if rows else None

    def list_symbol_states(self) -> list[dict[str, Any]]:
        return self._query("SELECT drawing_id, element, chosen, chosen_at, chosen_by FROM symbol_state")

    def set_symbol_state(self, drawing_id: str, element: str, chosen: int | None, chosen_at: float, chosen_by: str) -> None:
        self._execute("INSERT INTO symbol_state(drawing_id, element, chosen, chosen_at, chosen_by) VALUES (?,?,?,?,?) "
                      "ON CONFLICT(drawing_id, element) DO UPDATE SET chosen = excluded.chosen, "
                      "chosen_at = excluded.chosen_at, chosen_by = excluded.chosen_by",
                      (drawing_id, element, chosen, chosen_at, chosen_by))
