"""Database-metoder: alarmtilstand, udsatte alarme, alarmhistorik og KPI. Mixin til `Database` (db.py) — ren flytning, ingen ændret adfærd."""

from __future__ import annotations

import json
from typing import Any

from .db_common import search_text


class AlarmMixin:
    def list_alarm_states(self) -> list[dict[str, Any]]:
        rows = self._query("SELECT * FROM alarm_state ORDER BY raised_at DESC")
        for r in rows:
            r["value"] = json.loads(r["value"])
        return rows

    def upsert_alarm_state(self, row: dict[str, Any]) -> None:
        self._execute(
            "INSERT INTO alarm_state(key, tag, plc, kind, level, priority, state, raised_at, value, message, acked_by, "
            "acked_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET tag=excluded.tag, "
            "plc=excluded.plc, kind=excluded.kind, level=excluded.level, priority=excluded.priority, "
            "state=excluded.state, raised_at=excluded.raised_at, value=excluded.value, message=excluded.message, "
            "acked_by=excluded.acked_by, acked_at=excluded.acked_at",
            (row["key"], row["tag"], row["plc"], row["kind"], row["level"], row["priority"], row["state"],
             row["raised_at"], json.dumps(row["value"], default=str), row["message"], row.get("acked_by"),
             row.get("acked_at")))

    def delete_alarm_state(self, key: str) -> None:
        self._execute("DELETE FROM alarm_state WHERE key = ?", (key,))

    def list_alarm_shelf(self) -> list[dict[str, Any]]:
        return self._query("SELECT * FROM alarm_shelf ORDER BY until_ts")

    def upsert_alarm_shelf(self, row: dict[str, Any]) -> None:
        self._execute(
            "INSERT INTO alarm_shelf(key, tag, plc, level, priority, message, shelved_by, shelved_at, until_ts, reason) "
            "VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET tag=excluded.tag, plc=excluded.plc, "
            "level=excluded.level, priority=excluded.priority, message=excluded.message, shelved_by=excluded.shelved_by, "
            "shelved_at=excluded.shelved_at, until_ts=excluded.until_ts, reason=excluded.reason",
            (row["key"], row["tag"], row["plc"], row["level"], row["priority"], row["message"], row["shelved_by"],
             row["shelved_at"], row["until_ts"], row["reason"]))

    def delete_alarm_shelf(self, key: str) -> None:
        self._execute("DELETE FROM alarm_shelf WHERE key = ?", (key,))

    def insert_alarm_event(self, entry: dict[str, Any], keep: int) -> None:
        message = entry.get("message", "")
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO alarm_events(ts, key, tag, plc, level, priority, event, value, username, message, search) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (entry["ts"], entry["key"], entry["tag"], entry["plc"], entry["level"], entry["priority"],
                 entry["event"], json.dumps(entry.get("value"), default=str), entry.get("username", ""),
                 message, search_text(entry["tag"], entry["plc"], message)))
            if cur.lastrowid and cur.lastrowid % 500 == 0:
                self._conn.execute("DELETE FROM alarm_events WHERE id <= ?", (cur.lastrowid - keep,))

    def list_alarm_events(self, limit: int, *, q: str = "", ts_from: float | None = None, ts_to: float | None = None,
                          event: str = "", priority: str = "",
                          scope: tuple[set[str], set[str]] | None = None,
                          system: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """Nyeste først. Alle filtre er parametriserede og afgøres i SQL.
        `scope` = (synlige tags, PLC'er for synlige tags); `system` = {"id", "tags", "ids", "all_tags"} (id "" = alle, "-" = uden system)."""
        where: list[str] = []
        args: list[Any] = []
        needle = q.strip().lower()
        if needle:
            by_field = "(instr(pylower(tag), ?) > 0 OR instr(pylower(plc), ?) > 0 OR instr(pylower(message), ?) > 0)"
            if "\n" in needle:
                # (søgekolonnen skiller felterne med linjeskift — et søgeord med linjeskift kunne ramme på tværs af felter)
                where.append(by_field)
                args += [needle, needle, needle]
            else:
                # PERF-4: ét instr på den forud små-bogstavede kolonne; rækker uden (NULL: skrevet uden `search`) søges felt for felt
                where.append(f"(CASE WHEN search IS NULL THEN {by_field} ELSE instr(search, ?) > 0 END)")
                args += [needle, needle, needle, needle]
        if ts_from is not None:
            where.append("ts >= ?")
            args.append(ts_from)
        if ts_to is not None:
            where.append("ts <= ?")
            args.append(ts_to)
        if event:
            where.append("event = ?")
            args.append(event)
        if priority:
            where.append("priority = ?")
            args.append(priority)
        if scope is not None:
            tags, plcs = sorted(scope[0]), sorted(scope[1])
            where.append(f"(tag IN ({','.join('?' * len(tags))}) OR (tag = '' AND plc IN ({','.join('?' * len(plcs))})))")
            args += tags + plcs
        if system is not None and system.get("id"):
            # Samme regler som frontendens inSystem: hændelser uden tag (SCADA, PLC-forbindelse) hører til alle systemer;
            # symbolalarmer (nøgle sym:<tegning>:…) til deres tegning; tag-alarmer til tegninger, der bruger tagget.
            general = "(tag = '' AND key NOT LIKE 'sym:%')"
            drawing = "substr(key, 5, instr(substr(key, 5), ':') - 1)"
            if system["id"] == "-":
                ids, all_tags = sorted(system["ids"]), sorted(system["all_tags"])
                where.append(f"({general} OR (key LIKE 'sym:%' AND {drawing} NOT IN ({','.join('?' * len(ids))}))"
                             f" OR (key NOT LIKE 'sym:%' AND tag != '' AND tag NOT IN ({','.join('?' * len(all_tags))})))")
                args += ids + all_tags
            else:
                tags = sorted(system["tags"])
                where.append(f"({general} OR (key LIKE 'sym:%' AND {drawing} = ?)"
                             f" OR (key NOT LIKE 'sym:%' AND tag IN ({','.join('?' * len(tags))})))")
                args += [system["id"]] + tags
        sql = "SELECT * FROM alarm_events" + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY id DESC LIMIT ?"
        rows = self._query_ro(sql, tuple(args) + (limit,))   # læseforbindelsen: op til 50.000 rækker holder ikke skrivelåsen (PERF-2)
        for r in rows:
            r["value"] = json.loads(r["value"])
            r.pop("search", None)      # intern søgekolonne (PERF-4) — ikke en del af API'et
        return rows

    def alarm_kpi(self, now: float, top_n: int = 5, top_days: float = 7.0) -> dict[str, Any]:
        """Nøgletal for alarmbelastningen (EEMUA 191) ud fra `raise`-hændelserne: antal seneste time/døgn, travleste 10 minutter
        det seneste døgn og de hyppigste alarmer de seneste dage. Læseforbindelsen (PERF-2); alt afgøres i SQL på `ts`-indekset."""
        def count(since: float) -> int:
            return int(self._query_ro("SELECT COUNT(*) AS n FROM alarm_events WHERE event = 'raise' AND ts >= ? AND ts <= ?",
                                      (since, now))[0]["n"])
        peak = self._query_ro(
            "SELECT COUNT(*) AS n FROM alarm_events WHERE event = 'raise' AND ts >= ? AND ts <= ? "
            "GROUP BY CAST(ts / 600 AS INTEGER) ORDER BY n DESC LIMIT 1", (now - 86400.0, now))
        # (SQLite: de ikke-aggregerede kolonner kommer fra rækken med MAX(ts), dvs. den seneste hændelse for alarmen)
        top = self._query_ro(
            "SELECT key, tag, plc, level, priority, message, COUNT(*) AS n, MAX(ts) AS last_ts FROM alarm_events "
            "WHERE event = 'raise' AND ts >= ? AND ts <= ? GROUP BY key ORDER BY n DESC, last_ts DESC LIMIT ?",
            (now - top_days * 86400.0, now, top_n))
        return {"raises_1h": count(now - 3600.0), "raises_24h": count(now - 86400.0),
                "peak_10min_24h": int(peak[0]["n"]) if peak else 0,
                "top": [{"key": r["key"], "tag": r["tag"], "plc": r["plc"], "level": r["level"], "priority": r["priority"],
                         "message": r["message"], "count": int(r["n"]), "last_ts": r["last_ts"]} for r in top],
                "top_days": top_days}

    def alarm_raise_times(self, tags: list[str], ts_from: float, ts_to: float, limit: int) -> list[tuple[str, float]]:
        """Tidspunkter for `raise`-hændelser på de angivne tags i [ts_from, ts_to], ældste først (til driftsrapporten, NY-6).
        Højst `limit` + 1 rækker, så kalderen kan se, om grænsen blev ramt. Læseforbindelsen (PERF-2); afgøres på `ts`-indekset."""
        if not tags:
            return []
        rows = self._query_ro(
            f"SELECT tag, ts FROM alarm_events WHERE event = 'raise' AND ts >= ? AND ts <= ? AND tag IN ({','.join('?' * len(tags))}) "
            "ORDER BY ts LIMIT ?", (ts_from, ts_to, *tags, limit + 1))
        return [(r["tag"], float(r["ts"])) for r in rows]
