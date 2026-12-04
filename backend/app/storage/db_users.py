"""Database-metoder: API-nøgler, brugere, adgang pr. tegning og sessioner. Mixin til `Database` (db.py) — ren flytning, ingen ændret adfærd."""

from __future__ import annotations

import sqlite3
import time
from typing import Any

from .db_common import _db, USER_FIELDS


class UserMixin:
    def list_api_keys(self) -> list[dict[str, Any]]:
        return self._query("SELECT * FROM api_keys ORDER BY name COLLATE NOCASE")

    def get_api_key(self, key_id: str) -> dict[str, Any] | None:
        rows = self._query("SELECT * FROM api_keys WHERE id = ?", (key_id,))
        return rows[0] if rows else None

    def get_api_key_by_hash(self, key_hash: str) -> dict[str, Any] | None:
        rows = self._query("SELECT * FROM api_keys WHERE key_hash = ?", (key_hash,))
        return rows[0] if rows else None

    def count_api_keys(self) -> int:
        with self._lock:
            return int(self._conn.execute("SELECT COUNT(*) FROM api_keys").fetchone()[0])

    def insert_api_key(self, row: dict[str, Any]) -> None:
        self._execute(
            "INSERT INTO api_keys(id, name, key_hash, prefix, scope, ip_allow, expires_at, disabled, created_at, created_by) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (row["id"], row["name"], row["key_hash"], row["prefix"], row["scope"], row["ip_allow"], row["expires_at"],
             int(bool(row["disabled"])), row["created_at"], row["created_by"]))

    def update_api_key(self, key_id: str, fields: dict[str, Any]) -> bool:
        allowed = {"name", "scope", "ip_allow", "expires_at", "disabled"}
        sets = [f for f in fields if f in allowed]
        if not sets:
            return False
        values = [int(bool(fields[f])) if f == "disabled" else fields[f] for f in sets]
        return self._execute(f"UPDATE api_keys SET {', '.join(f'{f} = ?' for f in sets)} WHERE id = ?", (*values, key_id)) > 0

    def touch_api_key(self, key_id: str, ts: float, ip: str) -> None:
        self._execute("UPDATE api_keys SET last_used_at = ?, last_ip = ? WHERE id = ?", (ts, ip[:64], key_id))

    def delete_api_key(self, key_id: str) -> bool:
        return self._execute("DELETE FROM api_keys WHERE id = ?", (key_id,)) > 0

    def list_users(self) -> list[dict[str, Any]]:
        return self._query("SELECT * FROM users ORDER BY username")

    def get_user_ci(self, username: str) -> dict[str, Any] | None:
        """Som get_user, men uden hensyn til store/små bogstaver (til tjek af dubletter ved oprettelse)."""
        rows = self._query("SELECT * FROM users WHERE lower(username) = lower(?)", (username,))
        return rows[0] if rows else None

    def get_user(self, username: str) -> dict[str, Any] | None:
        rows = self._query("SELECT * FROM users WHERE username = ?", (username,))
        return rows[0] if rows else None

    def count_users(self) -> int:
        with self._lock:
            return int(self._conn.execute("SELECT COUNT(*) FROM users").fetchone()[0])

    def insert_user(self, username: str, values: dict[str, Any]) -> None:
        now = time.time()
        self._execute(
            "INSERT INTO users(username, password_hash, role, disabled, must_change_password, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (username, values["password_hash"], values["role"], _db("disabled", values.get("disabled", False)),
             _db("must_change_password", values.get("must_change_password", False)), now, now),
        )

    def update_user_guarded(self, username: str, changes: dict[str, Any], keep_admin: bool) -> str:
        """Opdatér en bruger atomisk. Med keep_admin afvises ændringen hvis den ville efterlade
        nul aktive administratorer (tjek og skriv i samme transaktion — ingen race mellem to admins).
        Returnerer 'ok', 'missing' eller 'last_admin'."""
        fields = [f for f in changes if f in USER_FIELDS]
        with self._lock:
            cur = self._conn.cursor()
            self._begin(cur)
            try:
                if cur.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone() is None:
                    self._rollback(cur)
                    return "missing"
                if fields:
                    sets = ", ".join(f"{f} = ?" for f in fields)
                    cur.execute(f"UPDATE users SET {sets}, updated_at = ? WHERE username = ?",
                                (*(_db(f, changes[f]) for f in fields), time.time(), username))
                if keep_admin and _active_admins(cur) == 0:
                    self._rollback(cur)
                    return "last_admin"
                self._commit(cur)
                return "ok"
            except Exception:
                self._rollback(cur)
                raise

    def delete_user_guarded(self, username: str) -> str:
        with self._lock:
            cur = self._conn.cursor()
            self._begin(cur)
            try:
                if cur.execute("DELETE FROM users WHERE username = ?", (username,)).rowcount == 0:
                    self._rollback(cur)
                    return "missing"
                if _active_admins(cur) == 0:
                    self._rollback(cur)
                    return "last_admin"
                cur.execute("DELETE FROM sessions WHERE username = ?", (username,))
                self._commit(cur)
                return "ok"
            except Exception:
                self._rollback(cur)
                raise

    def users_with_drawing(self, drawing_id: str) -> list[str]:
        """Brugere der er begrænset til udvalgte tegninger og har denne iblandt."""
        return [r["username"] for r in self._query(
            "SELECT username FROM user_drawings WHERE drawing_id = ? ORDER BY username", (drawing_id,))]

    def get_user_drawings(self, username: str) -> list[str]:
        rows = self._query("SELECT drawing_id FROM user_drawings WHERE username = ? ORDER BY drawing_id", (username,))
        return [r["drawing_id"] for r in rows]

    def set_user_drawings(self, username: str, drawing_ids: list[str]) -> None:
        with self._lock:
            cur = self._conn.cursor()
            self._begin(cur)
            try:
                cur.execute("DELETE FROM user_drawings WHERE username = ?", (username,))
                for did in drawing_ids:
                    cur.execute("INSERT INTO user_drawings(username, drawing_id) VALUES (?, ?)", (username, did))
                self._commit(cur)
            except Exception:
                self._rollback(cur)
                raise

    def delete_drawing_scope(self, drawing_id: str) -> None:
        self._execute("DELETE FROM user_drawings WHERE drawing_id = ?", (drawing_id,))

    def delete_user_scope(self, username: str) -> None:
        self._execute("DELETE FROM user_drawings WHERE username = ?", (username,))

    def insert_session(self, token_hash: str, username: str, expires_at: float, ip: str) -> None:
        self._execute("INSERT INTO sessions(token_hash, username, created_at, expires_at, ip) VALUES (?,?,?,?,?)",
                      (token_hash, username, time.time(), expires_at, ip))

    def get_session(self, token_hash: str) -> dict[str, Any] | None:
        rows = self._query("SELECT * FROM sessions WHERE token_hash = ?", (token_hash,))
        return rows[0] if rows else None

    def touch_session(self, token_hash: str, expires_at: float) -> None:
        self._execute("UPDATE sessions SET expires_at = ? WHERE token_hash = ?", (expires_at, token_hash))

    def delete_session(self, token_hash: str) -> None:
        self._execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))

    def delete_user_sessions(self, username: str, except_hash: str | None = None) -> None:
        self._execute("DELETE FROM sessions WHERE username = ? AND token_hash != ?", (username, except_hash or ""))

    def purge_expired_sessions(self, now: float) -> None:
        self._execute("DELETE FROM sessions WHERE expires_at < ?", (now,))


def _active_admins(cur: sqlite3.Cursor) -> int:
    return int(cur.execute("SELECT COUNT(*) FROM users WHERE role = 'admin' AND disabled = 0").fetchone()[0])
