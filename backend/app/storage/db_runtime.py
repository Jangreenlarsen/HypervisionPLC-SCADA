"""Database-metoder: ugeprogrammer, igangværende pulser og lokal/fjern-spærring. Mixin til `Database` (db.py) — ren flytning, ingen ændret adfærd."""

from __future__ import annotations

import json
import time
from typing import Any



class RuntimeMixin:
    def _schedule_row(self, r: dict[str, Any]) -> dict[str, Any]:
        return {**r, "enabled": bool(r["enabled"]), "entries": json.loads(r["entries"]),
                "exceptions": json.loads(r["exceptions"])}

    def list_schedules(self) -> list[dict[str, Any]]:
        return [self._schedule_row(r) for r in self._query("SELECT * FROM schedules ORDER BY name")]

    def get_schedule(self, sid: int) -> dict[str, Any] | None:
        rows = self._query("SELECT * FROM schedules WHERE id = ?", (sid,))
        return self._schedule_row(rows[0]) if rows else None

    def get_schedule_by_name(self, name: str) -> dict[str, Any] | None:
        rows = self._query("SELECT * FROM schedules WHERE name = ?", (name,))
        return self._schedule_row(rows[0]) if rows else None

    def insert_schedule(self, s: dict[str, Any]) -> int:
        now = time.time()
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO schedules(name, tag, enabled, default_value, entries, exceptions, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (s["name"], s["tag"], int(s["enabled"]), s["default_value"], json.dumps(s["entries"]),
                 json.dumps(s["exceptions"]), now, now))
            if not self._nested():   # (inde i transaction()/savepoint() er det den yderste, der gemmer)
                self._conn.commit()
            return int(cur.lastrowid)

    def update_schedule(self, sid: int, s: dict[str, Any]) -> None:
        self._execute("UPDATE schedules SET name = ?, tag = ?, enabled = ?, default_value = ?, entries = ?, "
                      "exceptions = ?, updated_at = ? WHERE id = ?",
                      (s["name"], s["tag"], int(s["enabled"]), s["default_value"], json.dumps(s["entries"]),
                       json.dumps(s["exceptions"]), time.time(), sid))

    def delete_schedule(self, sid: int) -> bool:
        self._execute("DELETE FROM schedule_state WHERE schedule_id = ?", (sid,))
        return self._execute("DELETE FROM schedules WHERE id = ?", (sid,)) > 0

    def list_schedule_states(self) -> dict[int, dict[str, Any]]:
        return {r["schedule_id"]: r for r in self._query("SELECT * FROM schedule_state")}

    def set_schedule_state(self, sid: int, target: float, last_seen: float | None) -> None:
        self._execute(
            "INSERT INTO schedule_state(schedule_id, target, last_seen, updated_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(schedule_id) DO UPDATE SET target = excluded.target, last_seen = excluded.last_seen, "
            "updated_at = excluded.updated_at", (sid, target, last_seen, time.time()))

    def delete_schedule_state(self, sid: int) -> None:
        self._execute("DELETE FROM schedule_state WHERE schedule_id = ?", (sid,))

    def list_remote_locks(self) -> list[dict[str, Any]]:
        return self._query("SELECT * FROM remote_lock ORDER BY scope")

    def set_remote_lock_manual(self, scope: str, locked: bool, reason: str, set_by: str, set_at: float) -> None:
        """Sæt/hæv den manuelle spærring for `scope` (PLC-nøgle eller '*') — rører kun de manuelle felter (ingen read-modify-write)."""
        self._execute(
            "INSERT INTO remote_lock(scope, manual, reason, set_by, set_at) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(scope) DO UPDATE SET manual = excluded.manual, reason = excluded.reason, set_by = excluded.set_by, "
            "set_at = excluded.set_at", (scope, 1 if locked else 0, reason, set_by, set_at))

    def set_remote_lock_signal(self, scope: str, tag: str | None, set_by: str, set_at: float) -> None:
        """Vælg (eller fjern med None) PLC'ens lokal-signal-tag — rører kun signalfelterne."""
        self._execute(
            "INSERT INTO remote_lock(scope, local_tag, local_by, local_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(scope) DO UPDATE SET local_tag = excluded.local_tag, local_by = excluded.local_by, "
            "local_at = excluded.local_at", (scope, tag, set_by, set_at))

    def remote_lock_signal_users(self, tag: str) -> list[str]:
        """PLC'er, der bruger tagget som lokal-signal."""
        return [r["scope"] for r in self._query("SELECT scope FROM remote_lock WHERE local_tag = ? ORDER BY scope", (tag,))]

    def remote_lock_signal_tags(self) -> set[str]:
        return {r["local_tag"] for r in self._query("SELECT local_tag FROM remote_lock WHERE local_tag IS NOT NULL")}

    def list_pulse_pending(self) -> list[dict[str, Any]]:
        return self._query("SELECT * FROM pulse_pending ORDER BY started_at")

    def set_pulse_pending(self, tag: str, plc: str, source: str, rest: str, started_at: float, session: str) -> None:
        # En eksisterende post beholder sin session: en post fra før en genstart forbliver genopretningens ansvar, også efter
        # en ny puls i denne proces (den nye pulses hvileværdi er den samme, og kilden opdateres)
        self._execute("INSERT INTO pulse_pending(tag, plc, source, rest, started_at, session, stuck) VALUES (?, ?, ?, ?, ?, ?, NULL) "
                      "ON CONFLICT(tag) DO UPDATE SET "
                      # kilde og hvileværdi fra før genstarten bevares, til genopretningen har afgjort den gamle post
                      "source = CASE WHEN session = excluded.session THEN excluded.source ELSE source END, "
                      "rest = CASE WHEN session = excluded.session THEN excluded.rest ELSE rest END",
                      (tag, plc, source, rest, started_at, session))

    def adopt_pulse_pending(self, tag: str, session: str, stuck: str) -> None:
        """Genopretning opgivet: posten overtages af denne proces (prøves ikke igen før næste genstart), alarmen står."""
        self._execute("UPDATE pulse_pending SET session = ?, stuck = ? WHERE tag = ?", (session, stuck, tag))

    def set_pulse_stuck(self, tag: str, message: str) -> None:
        self._execute("UPDATE pulse_pending SET stuck = ? WHERE tag = ?", (message, tag))

    def delete_pulse_pending(self, tag: str) -> None:
        self._execute("DELETE FROM pulse_pending WHERE tag = ?", (tag,))
