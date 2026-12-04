"""Database-metoder: tegninger, versioner og bindinger. Mixin til `Database` (db.py) — ren flytning, ingen ændret adfærd."""

from __future__ import annotations

import json
import time
from typing import Any, Callable

from .db_common import VersionConflict


class DrawingMixin:
    def list_drawings(self) -> list[dict[str, Any]]:
        return self._query(
            "SELECT d.*, (SELECT COUNT(*) FROM drawing_versions v WHERE v.drawing_id = d.id) AS version_count "
            "FROM drawings d ORDER BY d.name"
        )

    def get_drawing(self, drawing_id: str) -> dict[str, Any] | None:
        rows = self._query("SELECT * FROM drawings WHERE id = ?", (drawing_id,))
        return rows[0] if rows else None

    def list_versions(self, drawing_id: str) -> list[dict[str, Any]]:
        return self._query(
            "SELECT * FROM drawing_versions WHERE drawing_id = ? ORDER BY version DESC", (drawing_id,)
        )

    def add_drawing_version(self, drawing_id: str, name: str | None, meta: dict[str, Any], activate: bool,
                            base_version: int | None = None, base_active: int | None = None) -> int:
        """Opret tegning (hvis `name` er givet og den ikke findes) + ny version, atomisk. `base_version`: den nyeste version, redigeringen
        startede fra; er den ikke længere den nyeste, rulles der tilbage og `VersionConflict` kastes (UI-2). `base_active`: den udgivne
        version, redigeringen startede fra — kun ved `activate`: er den skiftet siden, kastes `VersionConflict(kind="active")` (en tilbagerulning
        må ikke overskrives ubemærket). None = ingen kontrol."""
        now = time.time()
        with self._lock:
            cur = self._conn.cursor()
            self._begin(cur)
            try:
                if name is not None:
                    cur.execute(
                        "INSERT INTO drawings(id, name, active_version, created_at, updated_at) VALUES (?,?,?,?,?)",
                        (drawing_id, name, 1, now, now),
                    )
                row = cur.execute(
                    "SELECT COALESCE(MAX(version), 0) + 1 FROM drawing_versions WHERE drawing_id = ?", (drawing_id,)
                ).fetchone()
                version = int(row[0])
                if base_version is not None and version - 1 != base_version:
                    latest = cur.execute("SELECT created_at FROM drawing_versions WHERE drawing_id = ? AND version = ?",
                                         (drawing_id, version - 1)).fetchone()
                    raise VersionConflict(version - 1, float(latest[0]) if latest else None)
                if base_active is not None and activate:
                    cur_active = cur.execute("SELECT active_version, updated_at FROM drawings WHERE id = ?", (drawing_id,)).fetchone()
                    if cur_active is not None and cur_active[0] != base_active:
                        raise VersionConflict(version - 1, float(cur_active[1]) if cur_active[1] is not None else None,
                                              kind="active", active=int(cur_active[0]))
                cur.execute(
                    "INSERT INTO drawing_versions(drawing_id, version, comment, size, width, height, created_at) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (drawing_id, version, meta.get("comment", ""), meta["size"], meta.get("width"),
                     meta.get("height"), now),
                )
                if activate:
                    cur.execute("UPDATE drawings SET active_version = ?, updated_at = ? WHERE id = ?",
                                (version, now, drawing_id))
                self._commit(cur)
            except Exception:
                self._rollback(cur)
                raise
        return version

    def set_active_version(self, drawing_id: str, version: int) -> bool:
        # kun en version der findes (en samtidig beskæring må ikke efterlade en aktiv version uden række)
        return self._execute("UPDATE drawings SET active_version = ?, updated_at = ? WHERE id = ? AND EXISTS "
                             "(SELECT 1 FROM drawing_versions WHERE drawing_id = ? AND version = ?)",
                             (version, time.time(), drawing_id, drawing_id, version)) > 0

    @staticmethod
    def _prune_victims(cur: Any, drawing_id: str, keep: int) -> list[int]:
        """Versioner der kan beskæres: alle undtagen de `keep` nyeste og den aktive (stigende)."""
        active = cur.execute("SELECT active_version FROM drawings WHERE id = ?", (drawing_id,)).fetchone()
        if active is None:
            return []
        rows = cur.execute("SELECT version FROM drawing_versions WHERE drawing_id = ? ORDER BY version DESC", (drawing_id,)).fetchall()
        newest = {int(r[0]) for r in rows[:max(keep, 1)]}
        return sorted(int(r[0]) for r in rows if int(r[0]) not in newest and int(r[0]) != active[0])

    def prunable_versions(self, drawing_id: str, keep: int) -> list[int]:
        """Hvad `prune_versions` ville slette (kun læsning)."""
        with self._lock:
            return self._prune_victims(self._conn.cursor(), drawing_id, keep)

    def prune_versions(self, drawing_id: str, keep: int) -> list[int]:
        """Slet alle versioner undtagen de `keep` nyeste og den aktive — i ÉN transaktion. → de slettede versionsnumre.
        Bindinger hører til tegningen (ikke til en version) og rammes ikke. SVG-filerne slettes af kalderen EFTER commit."""
        with self._lock:
            cur = self._conn.cursor()
            self._begin(cur)
            try:
                victims = self._prune_victims(cur, drawing_id, keep)
                for v in victims:
                    cur.execute("DELETE FROM drawing_versions WHERE drawing_id = ? AND version = ?", (drawing_id, v))
                self._commit(cur)
            except Exception:
                self._rollback(cur)
                raise
        return victims

    def set_drawing_disabled(self, drawing_id: str, disabled: bool) -> bool:
        return self._execute("UPDATE drawings SET disabled = ?, updated_at = ? WHERE id = ?",
                             (1 if disabled else 0, time.time(), drawing_id)) > 0

    def rename_drawing(self, drawing_id: str, name: str) -> bool:
        return self._execute("UPDATE drawings SET name = ?, updated_at = ? WHERE id = ?",
                             (name, time.time(), drawing_id)) > 0

    def set_drawing_parent(self, drawing_id: str, parent_id: str | None,
                           check: Callable[[dict[str, str | None], dict[str, str]], str | None]) -> tuple[str | None, str | None]:
        """Sæt/ryd tegningens overordnede tegning (v6.22.0). Hierarkiet læses og skrives i ÉN transaktion (BEGIN IMMEDIATE),
        så to samtidige ændringer ikke kan skabe en cirkel eller for stor dybde; `check(parents, names)` giver en fejltekst
        eller None. → (gammel forælder, fejltekst). Fejltekst sat = intet ændret. KeyError hvis tegningen ikke findes."""
        missing, old, error = False, None, None
        with self._lock:
            cur = self._conn.cursor()
            self._begin(cur)
            try:
                rows = cur.execute("SELECT id, name, parent_id FROM drawings").fetchall()
                parents = {r["id"]: r["parent_id"] for r in rows}
                if drawing_id not in parents:
                    missing = True
                else:
                    old = parents[drawing_id]
                    if old != parent_id:       # uændret forælder: ingen skrivning (heller ingen updated_at)
                        error = check(parents, {r["id"]: r["name"] for r in rows})
                        if error is None:
                            cur.execute("UPDATE drawings SET parent_id = ?, updated_at = ? WHERE id = ?",
                                        (parent_id, time.time(), drawing_id))
                self._commit(cur)
            except BaseException:
                # Enhver fejl (også fra check) ruller tilbage — ellers står forbindelsen i en åben transaktion
                if self._tx_open():
                    self._rollback(cur)
                raise
        if missing:
            raise KeyError(drawing_id)
        return old, error

    def delete_drawing(self, drawing_id: str) -> bool:
        """Slet tegningen; dens undertegninger mister forælderen i SAMME transaktion (ingen forældreløse peger)."""
        with self._lock:
            cur = self._conn.cursor()
            self._begin(cur)
            try:
                cur.execute("UPDATE drawings SET parent_id = NULL WHERE parent_id = ?", (drawing_id,))
                deleted = cur.execute("DELETE FROM drawings WHERE id = ?", (drawing_id,)).rowcount > 0
                self._commit(cur)
            except Exception:
                self._rollback(cur)
                raise
        return deleted

    def list_bindings(self, drawing_id: str) -> list[dict[str, Any]]:
        rows = self._query(
            "SELECT element, position, tag, anim, params FROM bindings WHERE drawing_id = ? "
            "ORDER BY element, position", (drawing_id,)
        )
        for r in rows:
            r["params"] = json.loads(r["params"])
        return rows

    def set_element_bindings(self, drawing_id: str, element: str, items: list[dict[str, Any]]) -> None:
        """Erstat bindingerne for ÉT element (andre elementer røres ikke)."""
        with self._lock:
            cur = self._conn.cursor()
            self._begin(cur)
            try:
                cur.execute("DELETE FROM bindings WHERE drawing_id = ? AND element = ?", (drawing_id, element))
                for pos, item in enumerate(items):
                    cur.execute(
                        "INSERT INTO bindings(drawing_id, element, position, tag, anim, params) VALUES (?,?,?,?,?,?)",
                        (drawing_id, element, pos, item["tag"], item["anim"], json.dumps(item.get("params", {}))),
                    )
                self._commit(cur)
            except Exception:
                self._rollback(cur)
                raise

    def list_symbol_meta(self, drawing_id: str) -> dict[str, str]:
        return {r["element"]: r["description"]
                for r in self._query("SELECT element, description FROM symbol_meta WHERE drawing_id = ?", (drawing_id,))}

    def list_all_symbol_meta(self) -> list[dict[str, Any]]:
        return self._query("SELECT drawing_id, element, description FROM symbol_meta ORDER BY drawing_id, element")

    def set_symbol_description(self, drawing_id: str, element: str, description: str) -> None:
        """Tom tekst fjerner forklaringen. Én række pr. element — andre elementer røres ikke."""
        if not description:
            self._execute("DELETE FROM symbol_meta WHERE drawing_id = ? AND element = ?", (drawing_id, element))
        else:
            self._execute("INSERT INTO symbol_meta(drawing_id, element, description) VALUES (?,?,?) "
                          "ON CONFLICT(drawing_id, element) DO UPDATE SET description = excluded.description",
                          (drawing_id, element, description))

    def drawings_using_tag(self, tag: str) -> list[tuple[str, int]]:
        """[(tegningens navn, antal bindinger)] der bruger tagget (også som løbelysets retnings-tag) — til beskeden ved sletning."""
        return [(r["name"], r["n"]) for r in self._query(
            "SELECT d.name AS name, COUNT(*) AS n FROM bindings b JOIN drawings d ON d.id = b.drawing_id "
            "WHERE b.tag = ? OR (b.anim = 'flow' AND json_extract(b.params, '$.dir_tag') = ?) GROUP BY d.id ORDER BY d.name", (tag, tag))]

    def binding_places(self, tag: str) -> list[str]:
        """["Tegning: element", …] for bindinger der bruger tagget — så beskeden ved sletning siger præcis hvor (B3)."""
        return [f"{r['name']}: {r['element']}" for r in self._query(
            "SELECT d.name AS name, b.element AS element FROM bindings b JOIN drawings d ON d.id = b.drawing_id "
            "WHERE b.tag = ? OR (b.anim = 'flow' AND json_extract(b.params, '$.dir_tag') = ?) "
            "GROUP BY d.id, b.element ORDER BY d.name, b.element", (tag, tag))]

    def count_bindings_for_tag(self, tag: str) -> int:
        with self._lock:
            # Også løbelys der bruger tagget som retnings-tag (params.dir_tag)
            return int(self._conn.execute(
                "SELECT COUNT(*) FROM bindings WHERE tag = ? OR (anim = 'flow' AND json_extract(params, '$.dir_tag') = ?)",
                (tag, tag)).fetchone()[0])

    def list_all_bindings(self) -> list[dict[str, Any]]:
        rows = self._query("SELECT drawing_id, element, position, tag, anim, params FROM bindings "
                           "ORDER BY drawing_id, element, position")
        for r in rows:
            r["params"] = json.loads(r["params"])
        return rows
