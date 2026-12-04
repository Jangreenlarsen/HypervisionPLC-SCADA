"""Database-metoder: audit-loggen. Mixin til `Database` (db.py) — ren flytning, ingen ændret adfærd."""

from __future__ import annotations

import json
from typing import Any



class AuditMixin:
    def insert_audit(self, entry: dict[str, Any], keep: int) -> int | None:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO audit(ts, username, ip, action, target, detail, result, message) VALUES (?,?,?,?,?,?,?,?)",
                (entry["ts"], entry["username"], entry.get("ip", ""), entry["action"], entry.get("target", ""),
                 json.dumps(entry.get("detail", {}), ensure_ascii=False, default=str), entry["result"],
                 entry.get("message", "")),
            )
            if cur.lastrowid and cur.lastrowid % 500 == 0:  # oprydning engang imellem, ikke ved hver skrivning
                self._conn.execute("DELETE FROM audit WHERE id <= ?", (cur.lastrowid - keep,))
            return cur.lastrowid

    def update_audit(self, audit_id: int, detail: dict[str, Any], result: str, message: str) -> bool:
        """Udfaldet af et forsøg (BET-6). Kun en post, der stadig er et forsøg, ændres — en afsluttet post røres aldrig."""
        with self._lock:
            cur = self._conn.execute(
                "UPDATE audit SET detail = ?, result = ?, message = ? WHERE id = ? AND result = 'attempt'",
                (json.dumps(detail, ensure_ascii=False, default=str), result, message, audit_id))
            return cur.rowcount == 1

    def close_audit_attempts(self, message: str) -> int:
        """Forsøg uden udfald (serveren stoppede midt i en skrivning) → usikre. Kaldes ved opstart."""
        with self._lock:
            return self._conn.execute("UPDATE audit SET result = 'uncertain', message = ? WHERE result = 'attempt'",
                                      (message,)).rowcount

    def list_audit(self, limit: int, action_prefix: str | None = None) -> list[dict[str, Any]]:
        if action_prefix:
            rows = self._query_ro("SELECT * FROM audit WHERE action LIKE ? ORDER BY id DESC LIMIT ?",
                               (action_prefix.replace("%", "") + "%", limit))
        else:
            rows = self._query_ro("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,))
        for r in rows:
            r["detail"] = json.loads(r["detail"])
        return rows
