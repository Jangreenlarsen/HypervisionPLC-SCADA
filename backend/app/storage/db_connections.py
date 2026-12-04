"""Database-metoder: simulatorens scenarier, forbindelsesgrupper og signalveje. Mixin til `Database` (db.py) — ren flytning, ingen ændret adfærd."""

from __future__ import annotations

import json
import sqlite3
import time
from typing import Any

from .db_common import log


class ConnectionMixin:
    def list_sim_scenarios(self, drawing_id: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT id, drawing_id, name, vals, positions, updated_at, updated_by FROM sim_scenarios"
        rows = (self._query(sql + " WHERE drawing_id = ? ORDER BY lower(name)", (drawing_id,)) if drawing_id is not None
                else self._query(sql + " ORDER BY drawing_id, lower(name)"))
        out = []
        for r in rows:
            try:
                out.append({"id": r["id"], "drawing_id": r["drawing_id"], "name": r["name"], "values": json.loads(r["vals"]),
                            "positions": json.loads(r["positions"]), "updated_at": r["updated_at"], "updated_by": r["updated_by"]})
            except ValueError:
                log.error("Simulator-scenariet '%s' (%s) er beskadiget og springes over", r.get("name"), r.get("drawing_id"))
        return out

    def write_sim_scenario(self, drawing_id: str, sid: int | None, name: str, values: dict[str, Any], positions: dict[str, int],
                           username: str) -> int | None:
        """Opret (sid None) eller ret et scenarie. → id; None hvis navnet er taget (eller scenariet er væk)."""
        now = time.time()
        vals, pos = json.dumps(values, ensure_ascii=False), json.dumps(positions)
        try:
            if sid is None:
                with self._lock:
                    cur = self._conn.execute("INSERT INTO sim_scenarios(drawing_id, name, vals, positions, updated_at, updated_by) "
                                             "VALUES (?,?,?,?,?,?)", (drawing_id, name, vals, pos, now, username))
                    return int(cur.lastrowid)
            n = self._execute("UPDATE sim_scenarios SET name = ?, vals = ?, positions = ?, updated_at = ?, updated_by = ? "
                              "WHERE id = ? AND drawing_id = ?", (name, vals, pos, now, username, sid, drawing_id))
            return sid if n else None
        except sqlite3.IntegrityError:
            return None

    def delete_sim_scenario(self, drawing_id: str, sid: int) -> bool:
        return self._execute("DELETE FROM sim_scenarios WHERE id = ? AND drawing_id = ?", (sid, drawing_id)) > 0

    def list_connection_groups(self, drawing_id: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT id, drawing_id, name, is_default, members, anims, sort FROM connection_groups"
        rows = (self._query(sql + " WHERE drawing_id = ? ORDER BY is_default DESC, sort, id", (drawing_id,)) if drawing_id is not None
                else self._query(sql + " ORDER BY drawing_id, is_default DESC, sort, id"))
        out = []
        for r in rows:
            try:
                out.append({**r, "is_default": bool(r["is_default"]), "members": json.loads(r["members"]), "anims": json.loads(r["anims"])})
            except ValueError:
                log.error("Forbindelsesgruppen '%s' (%s) er beskadiget og springes over", r.get("name"), r.get("drawing_id"))
        return out

    def write_connection_group(self, drawing_id: str, gid: int | None, name: str, members: list[str], anims: list[dict[str, Any]],
                               username: str) -> int | None:
        """Opret (gid None) eller ret en gruppe. En forbindelse hører til én gruppe: medlemmerne fjernes fra de andre grupper i
        samme transaktion. → id; None hvis navnet er taget (eller gruppen er væk)."""
        now = time.time()
        with self._lock:
            cur = self._conn.cursor()
            self._begin(cur)
            try:
                if gid is None:
                    nxt = cur.execute("SELECT COALESCE(MAX(sort), 0) + 1 FROM connection_groups WHERE drawing_id = ?", (drawing_id,)).fetchone()[0]
                    gid = cur.execute("INSERT INTO connection_groups(drawing_id, name, is_default, members, anims, sort, updated_at, "
                                      "updated_by) VALUES (?,?,0,?,?,?,?,?)", (drawing_id, name, json.dumps(members),
                                                                              json.dumps(anims, ensure_ascii=False), nxt, now, username)).lastrowid
                elif cur.execute("UPDATE connection_groups SET name = ?, members = ?, anims = ?, updated_at = ?, updated_by = ? "
                                 "WHERE id = ? AND drawing_id = ? AND is_default = 0",
                                 (name, json.dumps(members), json.dumps(anims, ensure_ascii=False), now, username, gid, drawing_id)).rowcount != 1:
                    self._rollback(cur)
                    return None
                mine = set(members)
                for oid, om in cur.execute("SELECT id, members FROM connection_groups WHERE drawing_id = ? AND id != ? AND is_default = 0",
                                           (drawing_id, gid)).fetchall():
                    old = json.loads(om)
                    keep = [m for m in old if m not in mine]
                    if keep != old:
                        cur.execute("UPDATE connection_groups SET members = ?, updated_at = ?, updated_by = ? WHERE id = ?",
                                    (json.dumps(keep), now, username, oid))
                self._commit(cur)
                return gid
            except sqlite3.IntegrityError:
                self._rollback(cur)
                return None
            except Exception:
                self._rollback(cur)
                raise

    def set_default_connection_group(self, drawing_id: str, anims: list[dict[str, Any]], username: str) -> None:
        now = time.time()
        with self._lock:
            n = self._conn.execute("UPDATE connection_groups SET anims = ?, updated_at = ?, updated_by = ? WHERE drawing_id = ? AND is_default = 1",
                                   (json.dumps(anims, ensure_ascii=False), now, username, drawing_id)).rowcount
            if n == 0:
                self._conn.execute("INSERT INTO connection_groups(drawing_id, name, is_default, members, anims, sort, updated_at, updated_by) "
                                   "VALUES (?, '', 1, '[]', ?, 0, ?, ?)", (drawing_id, json.dumps(anims, ensure_ascii=False), now, username))
            self.config_gen += 1

    def delete_connection_group(self, drawing_id: str, gid: int) -> bool:
        return self._execute("DELETE FROM connection_groups WHERE id = ? AND drawing_id = ? AND is_default = 0", (gid, drawing_id)) > 0

    def remove_signal_paths(self, username: str) -> dict[str, int]:
        """Slet alle gemte signalveje og deres opsætning som symbol (`sv~<id>`: opsætning, kode og tilstand) i én transaktion."""
        with self._lock:
            cur = self._conn.cursor()
            self._begin(cur)
            try:
                paths = cur.execute("DELETE FROM signal_paths").rowcount
                setups = cur.execute("DELETE FROM symbol_config WHERE element GLOB 'sv~[0-9]*'").rowcount
                cur.execute("DELETE FROM symbol_pins WHERE element GLOB 'sv~[0-9]*'")
                cur.execute("DELETE FROM symbol_state WHERE element GLOB 'sv~[0-9]*'")
                self._commit(cur)
            except Exception:
                self._rollback(cur)
                raise
        log.info("Signalvejene er fjernet af %s: %d veje, %d opsætninger", username, paths, setups)
        return {"paths": paths, "setups": setups}

    def count_signal_paths(self) -> int:
        return int(self._query("SELECT COUNT(*) AS n FROM signal_paths")[0]["n"]) + \
            int(self._query("SELECT COUNT(*) AS n FROM symbol_config WHERE element GLOB 'sv~[0-9]*'")[0]["n"])
