"""Database-metoder: PLC'er og tags (inkl. kaskadefjernelse, services/plc_removal.py). Mixin til `Database` (db.py) — ren flytning, ingen ændret adfærd."""

from __future__ import annotations

import json
import time
from typing import Any

from .db_common import _db, PLC_FIELDS, TAG_FIELDS


class PlcTagMixin:
    def list_plcs(self) -> list[dict[str, Any]]:
        return self._query("SELECT * FROM plcs ORDER BY key")

    def get_plc(self, key: str) -> dict[str, Any] | None:
        rows = self._query("SELECT * FROM plcs WHERE key = ?", (key,))
        return rows[0] if rows else None

    def insert_plc(self, key: str, values: dict[str, Any]) -> None:
        now = time.time()
        cols = ["key", *PLC_FIELDS, "created_at", "updated_at"]
        args = (key, *(_db(f, values[f]) for f in PLC_FIELDS), now, now)
        self._execute(f"INSERT INTO plcs({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", args)

    def update_plc(self, key: str, changes: dict[str, Any]) -> bool:
        return self._update("plcs", "key", key, changes, PLC_FIELDS)

    def delete_plc(self, key: str) -> bool:
        with self.transaction():   # NY-12: PLC'en og dens spærring forsvinder samlet
            deleted = self._execute("DELETE FROM plcs WHERE key = ?", (key,)) > 0
            self._execute("DELETE FROM remote_lock WHERE scope = ?", (key,))
        return deleted

    def move_plc_tags(self, key: str, target: str, sources: dict[str, str]) -> bool:
        """Flyt alle PLC'ens tags til `target` (ny kilde pr. tag) og slet PLC'en — i én transaktion. Har PLC'en fået flere
        tags imens (dem `sources` ikke kender), rulles alt tilbage → False."""
        with self._lock:
            cur = self._conn.cursor()
            self._begin(cur)
            try:
                if cur.execute("SELECT 1 FROM plcs WHERE key = ?", (target,)).fetchone() is None:
                    self._rollback(cur)
                    return False
                for name, source in sources.items():
                    cur.execute("UPDATE tags SET source = ?, plc = ? WHERE name = ? AND plc = ?", (source, target, name, key))
                    cur.execute("UPDATE alarm_state SET plc = ? WHERE tag = ?", (target, name))
                if cur.execute("SELECT COUNT(*) FROM tags WHERE plc = ?", (key,)).fetchone()[0]:
                    self._rollback(cur)
                    return False
                cur.execute("DELETE FROM plcs WHERE key = ?", (key,))
                cur.execute("DELETE FROM remote_lock WHERE scope = ?", (key,))
                self._commit(cur)
                return True
            except Exception:
                self._rollback(cur)
                raise

    def remove_plc_cascade(self, key: str, names: list[str], configs: list[tuple[str, str, dict[str, Any]]],
                           groups: list[tuple[int, str, list[dict[str, Any]]]], schedule_ids: list[int],
                           views: dict[str, dict[str, Any] | None], api_scopes: dict[str, dict[str, Any]],
                           actor: str) -> dict[str, int] | None:
        return self._remove_tags_cascade(key, names, configs, groups, schedule_ids, views, api_scopes, actor)

    def remove_tags_cascade(self, names: list[str], configs: list[tuple[str, str, dict[str, Any]]],
                            groups: list[tuple[int, str, list[dict[str, Any]]]], schedule_ids: list[int],
                            views: dict[str, dict[str, Any] | None], api_scopes: dict[str, dict[str, Any]],
                            actor: str) -> dict[str, int] | None:
        """Som remove_plc_cascade, men kun tagsene `names` (v3.35.0: slet tags i brug). Er et af dem væk → None."""
        return self._remove_tags_cascade(None, names, configs, groups, schedule_ids, views, api_scopes, actor)

    def _remove_tags_cascade(self, key: str | None, names: list[str], configs: list[tuple[str, str, dict[str, Any]]],
                             groups: list[tuple[int, str, list[dict[str, Any]]]], schedule_ids: list[int],
                             views: dict[str, dict[str, Any] | None], api_scopes: dict[str, dict[str, Any]],
                             actor: str) -> dict[str, int] | None:
        """Fjern PLC'en, dens tags (`names`) og alle henvisninger til dem i én transaktion: bindinger (også løbelysets
        retnings-tag), rensede symbolopsætninger og gruppe-animationer, ugeprogrammer, trendvisninger, API-nøglers scope og
        aktuelle alarmtilstande. Alarmhændelserne bevares (historik). Har PLC'en fået tags imens → rul tilbage, None."""
        wanted = set(names)
        counts = {"bindings": 0, "symbols": 0, "groups": 0, "schedules": 0, "views": 0, "api_keys": 0, "alarms": 0, "tags": 0}
        now = time.time()
        with self._lock:
            cur = self._conn.cursor()
            self._begin(cur)
            try:
                if key is not None:
                    current = {r[0] for r in cur.execute("SELECT name FROM tags WHERE plc = ?", (key,)).fetchall()}
                else:
                    current = {n for n in wanted if cur.execute("SELECT 1 FROM tags WHERE name = ?", (n,)).fetchone()}
                if current != wanted:
                    self._rollback(cur)
                    return None
                for n in names:
                    counts["bindings"] += cur.execute("DELETE FROM bindings WHERE tag = ?", (n,)).rowcount
                    counts["alarms"] += cur.execute("DELETE FROM alarm_state WHERE tag = ?", (n,)).rowcount
                for did, el, pos, params in cur.execute(
                        "SELECT drawing_id, element, position, params FROM bindings WHERE anim = 'flow'").fetchall():
                    try:
                        p = json.loads(params or "{}")
                    except ValueError:
                        continue
                    if isinstance(p, dict) and p.get("dir_tag") in wanted:
                        p["dir_tag"] = ""
                        cur.execute("UPDATE bindings SET params = ? WHERE drawing_id = ? AND element = ? AND position = ?",
                                    (json.dumps(p, ensure_ascii=False), did, el, pos))
                        counts["bindings"] += 1
                for did, el, cfg in configs:
                    cur.execute("UPDATE symbol_config SET config = ?, updated_at = ?, updated_by = ? WHERE drawing_id = ? AND element = ?",
                                (json.dumps(cfg, ensure_ascii=False), now, actor, did, el))
                    counts["symbols"] += 1
                for gid, el, anims in groups:
                    if anims:
                        cur.execute("UPDATE symbol_group_anims SET anims = ?, updated_at = ?, updated_by = ? WHERE group_id = ? AND element = ?",
                                    (json.dumps(anims, ensure_ascii=False), now, actor, gid, el))
                    else:
                        cur.execute("DELETE FROM symbol_group_anims WHERE group_id = ? AND element = ?", (gid, el))
                    counts["groups"] += 1
                for sid in schedule_ids:
                    counts["schedules"] += cur.execute("DELETE FROM schedules WHERE id = ?", (sid,)).rowcount
                for name, view in views.items():
                    k = f"setting.{self._trendview_key(name)}"
                    if view is None:
                        cur.execute("DELETE FROM meta WHERE key = ?", (k,))
                    else:
                        cur.execute("UPDATE meta SET value = ? WHERE key = ?", (json.dumps(view, ensure_ascii=False), k))
                    counts["views"] += 1
                for kid, scope in api_scopes.items():
                    counts["api_keys"] += cur.execute("UPDATE api_keys SET scope = ? WHERE id = ?", (json.dumps(scope), kid)).rowcount
                if key is not None:
                    counts["tags"] = cur.execute("DELETE FROM tags WHERE plc = ?", (key,)).rowcount
                    cur.execute("DELETE FROM plcs WHERE key = ?", (key,))
                    cur.execute("DELETE FROM remote_lock WHERE scope = ?", (key,))
                else:
                    counts["tags"] = sum(cur.execute("DELETE FROM tags WHERE name = ?", (n,)).rowcount for n in names)
                self._commit(cur)
                return counts
            except Exception:
                self._rollback(cur)
                raise

    def list_tags(self, plc: str | None = None) -> list[dict[str, Any]]:
        if plc is None:
            return self._query("SELECT * FROM tags ORDER BY name")
        return self._query("SELECT * FROM tags WHERE plc = ? ORDER BY name", (plc,))

    def count_tags(self, plc: str) -> int:
        with self._lock:
            return int(self._conn.execute("SELECT COUNT(*) FROM tags WHERE plc = ?", (plc,)).fetchone()[0])

    def get_tag(self, name: str) -> dict[str, Any] | None:
        rows = self._query("SELECT * FROM tags WHERE name = ?", (name,))
        return rows[0] if rows else None

    def insert_tag(self, name: str, values: dict[str, Any]) -> None:
        now = time.time()
        cols = ["name", *TAG_FIELDS, "created_at", "updated_at"]
        defaults = {"alarm_deadband": 0.0, "alarm_delay_s": 0.0, "trend": False, "trend_interval_s": 10.0,
                    "energy_factor": 1.0, "priority": "normal"}
        args = (name, *(_db(f, values.get(f, defaults.get(f))) for f in TAG_FIELDS), now, now)
        quoted = ",".join(f'"{c}"' for c in cols)
        self._execute(f"INSERT INTO tags({quoted}) VALUES ({','.join('?' * len(cols))})", args)

    def update_tag(self, name: str, changes: dict[str, Any]) -> bool:
        return self._update("tags", "name", name, changes, TAG_FIELDS)

    def delete_tag(self, name: str) -> bool:
        return self._execute("DELETE FROM tags WHERE name = ?", (name,)) > 0

    def list_energy_tags(self) -> list[dict[str, Any]]:
        return self._query("SELECT * FROM tags WHERE energy IS NOT NULL ORDER BY name")

    def list_trend_tags(self) -> list[dict[str, Any]]:
        return self._query("SELECT * FROM tags WHERE trend = 1 ORDER BY name")
