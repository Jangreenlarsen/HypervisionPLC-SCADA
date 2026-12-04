"""Database-metoder: eksport og gendannelse af hele projektet (backup/restore). Mixin til `Database` (db.py) — ren flytning, ingen ændret adfærd."""

from __future__ import annotations

import json
import time
from typing import Any

from .db_common import _db, ALARM_FIELDS, ENERGY_FIELDS, META_FLOW, META_PORTS, META_TRENDVIEW, prefix_range, PRIORITY_FIELDS, TREND_FIELDS


class ProjectMixin:
    def export_project(self) -> dict[str, Any]:
        """Hele projektet (uden brugere, sessioner og audit) — til backup."""
        return {
            "plcs": self._query("SELECT key, name, base_url, username, enabled, sse_enabled, verify_tls FROM plcs ORDER BY key"),
            "tags": self._query('SELECT name, source, description, unit, scale, "offset", decimals, writable, min, max, '
                                "confirm_write, " + ", ".join(ALARM_FIELDS + TREND_FIELDS + ENERGY_FIELDS + PRIORITY_FIELDS) + " FROM tags ORDER BY name"),
            "drawings": self._query("SELECT id, name, active_version, disabled, parent_id FROM drawings ORDER BY id"),
            "versions": self._query("SELECT drawing_id, version, comment, size, width, height, created_at "
                                    "FROM drawing_versions ORDER BY drawing_id, version"),
            "bindings": self.list_all_bindings(),
            "symbol_meta": self.list_all_symbol_meta(),
            # Symbol-konfigurationer — men aldrig PIN-hashes eller driftstilstand (symbol_pins/symbol_state)
            "symbol_config": [{"drawing_id": r["drawing_id"], "element": r["element"], "config": r["config"]}
                              for r in self.list_symbol_configs()],
            "symbol_groups": self._export_groups(),
            "connection_groups": [{k: r[k] for k in ("drawing_id", "name", "is_default", "members", "anims")}
                                  for r in self.list_connection_groups()],
            "sim_scenarios": [{k: r[k] for k in ("drawing_id", "name", "values", "positions")} for r in self.list_sim_scenarios()],
            "trend_views": self.list_trend_views(),
            "symbol_ports": self.list_symbol_ports(),
            "symbol_flow": self.list_symbol_flow(),
            "library_symbols": [{k: r[k] for k in ("type", "label", "hint", "svg", "preset", "version")}
                                for r in self.list_library_symbols()],
            "library_layout": self.get_library_layout(),
            "settings": {"start_drawing": self.get_setting("start_drawing")},
            "schedules": [{k: s[k] for k in ("name", "tag", "enabled", "default_value", "entries", "exceptions")}
                          for s in self.list_schedules()],
        }

    def replace_project(self, data: dict[str, Any]) -> None:
        """Erstat PLC'er, tags, tegninger og bindinger i ÉN transaktion (alt eller intet).
        Brugere, sessioner og audit røres ikke."""
        now = time.time()
        with self._lock:
            cur = self._conn.cursor()
            self._begin(cur)
            try:
                # B5 (funktionsanalyse): PIN-koder er ikke i backuppen, men forsvinder med tegningerne (CASCADE) — gem dem
                # og læg dem tilbage for symboler der stadig findes efter gendannelsen.
                pins = cur.execute("SELECT drawing_id, element, pin_hash, set_by, set_at FROM symbol_pins").fetchall()
                for table in ("schedules", "symbol_meta", "bindings", "drawing_versions", "drawings", "tags", "plcs"):
                    cur.execute(f"DELETE FROM {table}")
                for p in data["plcs"]:
                    cur.execute(
                        "INSERT INTO plcs(key, name, base_url, username, enabled, sse_enabled, verify_tls, created_at, "
                        "updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                        (p["key"], p["name"], p["base_url"], p["username"], _db("enabled", p["enabled"]),
                         _db("sse_enabled", p["sse_enabled"]), _db("verify_tls", p["verify_tls"]), now, now))
                for t in data["tags"]:
                    cur.execute(
                        'INSERT INTO tags(name, source, plc, description, unit, scale, "offset", decimals, writable, '
                        "min, max, confirm_write, " + ", ".join(ALARM_FIELDS + TREND_FIELDS + ENERGY_FIELDS + PRIORITY_FIELDS) + ", created_at, updated_at) "
                        "VALUES (" + ",".join("?" * (14 + len(ALARM_FIELDS) + len(TREND_FIELDS) + len(ENERGY_FIELDS) + len(PRIORITY_FIELDS))) + ")",
                        (t["name"], t["source"], t["plc"], t["description"], t["unit"], t["scale"], t["offset"],
                         t["decimals"], _db("writable", t["writable"]), t["min"], t["max"],
                         _db("confirm_write", t["confirm_write"]),
                         *(t.get(f, 0.0 if f in ("alarm_deadband", "alarm_delay_s") else None) for f in ALARM_FIELDS),
                         _db("trend", t.get("trend", False)), t.get("trend_interval_s", 10.0),
                         t.get("energy"), t.get("energy_factor", 1.0), t.get("priority") or "normal",
                         now, now))
                for d in data["drawings"]:
                    cur.execute("INSERT INTO drawings(id, name, active_version, created_at, updated_at, disabled, parent_id) VALUES (?,?,?,?,?,?,?)",
                                (d["id"], d["name"], d["active_version"], now, now, 1 if d.get("disabled") else 0,
                                 d.get("parent_id")))   # valideret i BackupService.validate (ældre backups: ingen forælder)
                for s in data.get("schedules", []):
                    cur.execute(
                        "INSERT INTO schedules(name, tag, enabled, default_value, entries, exceptions, created_at, updated_at) "
                        "VALUES (?,?,?,?,?,?,?,?)",
                        (s["name"], s["tag"], int(s["enabled"]), s["default_value"], json.dumps(s["entries"]),
                         json.dumps(s["exceptions"]), now, now))
                # Start-tegningen følger projektet (samme transaktion — kan ikke pege på en tegning der ikke findes)
                cur.execute("DELETE FROM meta WHERE key = 'setting.start_drawing'")
                cur.execute("DELETE FROM meta WHERE key >= ? AND key < ?", prefix_range(META_TRENDVIEW))
                cur.execute("DELETE FROM meta WHERE key >= ? AND key < ?", prefix_range(META_PORTS))
                for sym_type, ports in (data.get("symbol_ports") or {}).items():
                    cur.execute("INSERT INTO meta(key, value) VALUES (?, ?)", (f"{META_PORTS}{sym_type}", json.dumps(ports)))
                # Ind/ud-definitioner (v4.13.0) — kun hvis backuppen har dem (ældre backups: uændret)
                if "symbol_flow" in data:
                    cur.execute("DELETE FROM meta WHERE key >= ? AND key < ?", prefix_range(META_FLOW))
                    for sym_type, flow in (data.get("symbol_flow") or {}).items():
                        cur.execute("INSERT INTO meta(key, value) VALUES (?, ?)", (f"{META_FLOW}{sym_type}", json.dumps(flow)))
                self.symbol_gen += 1     # (drawings tælles allerede op af _trace; her også ports/flow i meta)
                # Egne symboler og bibliotekets opdeling (v3.28.0) — kun hvis backuppen har dem (ældre backups: uændret)
                if "library_symbols" in data:
                    cur.execute("DELETE FROM library_symbols")
                    for ls in data["library_symbols"]:
                        cur.execute(
                            "INSERT INTO library_symbols(type, label, hint, svg, preset, version, created_at, created_by, "
                            "updated_at, updated_by) VALUES (?,?,?,?,?,?,?,?,?,?)",
                            (ls["type"], ls["label"], ls["hint"], ls["svg"],
                             json.dumps(ls["preset"], ensure_ascii=False) if ls.get("preset") is not None else None,
                             ls["version"], now, "restore", now, "restore"))
                if "library_layout" in data:
                    old = cur.execute("SELECT value FROM meta WHERE key = 'library.layout'").fetchone()
                    try:
                        old_rev = int(json.loads(old[0]).get("rev", 0)) if old else 0
                    except (ValueError, AttributeError, TypeError):
                        old_rev = 0
                    cur.execute("DELETE FROM meta WHERE key = 'library.layout'")
                    cur.execute("INSERT INTO meta(key, value) VALUES ('library.layout', ?)",
                                (json.dumps({**(data["library_layout"] or {}), "rev": old_rev + 1}, ensure_ascii=False),))
                for v in data.get("trend_views", []):
                    cur.execute("INSERT INTO meta(key, value) VALUES (?, ?)",
                                (f"setting.{self._trendview_key(v['name'])}", json.dumps(v, ensure_ascii=False)))
                start = (data.get("settings") or {}).get("start_drawing")
                if start:
                    cur.execute("INSERT INTO meta(key, value) VALUES ('setting.start_drawing', ?)", (start,))
                for v in data["versions"]:
                    cur.execute(
                        "INSERT INTO drawing_versions(drawing_id, version, comment, size, width, height, created_at) "
                        "VALUES (?,?,?,?,?,?,?)",
                        (v["drawing_id"], v["version"], v["comment"], v["size"], v["width"], v["height"],
                         v.get("created_at") or now))
                for m in data.get("symbol_meta", []):
                    cur.execute("INSERT INTO symbol_meta(drawing_id, element, description) VALUES (?,?,?)",
                                (m["drawing_id"], m["element"], m["description"]))
                # Tegningerne er slettet ovenfor → symbol_config/-pins/-state er væk via ON DELETE CASCADE.
                # Konfigurationerne lægges ind igen; koder kun for symboler der fandtes før (samme server).
                for c in data.get("symbol_config", []):
                    cur.execute("INSERT INTO symbol_config(drawing_id, element, config, updated_at, updated_by) "
                                "VALUES (?,?,?,?,?)",
                                (c["drawing_id"], c["element"], json.dumps(c["config"], ensure_ascii=False), now, "restore"))
                restored = {(c["drawing_id"], c["element"]) for c in data.get("symbol_config", [])}
                cur.executemany("INSERT INTO symbol_pins(drawing_id, element, pin_hash, set_by, set_at) VALUES (?,?,?,?,?)",
                                [tuple(p) for p in pins if (p[0], p[1]) in restored])
                for i, g in enumerate(data.get("symbol_groups", [])):
                    gid = cur.execute("INSERT INTO symbol_groups(drawing_id, name, kind, sort, updated_at, updated_by) "
                                      "VALUES (?,?,?,?,?,?)", (g["drawing_id"], g["name"], g["kind"], i, now, "restore")).lastrowid
                    cur.executemany("INSERT INTO symbol_group_members(group_id, element, sort) VALUES (?,?,?)",
                                    [(gid, el, j) for j, el in enumerate(g["members"])])
                    for el, anims in (g.get("anims") or {}).items():
                        cur.execute("INSERT INTO symbol_group_anims(group_id, element, anims, updated_at, updated_by) "
                                    "VALUES (?,?,?,?,?)", (gid, el, json.dumps(anims, ensure_ascii=False), now, "restore"))
                for i, g in enumerate(data.get("connection_groups", [])):       # forbindelsesgrupper (v6.1.0); ældre backups har ingen
                    cur.execute("INSERT INTO connection_groups(drawing_id, name, is_default, members, anims, sort, updated_at, updated_by) "
                                "VALUES (?,?,?,?,?,?,?,?)", (g["drawing_id"], g["name"], 1 if g["is_default"] else 0, json.dumps(g["members"]),
                                                             json.dumps(g["anims"], ensure_ascii=False), i, now, "restore"))
                for s in data.get("sim_scenarios", []):       # simulatorens scenarier (v6.5.0); ældre backups har ingen
                    cur.execute("INSERT INTO sim_scenarios(drawing_id, name, vals, positions, updated_at, updated_by) VALUES (?,?,?,?,?,?)",
                                (s["drawing_id"], s["name"], json.dumps(s["values"], ensure_ascii=False), json.dumps(s["positions"]),
                                 now, "restore"))
                for b in data["bindings"]:
                    cur.execute("INSERT INTO bindings(drawing_id, element, position, tag, anim, params) VALUES (?,?,?,?,?,?)",
                                (b["drawing_id"], b["element"], b["position"], b["tag"], b["anim"],
                                 json.dumps(b["params"])))
                self._commit(cur)
            except Exception:
                self._rollback(cur)
                raise

    def _export_groups(self) -> list[dict[str, Any]]:
        anims: dict[int, dict[str, list[dict[str, Any]]]] = {}
        for a in self.list_group_anims():
            anims.setdefault(a["group_id"], {})[a["element"]] = a["anims"]
        return [{**{k: g[k] for k in ("drawing_id", "name", "kind", "members")}, "anims": anims.get(g["id"], {})}
                for g in self.list_symbol_groups()]
