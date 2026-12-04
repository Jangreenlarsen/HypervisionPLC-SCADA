"""SQLite-lager (WAL). Lag 4b.

Opdateringer skriver kun de felter der faktisk ændres (CLAUDE.md regel 12: ingen
read-modify-write af hele rækker).

QA-6 (Q-12): `Database` er en facade. Kernen (forbindelse, låse, trace, katalog) bor her; metoderne er delt i mixin-moduler efter
emne — db_schema (skema/migrering), db_tx (transaktioner), db_tags, db_settings, db_library, db_drawings, db_groups, db_connections,
db_symbol_config, db_users, db_audit, db_alarms, db_escalation, db_runtime, db_project — og fælles konstanter i db_common. Alle
offentlige navne importeres stadig herfra (`from app.storage.db import Database, SCHEMA_VERSION, …`).
"""

# ruff: noqa: F401  (db_common/db_schema/db_users genudgives herfra: `from app.storage.db import …` er det offentlige import-sted)
from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path
from types import MappingProxyType
from typing import Any

from ..logthrottle import log_throttle
from .db_common import (
    _BOOL_FIELDS, _db, _has_alarm_config, _row, _WRITE, ALARM_COLUMNS, ALARM_FIELDS, Catalog, CONFIG_TABLES, ENERGY_COLUMNS,
    ENERGY_FIELDS, log, META_FLOW, META_PORTS, META_TRENDVIEW, PLC_FIELDS, prefix_range, PRIORITY_COLUMNS, PRIORITY_FIELDS,
    search_text, SYMBOL_TABLES, TAG_FIELDS, TransactionLost, TREND_COLUMNS, TREND_FIELDS, USER_FIELDS, VersionConflict,
)
from .db_schema import (
    _SCHEMA, check_schema_not_newer, quick_check, read_schema_version, schema_too_new_text, SCHEMA_VERSION, SchemaMixin,
    SchemaTooNew,
)
from .db_tx import TransactionMixin
from .db_tags import PlcTagMixin
from .db_settings import SettingsMixin
from .db_library import LibraryMixin
from .db_drawings import DrawingMixin
from .db_groups import SymbolGroupMixin
from .db_connections import ConnectionMixin
from .db_symbol_config import SymbolConfigMixin
from .db_users import UserMixin, _active_admins
from .db_audit import AuditMixin
from .db_alarms import AlarmMixin
from .db_escalation import EscalationMixin
from .db_runtime import RuntimeMixin
from .db_project import ProjectMixin


def _ro_connect(path: Path) -> sqlite3.Connection:
    """Skrivebeskyttet læseforbindelse til en SQLite-fil (PERF-2): WAL lader læsere køre samtidig med skriveren."""
    con = sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, check_same_thread=False, timeout=30)
    con.row_factory = sqlite3.Row
    return con


class Database(
    SchemaMixin,
    TransactionMixin,
    PlcTagMixin,
    SettingsMixin,
    LibraryMixin,
    DrawingMixin,
    SymbolGroupMixin,
    ConnectionMixin,
    SymbolConfigMixin,
    UserMixin,
    AuditMixin,
    AlarmMixin,
    EscalationMixin,
    RuntimeMixin,
    ProjectMixin,
):
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._path = path
        check_schema_not_newer(path)          # FØR noget skrives: en nyere databases schema_version må aldrig sænkes af `_migrate`
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        # SQLites lower() kender kun ASCII — søgning i alarmhistorikken skal også ramme æøå
        self._conn.create_function("pylower", 1, lambda s: s.lower() if isinstance(s, str) else s, deterministic=True)
        # RLock: `transaction()` holder låsen, og de almindelige metoder (der selv tager den) kaldes inde i den.
        self._lock = threading.RLock()
        self._tx_depth = 0
        self._sp: list[str] = []   # åbne SAVEPOINT-navne (indlejrede skrivninger inde i transaction(), se _begin)
        # Tæller skrivninger til konfigurationen. Hver SQL-sætning ses (også dem i egne transaktioner og kaskader), så
        # en ny skrivevej aldrig kan glemme at ugyldiggøre en gemt beregning. Sessioner, audit og alarmer tæller ikke med.
        self.config_gen = 0
        # Tæller skrivninger (og tilbagerulninger) der ændrer PLC'er eller tags — nøglen til `catalog()` (PERF-1)
        self.catalog_gen = 0
        # Tæller skrivninger, der ændrer hvilke symboler runtimen skal indlæse: tegninger/versioner/symbolopsætninger (via `_trace`)
        # og meta `symbolflow.*`/`symbolports.*` (eksplicit, bagefter skrivningen). Erstatter signaturen, runtimen før lavede med
        # SQL hver runde (PERF-3). Læs tælleren FØR indlæsningen, ikke efter (en skrivning midt i giver så en ny indlæsning).
        self.symbol_gen = 0
        self._catalog: Catalog | None = None
        # Læseforbindelse til tunge forespørgsler (alarmhistorik, audit — PERF-2): åbnes ved første brug, egen lås, så en lang
        # læsning aldrig holder skrivelåsen (login, alarmevaluering).
        self._rlock = threading.Lock()
        self._rconn: sqlite3.Connection | None = None
        self._rclosed = False
        self._conn.set_trace_callback(self._trace)
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            # WAL + NORMAL: ingen korruption ved strømsvigt, højst de seneste transaktioner tabes — og ingen fsync pr. skrivning
            # (SD-kortet, PERF-1). Samme valg som trend-databasen.
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.executescript(_SCHEMA)
            self._migrate()
            self._conn.execute(
                "INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),)
            )

    def _trace(self, sql: str) -> None:
        m = _WRITE.match(sql)
        if m:
            table = m.group(1).lower()
            if table in CONFIG_TABLES:
                self.config_gen += 1
            if table in ("tags", "plcs"):
                self.catalog_gen += 1
            if table in SYMBOL_TABLES:
                self.symbol_gen += 1
        elif sql.lstrip()[:8].upper() == "ROLLBACK":
            self._invalidate()       # en tilbagerullet skrivning kan have nået at blive læst midt i transaktionen

    def invalidate_symbols(self) -> None:
        """Få symbol-runtimen til at indlæse igen (fx efter at tegningsfilerne er skiftet tilbage ved en fejlet gendannelse)."""
        with self._lock:
            self.symbol_gen += 1

    def _invalidate(self) -> None:
        """Ugyldiggør gemte billeder af tags/PLC'er og symboler (efter en tilbagerulning eller tabt transaktion)."""
        self.catalog_gen += 1
        self.symbol_gen += 1

    def close(self) -> None:
        with self._lock:   # låsrækkefølge: `_lock` før `_rlock` (som i TrendDatabase); `_query_ro` tager kun `_rlock`
            with self._rlock:
                self._rclosed = True
                if self._rconn is not None:
                    self._rconn.close()
                    self._rconn = None
            self._conn.close()

    def _query(self, sql: str, args: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
        return [_row(r) for r in rows]

    def _query_ro(self, sql: str, args: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        """Som `_query`, men på den skrivebeskyttede læseforbindelse (PERF-2): en tung læsning (alarmhistorik, audit) holder
        ikke skrivelåsen, så login og alarmevaluering ikke venter på den. Ser kun gemte (committede) data — ikke en
        transaktion, der stadig er åben, heller ikke tråden egen (`transaction()`): brug den ikke til at læse egne
        skrivninger. Kan forbindelsen ikke åbnes, bruges hovedforbindelsen (med en advarsel). Låsrækkefølge: `_lock` før `_rlock`."""
        with self._rlock:
            if self._rconn is None and not self._rclosed:
                try:
                    self._rconn = _ro_connect(self._path)
                    self._rconn.create_function("pylower", 1, lambda s: s.lower() if isinstance(s, str) else s, deterministic=True)
                except (sqlite3.Error, OSError, ValueError):
                    # (begrænset: forsøget gentages ved hvert kald)
                    log_throttle.error("db.read_conn", "Læseforbindelsen til databasen kunne ikke åbnes — bruger hovedforbindelsen",
                                       exc_info=True, logger=log)
                    self._rconn = None
            con = self._rconn
            if con is not None:
                return [_row(r) for r in con.execute(sql, args).fetchall()]
        return self._query(sql, args)

    def catalog(self) -> Catalog:
        """PLC'er og tags som skrivebeskyttet øjebliksbillede, genbrugt til en skrivning rører `plcs` eller `tags` (eller en
        transaktion rulles tilbage) — en rettelse slår altså igennem ved næste kald. Dyr at bygge (alle rækker), billig at
        hente: til de løkker, der kører hvert sekund (alarmevaluering, publicering af alarmtilstand)."""
        with self._lock:
            cat = self._catalog
            if cat is not None and cat.gen == self.catalog_gen:
                return cat
            gen = self.catalog_gen
            tags = tuple(MappingProxyType(r) for r in self._query("SELECT * FROM tags ORDER BY name"))
            plcs = tuple(MappingProxyType(r) for r in self._query("SELECT * FROM plcs ORDER BY key"))
            alarm_tags = tuple(t for t in tags if _has_alarm_config(t))
            cat = Catalog(gen, tags, MappingProxyType({t["name"]: t for t in tags}), alarm_tags,
                          frozenset(t["name"] for t in alarm_tags), plcs)
            self._catalog = cat
            return cat

    def _execute(self, sql: str, args: tuple[Any, ...] = ()) -> int:
        with self._lock:
            return self._conn.execute(sql, args).rowcount

    def _update(self, table: str, pk: str, key: str, changes: dict[str, Any], allowed: tuple[str, ...]) -> bool:
        fields = [f for f in changes if f in allowed]
        if not fields:
            return self._query(f"SELECT 1 FROM {table} WHERE {pk} = ?", (key,)) != []
        sets = ", ".join(f'"{f}" = ?' for f in fields)
        args = (*(_db(f, changes[f]) for f in fields), time.time(), key)
        return self._execute(f'UPDATE {table} SET {sets}, updated_at = ? WHERE {pk} = ?', args) > 0
