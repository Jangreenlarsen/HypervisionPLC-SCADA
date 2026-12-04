"""Database-metoder: symbolporte, symbolflow og egne symboler i biblioteket. Mixin til `Database` (db.py) — ren flytning, ingen ændret adfærd."""

from __future__ import annotations

import json
import time
from typing import Any

from .db_common import META_FLOW, META_PORTS, prefix_range


class LibraryMixin:
    # Tilslutningspunkter pr. bibliotekssymbol (symbol-editoren): meta-nøgle symbolports.<type> → JSON [[fx, fy], …]
    def list_symbol_ports(self) -> dict[str, list[list[float]]]:
        out: dict[str, list[list[float]]] = {}
        for r in self._query("SELECT key, value FROM meta WHERE key >= ? AND key < ? ORDER BY key", prefix_range(META_PORTS)):
            try:
                ports = json.loads(r["value"])
            except ValueError:
                continue   # beskadiget række — symbolet bruger de automatiske punkter
            if isinstance(ports, list) and all(isinstance(p, list) and len(p) == 2 for p in ports):
                out[r["key"][len("symbolports."):]] = ports
        return out

    def set_symbol_ports(self, sym_type: str, ports: list[list[float]] | None) -> bool:
        """Gem (ports) eller slet (None). → om der var noget (ved gem altid True)."""
        key = f"{META_PORTS}{sym_type}"
        if ports is None:
            had = self._execute("DELETE FROM meta WHERE key = ?", (key,)) > 0
            self.symbol_gen += 1     # (efter skrivningen: se `symbol_gen`)
            return had
        self._execute("INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                      (key, json.dumps(ports)))
        self.symbol_gen += 1
        return True

    def list_symbol_flow(self) -> dict[str, dict[str, Any]]:
        """Rettede ind/ud-definitioner pr. symboltype (v4.13.0): {type: {ports, ways}}."""
        out: dict[str, dict[str, Any]] = {}
        for r in self._query("SELECT key, value FROM meta WHERE key >= ? AND key < ? ORDER BY key", prefix_range(META_FLOW)):
            try:
                d = json.loads(r["value"])
            except ValueError:
                continue   # beskadiget række — symbolet bruger standarden
            if isinstance(d, dict) and isinstance(d.get("ports"), list):
                out[r["key"][len("symbolflow."):]] = d
        return out

    def set_symbol_flow(self, sym_type: str, flow: dict[str, Any] | None) -> bool:
        """Gem (flow) eller slet (None). → om der var noget (ved gem altid True)."""
        key = f"{META_FLOW}{sym_type}"
        # (v6.3.0) profilen styrer de effektive bindinger (rørstykke-typer, portenes dele): `meta` er ikke en CONFIG_TABLE, så
        # generationen tælles op her — ellers viser Overview og adgangen forældede bindinger. Det samme gælder `symbol_gen`
        # (symbol-runtimen indlæser profilerne igen, PERF-3).
        if flow is None:
            had = self._execute("DELETE FROM meta WHERE key = ?", (key,)) > 0
            self.config_gen += 1
            self.symbol_gen += 1
            return had
        self._execute("INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                      (key, json.dumps(flow)))
        self.config_gen += 1
        self.symbol_gen += 1
        return True

    _LIB_COLS = "type, label, hint, svg, preset, version, created_at, created_by, updated_at, updated_by"
    def _lib_row(self, r: dict[str, Any]) -> dict[str, Any]:
        try:
            preset = json.loads(r["preset"]) if r.get("preset") else None
        except ValueError:
            preset = None   # beskadiget række — symbolet virker, men uden standardopsætning
        return {**r, "preset": preset}

    def list_library_symbols(self) -> list[dict[str, Any]]:
        return [self._lib_row(r) for r in self._query(f"SELECT {self._LIB_COLS} FROM library_symbols ORDER BY lower(label)")]

    def get_library_symbol(self, sym_type: str) -> dict[str, Any] | None:
        rows = self._query(f"SELECT {self._LIB_COLS} FROM library_symbols WHERE type = ?", (sym_type,))
        return self._lib_row(rows[0]) if rows else None

    def save_library_symbol(self, sym_type: str, label: str, hint: str, svg: str, preset: dict[str, Any] | None,
                            actor: str, replace: bool, max_count: int | None = None) -> dict[str, Any] | None:
        """Opret (replace=False) eller gem ny version (replace=True; version +1 i SQL — ingen read-modify-write).
        `max_count`: et nyt symbol oprettes kun, hvis der er færre end så mange (tjekket under låsen).
        → rækken, eller None hvis den allerede findes (opret) / ikke findes (ny version) / loftet er nået."""
        now = time.time()
        pj = json.dumps(preset, ensure_ascii=False) if preset is not None else None
        with self._lock:
            if replace:
                n = self._conn.execute(
                    "UPDATE library_symbols SET label = ?, hint = ?, svg = ?, preset = ?, version = version + 1, "
                    "updated_at = ?, updated_by = ? WHERE type = ?", (label, hint, svg, pj, now, actor, sym_type)).rowcount
            else:
                full = max_count is not None and self._conn.execute(
                    "SELECT COUNT(*) FROM library_symbols").fetchone()[0] >= max_count
                n = 0 if full else self._conn.execute(
                    "INSERT OR IGNORE INTO library_symbols(type, label, hint, svg, preset, version, created_at, created_by, "
                    "updated_at, updated_by) VALUES (?,?,?,?,?,1,?,?,?,?)",
                    (sym_type, label, hint, svg, pj, now, actor, now, actor)).rowcount
        return self.get_library_symbol(sym_type) if n else None

    def rename_library_symbol(self, sym_type: str, label: str | None, hint: str | None, actor: str) -> bool:
        sets: list[str] = []
        args: list[Any] = []
        if label is not None:
            sets.append("label = ?")
            args.append(label)
        if hint is not None:
            sets.append("hint = ?")
            args.append(hint)
        if not sets:
            return self.get_library_symbol(sym_type) is not None
        args += [time.time(), actor, sym_type]
        return self._execute(f"UPDATE library_symbols SET {', '.join(sets)}, updated_at = ?, updated_by = ? WHERE type = ?",
                             tuple(args)) > 0

    def delete_library_symbol(self, sym_type: str) -> bool:
        return self._execute("DELETE FROM library_symbols WHERE type = ?", (sym_type,)) > 0

    def delete_library_symbols(self, types: list[str]) -> bool:
        """Slet flere egne symboler i én transaktion. Mangler et af dem (fx slettet imens), rulles alt tilbage → False."""
        with self._lock:
            cur = self._conn.cursor()
            self._begin(cur)
            try:
                for t in types:
                    if cur.execute("DELETE FROM library_symbols WHERE type = ?", (t,)).rowcount != 1:
                        self._rollback(cur)
                        return False
                self._commit(cur)
                return True
            except Exception:
                self._rollback(cur)
                raise

    def get_library_layout(self) -> dict[str, Any] | None:
        rows = self._query("SELECT value FROM meta WHERE key = 'library.layout'")
        if not rows:
            return None
        try:
            v = json.loads(rows[0]["value"])
        except ValueError:
            return None
        return v if isinstance(v, dict) else None

    def set_library_layout(self, layout: dict[str, Any], expect_rev: int | None) -> dict[str, Any] | None:
        """Gem hele layoutet, hvis det gemte stadig har revisionen expect_rev (None = ingen kontrol). Læsning,
        sammenligning og skrivning sker under samme lås, så to samtidige gem ikke overskriver hinanden.
        → det gemte layout (rev +1), eller None ved konflikt."""
        with self._lock:
            row = self._conn.execute("SELECT value FROM meta WHERE key = 'library.layout'").fetchone()
            try:
                cur = json.loads(row[0]) if row else {}
            except ValueError:
                cur = {}
            rev = int(cur.get("rev", 0)) if isinstance(cur, dict) else 0
            if expect_rev is not None and expect_rev != rev:
                return None
            out = {**layout, "rev": rev + 1}
            self._conn.execute("INSERT INTO meta(key, value) VALUES ('library.layout', ?) "
                               "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (json.dumps(out, ensure_ascii=False),))
        return out
