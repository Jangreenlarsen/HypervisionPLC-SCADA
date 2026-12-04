"""Database-metoder: symbolgrupper og deres animationer. Mixin til `Database` (db.py) — ren flytning, ingen ændret adfærd."""

from __future__ import annotations

import json
import time
from typing import Any



class SymbolGroupMixin:
    def list_symbol_groups(self, drawing_id: str | None = None) -> list[dict[str, Any]]:
        """Grupper med deres medlemmer (i rækkefølge) — for én tegning, eller alle (til backup)."""
        where, args = ("WHERE g.drawing_id = ?", (drawing_id,)) if drawing_id is not None else ("", ())
        groups = self._query(f"SELECT g.id, g.drawing_id, g.name, g.kind, g.sort FROM symbol_groups g {where} "
                             "ORDER BY g.drawing_id, CASE g.kind WHEN 'function' THEN 0 ELSE 1 END, g.sort, g.id", args)
        members = self._query("SELECT m.group_id, m.element FROM symbol_group_members m "
                              f"JOIN symbol_groups g ON g.id = m.group_id {where} ORDER BY m.group_id, m.sort", args)
        by_group: dict[int, list[str]] = {}
        for m in members:
            by_group.setdefault(m["group_id"], []).append(m["element"])
        return [{**g, "members": by_group.get(g["id"], [])} for g in groups]

    def get_symbol_group(self, drawing_id: str, group_id: int) -> dict[str, Any] | None:
        return next((g for g in self.list_symbol_groups(drawing_id) if g["id"] == group_id), None)

    def save_symbol_group(self, drawing_id: str, group_id: int | None, name: str, kind: str,
                          members: list[str] | None, user: str) -> int | None:
        """Opret (group_id None) eller ret én gruppe i ÉN transaktion. members None = medlemmerne røres ikke.
        Returnerer id, eller None hvis gruppen ikke findes. Kaster sqlite3.IntegrityError ved dublet-navn."""
        now = time.time()
        with self._lock:
            cur = self._conn.cursor()
            self._begin(cur)
            try:
                if group_id is None:
                    nxt = cur.execute("SELECT COALESCE(MAX(sort), 0) + 1 FROM symbol_groups WHERE drawing_id = ?",
                                      (drawing_id,)).fetchone()[0]
                    group_id = cur.execute("INSERT INTO symbol_groups(drawing_id, name, kind, sort, updated_at, updated_by) "
                                           "VALUES (?,?,?,?,?,?)", (drawing_id, name, kind, nxt, now, user)).lastrowid
                else:
                    n = cur.execute("UPDATE symbol_groups SET name = ?, kind = ?, updated_at = ?, updated_by = ? "
                                    "WHERE id = ? AND drawing_id = ?", (name, kind, now, user, group_id, drawing_id)).rowcount
                    if not n:
                        self._rollback(cur)
                        return None
                if members is not None:
                    cur.execute("DELETE FROM symbol_group_members WHERE group_id = ?", (group_id,))
                    cur.executemany("INSERT INTO symbol_group_members(group_id, element, sort) VALUES (?,?,?)",
                                    [(group_id, el, i) for i, el in enumerate(members)])
                    cur.execute("DELETE FROM symbol_group_anims WHERE group_id = ? AND element NOT IN "
                                "(SELECT element FROM symbol_group_members WHERE group_id = ?)", (group_id, group_id))
                self._commit(cur)
                return group_id
            except Exception:
                self._rollback(cur)
                raise

    def change_group_members(self, drawing_id: str, group_id: int, add: list[str], remove: list[str], user: str) -> bool:
        """Tilføj/fjern enkelte medlemmer i ÉN transaktion — rører ikke de andre (ingen overskrivning af en kollegas ændringer).
        Fjernede medlemmers animationer fjernes med. False hvis gruppen ikke findes."""
        with self._lock:
            cur = self._conn.cursor()
            self._begin(cur)
            try:
                if cur.execute("SELECT 1 FROM symbol_groups WHERE id = ? AND drawing_id = ?", (group_id, drawing_id)).fetchone() is None:
                    self._rollback(cur)
                    return False
                nxt = cur.execute("SELECT COALESCE(MAX(sort), -1) + 1 FROM symbol_group_members WHERE group_id = ?", (group_id,)).fetchone()[0]
                for el in add:
                    if el in remove:
                        continue
                    n = cur.execute("INSERT OR IGNORE INTO symbol_group_members(group_id, element, sort) VALUES (?,?,?)",
                                    (group_id, el, nxt)).rowcount
                    nxt += n
                for el in remove:
                    cur.execute("DELETE FROM symbol_group_members WHERE group_id = ? AND element = ?", (group_id, el))
                    cur.execute("DELETE FROM symbol_group_anims WHERE group_id = ? AND element = ?", (group_id, el))
                cur.execute("UPDATE symbol_groups SET updated_at = ?, updated_by = ? WHERE id = ?", (time.time(), user, group_id))
                self._commit(cur)
                return True
            except Exception:
                self._rollback(cur)
                raise

    def rename_element_in_groups(self, drawing_id: str, old: str, new: str, group_id: int | None = None,
                                 valid_parts: set[str] | None = None) -> dict[str, Any]:
        """Flyt et elements medlemskab (og dets gruppe-animationer) fra et id til et andet — fx når et symbol har fået nyt id.
        Delene følger id-mønstret `<gammelt>_<del>` → `<nyt>_<del>`; er `valid_parts` givet, droppes animationer på dele der ikke
        findes på målet. Er `new` allerede medlem af gruppen, fjernes `old` og dets animationer (nye id'ets bevares).
        Returnerer {groups, dropped: [dele], discarded: antal animationer kasseret ved sammenfald}."""
        with self._lock:
            cur = self._conn.cursor()
            self._begin(cur)
            try:
                sql = ("SELECT m.group_id FROM symbol_group_members m JOIN symbol_groups g ON g.id = m.group_id "
                       "WHERE g.drawing_id = ? AND m.element = ?")
                args: list[Any] = [drawing_id, old]
                if group_id is not None:
                    sql += " AND g.id = ?"
                    args.append(group_id)
                moved, dropped, discarded = 0, [], 0
                for (gid,) in cur.execute(sql, args).fetchall():
                    row = cur.execute("SELECT anims FROM symbol_group_anims WHERE group_id = ? AND element = ?", (gid, old)).fetchone()
                    old_anims: list[dict[str, Any]] = json.loads(row[0]) if row else []
                    if cur.execute("SELECT 1 FROM symbol_group_members WHERE group_id = ? AND element = ?", (gid, new)).fetchone():
                        cur.execute("DELETE FROM symbol_group_members WHERE group_id = ? AND element = ?", (gid, old))
                        cur.execute("DELETE FROM symbol_group_anims WHERE group_id = ? AND element = ?", (gid, old))
                        discarded += len(old_anims)
                    else:
                        cur.execute("UPDATE symbol_group_members SET element = ? WHERE group_id = ? AND element = ?", (new, gid, old))
                        kept: list[dict[str, Any]] = []
                        for a in old_anims:
                            part = a.get("part", "all")
                            if part != "all":
                                part = new + part[len(old):] if part.startswith(old + "_") else part
                                if valid_parts is not None and part not in valid_parts:
                                    dropped.append(a.get("part", ""))
                                    continue
                            kept.append({**a, "part": part})
                        cur.execute("DELETE FROM symbol_group_anims WHERE group_id = ? AND element = ?", (gid, old))
                        if kept:
                            cur.execute("INSERT INTO symbol_group_anims(group_id, element, anims, updated_at, updated_by) VALUES (?,?,?,?,?)",
                                        (gid, new, json.dumps(kept, ensure_ascii=False), time.time(), "flyt"))
                    moved += 1
                self._commit(cur)
                return {"groups": moved, "dropped": list(dict.fromkeys(dropped)), "discarded": discarded}
            except Exception:
                self._rollback(cur)
                raise

    def reorder_symbol_groups(self, drawing_id: str, ids: list[int]) -> bool:
        """Gruppernes rækkefølge (afgør hvem der vinder ved overlap). `ids` skal være præcis tegningens grupper."""
        with self._lock:
            cur = self._conn.cursor()
            self._begin(cur)
            try:
                have = {r[0] for r in cur.execute("SELECT id FROM symbol_groups WHERE drawing_id = ?", (drawing_id,)).fetchall()}
                if set(ids) != have or len(ids) != len(have):
                    self._rollback(cur)
                    return False
                for i, gid in enumerate(ids):
                    cur.execute("UPDATE symbol_groups SET sort = ? WHERE id = ?", (i, gid))
                self._commit(cur)
                return True
            except Exception:
                self._rollback(cur)
                raise

    def list_group_anims(self, drawing_id: str | None = None, group_id: int | None = None) -> list[dict[str, Any]]:
        """Gruppe-animationer i gruppens rækkefølge: [{group_id, group_name, drawing_id, element, anims}]."""
        where, args = [], []
        if drawing_id is not None:
            where.append("g.drawing_id = ?"); args.append(drawing_id)
        if group_id is not None:
            where.append("g.id = ?"); args.append(group_id)
        rows = self._query("SELECT a.group_id, g.name AS group_name, g.drawing_id, a.element, a.anims FROM symbol_group_anims a "
                           "JOIN symbol_groups g ON g.id = a.group_id "
                           + ("WHERE " + " AND ".join(where) + " " if where else "")
                           + "ORDER BY g.drawing_id, CASE g.kind WHEN 'function' THEN 0 ELSE 1 END, g.sort, g.id, a.element", tuple(args))
        return [{**r, "anims": json.loads(r["anims"])} for r in rows]

    def set_group_anims(self, group_id: int, element: str, anims: list[dict[str, Any]], user: str) -> bool:
        """Tom liste fjerner rækken. Én række pr. (gruppe, element) — andre røres ikke. Skrivningen sker kun, hvis elementet
        STADIG er medlem (tjekket i selve skrivningen — en kollega kan have fjernet det imens); ellers False og intet skrives."""
        if not anims:
            self._execute("DELETE FROM symbol_group_anims WHERE group_id = ? AND element = ?", (group_id, element))
            return True
        return self._execute(
            "INSERT INTO symbol_group_anims(group_id, element, anims, updated_at, updated_by) "
            "SELECT ?,?,?,?,? WHERE EXISTS (SELECT 1 FROM symbol_group_members WHERE group_id = ? AND element = ?) "
            "ON CONFLICT(group_id, element) DO UPDATE SET anims = excluded.anims, updated_at = excluded.updated_at, "
            "updated_by = excluded.updated_by",
            (group_id, element, json.dumps(anims, ensure_ascii=False), time.time(), user, group_id, element)) > 0

    def delete_symbol_group(self, drawing_id: str, group_id: int) -> bool:
        return self._execute("DELETE FROM symbol_groups WHERE id = ? AND drawing_id = ?", (group_id, drawing_id)) > 0
