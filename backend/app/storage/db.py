"""SQLite-lager (WAL). Lag 4b.

Opdateringer skriver kun de felter der faktisk ændres (CLAUDE.md regel 12: ingen
read-modify-write af hele rækker).
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, Iterator, Mapping, NamedTuple

from ..logthrottle import log_throttle

log = logging.getLogger(__name__)

SCHEMA_VERSION = 26   # 26: remote_lock — lokal/fjern-spærring pr. PLC (og for alle): manuel spærring med begrundelse + valgfrit lokal-signal-tag (NY-12, additiv, ingen backfill: ingen række = ikke spærret); 25: alarm_escalations + escalation_sends (sendelog til loftet) — eskalering af notifikationer for ikke-kvitterede alarmer, én række pr. (alarm-forekomst, trin) (NY-4, additiv, ingen backfill); 24: alarm_events.search (små bogstaver, til søgning) + indekser på bindings(tag) og alarm_state(tag) (v6.40.0; alarm_events(tag, ts) er målt og udeladt: ingen forespørgsel bruger det, og det gør den scopede historik 3-9 gange langsommere, PERF-3/4, additiv, backfill i _migrate); 23: pulse_pending + schedule_state — puls og ugeprogram overlever genstart (v6.26.0, additiv); 22: drawings.parent_id — tegningshierarki, ISA-101 (v6.22.0, additiv); 21: tags.alarm_consequence/alarm_action/alarm_response_min (v6.20.0, additiv); 20: alarm_shelf — udsatte alarme (v6.19.0, additiv); 19: tags.alarm_priority (v6.18.0, additiv); 18: sim_scenarios (v6.5.0, additiv); 17: connection_groups (v6.1.0, additiv); 14: tags.priority (FEATURE_TAG_PRIORITET); 15: signal_paths (v4.2.0, additiv); 16: signalvej som objekt (v5.0.0)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS plcs (
    key         TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    base_url    TEXT NOT NULL,
    username    TEXT NOT NULL,
    enabled     INTEGER NOT NULL DEFAULT 1,
    sse_enabled INTEGER NOT NULL DEFAULT 1,
    verify_tls  INTEGER NOT NULL DEFAULT 1,
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS tags (
    name          TEXT PRIMARY KEY,
    source        TEXT NOT NULL,
    plc           TEXT NOT NULL REFERENCES plcs(key),
    description   TEXT NOT NULL DEFAULT '',
    unit          TEXT NOT NULL DEFAULT '',
    scale         REAL NOT NULL DEFAULT 1,
    "offset"      REAL NOT NULL DEFAULT 0,
    decimals      INTEGER,
    writable      INTEGER NOT NULL DEFAULT 0,
    min           REAL,
    max           REAL,
    confirm_write INTEGER NOT NULL DEFAULT 1,
    created_at    REAL NOT NULL,
    updated_at    REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS tags_plc ON tags(plc);
CREATE TABLE IF NOT EXISTS drawings (
    id             TEXT PRIMARY KEY,
    name           TEXT NOT NULL,
    active_version INTEGER NOT NULL,
    created_at     REAL NOT NULL,
    updated_at     REAL NOT NULL,
    disabled       INTEGER NOT NULL DEFAULT 0,
    parent_id      TEXT
);
CREATE TABLE IF NOT EXISTS drawing_versions (
    drawing_id  TEXT NOT NULL REFERENCES drawings(id) ON DELETE CASCADE,
    version     INTEGER NOT NULL,
    comment     TEXT NOT NULL DEFAULT '',
    size        INTEGER NOT NULL,
    width       REAL,
    height      REAL,
    created_at  REAL NOT NULL,
    PRIMARY KEY (drawing_id, version)
);
CREATE TABLE IF NOT EXISTS bindings (
    drawing_id  TEXT NOT NULL REFERENCES drawings(id) ON DELETE CASCADE,
    element     TEXT NOT NULL,
    position    INTEGER NOT NULL,
    tag         TEXT NOT NULL,
    anim        TEXT NOT NULL,
    params      TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (drawing_id, element, position)
);
CREATE INDEX IF NOT EXISTS bindings_tag ON bindings(tag);
CREATE TABLE IF NOT EXISTS users (
    username             TEXT PRIMARY KEY,
    password_hash        TEXT NOT NULL,
    role                 TEXT NOT NULL,
    disabled             INTEGER NOT NULL DEFAULT 0,
    must_change_password INTEGER NOT NULL DEFAULT 0,
    created_at           REAL NOT NULL,
    updated_at           REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash  TEXT PRIMARY KEY,
    username    TEXT NOT NULL REFERENCES users(username) ON DELETE CASCADE,
    created_at  REAL NOT NULL,
    expires_at  REAL NOT NULL,
    ip          TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS sessions_user ON sessions(username);
CREATE TABLE IF NOT EXISTS audit (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts        REAL NOT NULL,
    username  TEXT NOT NULL,
    ip        TEXT NOT NULL DEFAULT '',
    action    TEXT NOT NULL,
    target    TEXT NOT NULL DEFAULT '',
    detail    TEXT NOT NULL DEFAULT '{}',
    result    TEXT NOT NULL,
    message   TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS audit_ts ON audit(ts);
CREATE TABLE IF NOT EXISTS alarm_state (
    key         TEXT PRIMARY KEY,
    tag         TEXT NOT NULL DEFAULT '',
    plc         TEXT NOT NULL DEFAULT '',
    kind        TEXT NOT NULL,
    level       TEXT NOT NULL,
    priority    TEXT NOT NULL,
    state       TEXT NOT NULL,
    raised_at   REAL NOT NULL,
    value       TEXT NOT NULL DEFAULT 'null',
    message     TEXT NOT NULL DEFAULT '',
    acked_by    TEXT,
    acked_at    REAL
);
CREATE INDEX IF NOT EXISTS alarm_state_tag ON alarm_state(tag);
CREATE TABLE IF NOT EXISTS alarm_shelf (
    key         TEXT PRIMARY KEY,
    tag         TEXT NOT NULL,
    plc         TEXT NOT NULL,
    level       TEXT NOT NULL,
    priority    TEXT NOT NULL,
    message     TEXT NOT NULL,
    shelved_by  TEXT NOT NULL,
    shelved_at  REAL NOT NULL,
    until_ts    REAL NOT NULL,
    reason      TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS alarm_escalations (
    key         TEXT NOT NULL,
    raised_at   REAL NOT NULL,
    step        INTEGER NOT NULL,
    sent_at     REAL NOT NULL,
    batch       TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'sent',
    attempts    INTEGER NOT NULL DEFAULT 1,
    targets     TEXT NOT NULL DEFAULT '',
    done        TEXT NOT NULL DEFAULT '',
    cleared     INTEGER NOT NULL DEFAULT 0,
    info        TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (key, raised_at, step)
);
CREATE TABLE IF NOT EXISTS escalation_sends (
    ts          REAL NOT NULL,
    batch       TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS escalation_sends_ts ON escalation_sends(ts);
CREATE TABLE IF NOT EXISTS remote_lock (
    scope       TEXT PRIMARY KEY,
    manual      INTEGER NOT NULL DEFAULT 0,
    reason      TEXT NOT NULL DEFAULT '',
    set_by      TEXT NOT NULL DEFAULT '',
    set_at      REAL NOT NULL DEFAULT 0,
    local_tag   TEXT,
    local_by    TEXT NOT NULL DEFAULT '',
    local_at    REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS pulse_pending (
    tag         TEXT PRIMARY KEY,
    plc         TEXT NOT NULL,
    source      TEXT NOT NULL,
    rest        TEXT NOT NULL,
    started_at  REAL NOT NULL,
    session     TEXT NOT NULL,
    stuck       TEXT
);
CREATE TABLE IF NOT EXISTS schedule_state (
    schedule_id INTEGER PRIMARY KEY REFERENCES schedules(id) ON DELETE CASCADE,
    target      REAL NOT NULL,
    last_seen   REAL,
    updated_at  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS alarm_events (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts        REAL NOT NULL,
    key       TEXT NOT NULL,
    tag       TEXT NOT NULL DEFAULT '',
    plc       TEXT NOT NULL DEFAULT '',
    level     TEXT NOT NULL,
    priority  TEXT NOT NULL,
    event     TEXT NOT NULL,
    value     TEXT NOT NULL DEFAULT 'null',
    username  TEXT NOT NULL DEFAULT '',
    message   TEXT NOT NULL DEFAULT '',
    search    TEXT                      -- tag, plc og besked med små bogstaver (Python lower(), også æøå), adskilt af linjeskift; NULL = endnu ikke udfyldt
);
CREATE INDEX IF NOT EXISTS alarm_events_ts ON alarm_events(ts);
CREATE TABLE IF NOT EXISTS schedules (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL UNIQUE,
    tag           TEXT NOT NULL,
    enabled       INTEGER NOT NULL DEFAULT 1,
    default_value REAL,
    entries       TEXT NOT NULL DEFAULT '[]',
    exceptions    TEXT NOT NULL DEFAULT '[]',
    created_at    REAL NOT NULL,
    updated_at    REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS symbol_meta (
    drawing_id  TEXT NOT NULL REFERENCES drawings(id) ON DELETE CASCADE,
    element     TEXT NOT NULL,
    description TEXT NOT NULL,
    PRIMARY KEY (drawing_id, element)
);
-- Symbolstandard (docs/SYMBOLSTANDARD_IMPLEMENTERING.md afsnit 3): én konfiguration pr. symbol,
-- PIN-hash adskilt (kommer aldrig i svar eller backup) og den lokale tilstand (sidst valgte position).
CREATE TABLE IF NOT EXISTS symbol_config (
    drawing_id  TEXT NOT NULL REFERENCES drawings(id) ON DELETE CASCADE,
    element     TEXT NOT NULL,
    config      TEXT NOT NULL,
    updated_at  REAL NOT NULL,
    updated_by  TEXT NOT NULL,
    PRIMARY KEY (drawing_id, element)
);
CREATE TABLE IF NOT EXISTS symbol_pins (
    drawing_id  TEXT NOT NULL REFERENCES drawings(id) ON DELETE CASCADE,
    element     TEXT NOT NULL,
    pin_hash    TEXT NOT NULL,
    set_by      TEXT NOT NULL,
    set_at      REAL NOT NULL,
    PRIMARY KEY (drawing_id, element)
);
CREATE TABLE IF NOT EXISTS symbol_state (
    drawing_id  TEXT NOT NULL REFERENCES drawings(id) ON DELETE CASCADE,
    element     TEXT NOT NULL,
    chosen      INTEGER,
    chosen_at   REAL NOT NULL,
    chosen_by   TEXT NOT NULL,
    PRIMARY KEY (drawing_id, element)
);
-- Navngivne symbolgrupper (v0.130.0): et udvalg af elementer på en tegning; samme element må være i flere grupper.
CREATE TABLE IF NOT EXISTS symbol_groups (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    drawing_id  TEXT NOT NULL REFERENCES drawings(id) ON DELETE CASCADE,
    name        TEXT NOT NULL,
    kind        TEXT NOT NULL,
    sort        INTEGER NOT NULL DEFAULT 0,
    updated_at  REAL NOT NULL,
    updated_by  TEXT NOT NULL,
    UNIQUE (drawing_id, name)
);
CREATE TABLE IF NOT EXISTS symbol_group_members (
    group_id    INTEGER NOT NULL REFERENCES symbol_groups(id) ON DELETE CASCADE,
    element     TEXT NOT NULL,
    sort        INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (group_id, element)
);
-- Animationer ejet af en gruppe (v0.131.0): pr. gruppe og medlem en liste af animationer (samme form som symbolets egne)
CREATE TABLE IF NOT EXISTS symbol_group_anims (
    group_id    INTEGER NOT NULL REFERENCES symbol_groups(id) ON DELETE CASCADE,
    element     TEXT NOT NULL,
    anims       TEXT NOT NULL,
    updated_at  REAL NOT NULL,
    updated_by  TEXT NOT NULL,
    PRIMARY KEY (group_id, element)
);
-- API-nøgler til integrationer (v3.21.0): kun SHA-256-kontrolsummen gemmes, aldrig nøglen; `scope` er JSON ({all, tags, prefixes})
CREATE TABLE IF NOT EXISTS api_keys (
    id           TEXT PRIMARY KEY,
    name         TEXT NOT NULL UNIQUE,
    key_hash     TEXT NOT NULL UNIQUE,
    prefix       TEXT NOT NULL,
    scope        TEXT NOT NULL DEFAULT '{}',
    ip_allow     TEXT NOT NULL DEFAULT '',
    expires_at   REAL,
    disabled     INTEGER NOT NULL DEFAULT 0,
    created_at   REAL NOT NULL,
    created_by   TEXT NOT NULL,
    last_used_at REAL,
    last_ip      TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS user_drawings (
    username    TEXT NOT NULL,
    drawing_id  TEXT NOT NULL,
    PRIMARY KEY (username, drawing_id)
);
-- Egne symboler i biblioteket (v3.28.0, services/library.py): grafik (renset <g>-fragment) + standardopsætning (preset,
-- dele som delnavne og uden tags). Tegninger har altid deres egen kopi; en ny version tages i brug med "Erstat med symbol".
CREATE TABLE IF NOT EXISTS library_symbols (
    type        TEXT PRIMARY KEY,
    label       TEXT NOT NULL,
    hint        TEXT NOT NULL DEFAULT '',
    svg         TEXT NOT NULL,
    preset      TEXT,
    version     INTEGER NOT NULL DEFAULT 1,
    created_at  REAL NOT NULL,
    created_by  TEXT NOT NULL,
    updated_at  REAL NOT NULL,
    updated_by  TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS library_symbols_label_ci ON library_symbols(lower(label));
-- Forbindelsesgrupper (v6.1.0, services/connection_groups.py): hvordan tegningens forbindelser viser det beregnede flow.
-- Én række pr. tegning har is_default = 1 (standardgruppen "Alle forbindelser", navnet er tomt); de øvrige har medlemmer.
CREATE TABLE IF NOT EXISTS connection_groups (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    drawing_id  TEXT NOT NULL REFERENCES drawings(id) ON DELETE CASCADE,
    name        TEXT NOT NULL,
    is_default  INTEGER NOT NULL DEFAULT 0,
    members     TEXT NOT NULL,
    anims       TEXT NOT NULL,
    sort        INTEGER NOT NULL DEFAULT 0,
    updated_at  REAL NOT NULL,
    updated_by  TEXT NOT NULL,
    UNIQUE (drawing_id, name)
);
-- Simulatorens scenarier (v6.5.0, services/simulator.py): et navngivet sæt simulerede værdier og positioner pr. tegning.
CREATE TABLE IF NOT EXISTS sim_scenarios (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    drawing_id  TEXT NOT NULL REFERENCES drawings(id) ON DELETE CASCADE,
    name        TEXT NOT NULL COLLATE NOCASE,   -- unikt uden hensyn til store/små bogstaver (som backuppens kontrol)
    vals        TEXT NOT NULL,
    positions   TEXT NOT NULL,
    updated_at  REAL NOT NULL,
    updated_by  TEXT NOT NULL,
    UNIQUE (drawing_id, name)
);
-- Signalveje i Tegn (v4.2.0–v6.0.0) — fjernet i v6.0.0-b0395. Tabellen står tom (services/migrations/remove_paths.py tømmer den).
CREATE TABLE IF NOT EXISTS signal_paths (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    drawing_id  TEXT NOT NULL REFERENCES drawings(id) ON DELETE CASCADE,
    name        TEXT NOT NULL,
    data        TEXT NOT NULL,
    updated_at  REAL NOT NULL,
    updated_by  TEXT NOT NULL,
    UNIQUE (drawing_id, name)
);
"""

PLC_FIELDS = ("name", "base_url", "username", "enabled", "sse_enabled", "verify_tls")
# Alarmgrænser pr. tag (NULL = ingen). alarm_on: NULL | 'true' | 'false' for til/fra-tags.
ALARM_COLUMNS = {
    "alarm_hh": "REAL", "alarm_h": "REAL", "alarm_l": "REAL", "alarm_ll": "REAL",
    "alarm_deadband": "REAL NOT NULL DEFAULT 0", "alarm_delay_s": "REAL NOT NULL DEFAULT 0", "alarm_on": "TEXT",
    "alarm_consequence": "TEXT", "alarm_action": "TEXT", "alarm_response_min": "INTEGER",  # rationalisering (v6.20.0), alle valgfri
    "alarm_priority": "TEXT",  # NULL | 'high' | 'medium' | 'low' (v6.18.0): fast prioritet i stedet for niveauets
}
ALARM_FIELDS = tuple(ALARM_COLUMNS)
# Trend-historik pr. tag: slået fra som standard; minimumsinterval mellem gemte værdier.
TREND_COLUMNS = {"trend": "INTEGER NOT NULL DEFAULT 0", "trend_interval_s": "REAL NOT NULL DEFAULT 10"}
TREND_FIELDS = tuple(TREND_COLUMNS)
# Energi pr. tag: None | 'counter' (tæller) | 'power' (effekt); faktor omregner til kWh.
ENERGY_COLUMNS = {"energy": "TEXT", "energy_factor": "REAL NOT NULL DEFAULT 1"}
ENERGY_FIELDS = tuple(ENERGY_COLUMNS)
# Prioritet pr. tag (v2.0.0): "high" = eksterne tags læses med prio=high i PLC'ens Modbus-kø
PRIORITY_COLUMNS = {"priority": "TEXT NOT NULL DEFAULT 'normal'"}
PRIORITY_FIELDS = tuple(PRIORITY_COLUMNS)
TAG_FIELDS = ("source", "plc", "description", "unit", "scale", "offset", "decimals",
              "writable", "min", "max", "confirm_write") + ALARM_FIELDS + TREND_FIELDS + ENERGY_FIELDS + PRIORITY_FIELDS
_BOOL_FIELDS = {"enabled", "sse_enabled", "verify_tls", "writable", "confirm_write", "disabled", "must_change_password",
                "scoped", "trend"}
USER_FIELDS = ("password_hash", "role", "disabled", "must_change_password", "scoped")


# Tabeller, hvis indhold bestemmer, hvilke bindinger/tags en tegning har (v4.12.0: gemte beregninger er gyldige, så længe
# ingen af dem er skrevet til — se Database.config_gen)
CONFIG_TABLES = frozenset({"tags", "drawings", "drawing_versions", "bindings", "symbol_meta", "symbol_config", "symbol_groups",
                           "symbol_group_members", "symbol_group_anims", "library_symbols", "connection_groups"})
# Tabeller, hvis indhold bestemmer, hvilke symboler runtimen indlæser (PERF-3): tegninger (aktiv version, deaktiveret), versioner og
# symbolopsætninger. `meta`-nøglerne `symbolflow.*`/`symbolports.*` tælles op eksplicit (se Database.symbol_gen).
SYMBOL_TABLES = frozenset({"drawings", "drawing_versions", "symbol_config"})
META_FLOW, META_PORTS, META_TRENDVIEW = "symbolflow.", "symbolports.", "setting.trendview."


def prefix_range(prefix: str) -> tuple[str, str]:
    """(fra, til) så `key >= fra AND key < til` rammer præcis nøgler, der begynder med `prefix` (PERF-4). Bruger primærnøgle-indekset og
    — i modsætning til `LIKE 'x.%'` — tolker hverken `_` eller `%` i præfikset som jokertegn og skelner store/små bogstaver."""
    if not prefix or ord(prefix[-1]) >= 0x10FFFF:
        raise ValueError(f"prefix_range: ugyldigt præfiks {prefix!r}")
    return prefix, prefix[:-1] + chr(ord(prefix[-1]) + 1)


_WRITE = re.compile(r'^\s*(?:INSERT(?:\s+OR\s+\w+)?\s+INTO|REPLACE\s+INTO|UPDATE(?:\s+OR\s+\w+)?|DELETE\s+FROM)\s+["`\[]?(\w+)',
                    re.I)


class SchemaTooNew(Exception):
    """Databasen er fra en NYERE version end koden (nedgraderingsværn, DRI-9): intet skrives, og tjenesten starter ikke."""


def read_schema_version(path: Path) -> int | None:
    """`schema_version` i en SQLite-fil — kun læsning, rører hverken skema eller -wal. None: filen findes ikke, har ingen meta-tabel
    eller en værdi, der ikke kan læses som helt tal."""
    if not path.is_file():
        return None
    con = sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=10)
    try:
        row = con.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
    except sqlite3.DatabaseError as exc:
        # kun "ingen meta-tabel" (ny/fremmed fil) og en ødelagt fil ("file is not a database", "malformed") er "ukendt": Database() afgør
        # resten og giver den kendte besked. En LÅST database ("database is locked") må ikke læses som "ingen version" — den kastes.
        if any(t in str(exc).lower() for t in ("no such table", "not a database", "malformed")):
            return None
        raise
    finally:
        con.close()
    try:
        return int(row[0]) if row else None
    except (TypeError, ValueError):
        return None


def check_schema_not_newer(path: Path) -> None:
    """Kaster SchemaTooNew, hvis databasen er skrevet af en nyere version, end denne kode kender (SCHEMA_VERSION)."""
    found = read_schema_version(path)
    if found is not None and found > SCHEMA_VERSION:
        raise SchemaTooNew(schema_too_new_text(path, found))


def schema_too_new_text(path: Path, found: int) -> str:
    return (f"Databasen {path} er fra en NYERE version af SCADA (schema_version {found}; denne version kender højst {SCHEMA_VERSION}) — "
            "den er ikke rørt. Installér den nyere version igen, eller gå tilbage: 'scada-tool update rollback' gendanner også databasen fra "
            "før opdateringen; en ældre backup gendannes med 'scada-tool backup restore'.")


def quick_check(path: Path) -> str:
    """`PRAGMA quick_check` på databasefilen med en egen læseforbindelse (DRI-1) — blokerer ikke tjenestens forbindelse (WAL: læsere
    venter ikke på skrivere). → "ok", eller SQLites beskrivelse af skaden (højst de første 5 linjer). Kaster sqlite3.Error/OSError."""
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
    try:
        rows = con.execute("PRAGMA quick_check(5)").fetchall()
    finally:
        con.close()
    msgs = [str(r[0]) for r in rows]
    return "ok" if msgs == ["ok"] else "; ".join(msgs) or "intet svar"


class TransactionLost(sqlite3.OperationalError):
    """SQLite har selv rullet den åbne `transaction()` tilbage (fx SQLITE_FULL, IOERR, NOMEM): det, der blev skrevet i den, er væk,
    og forbindelsen står i autocommit. Skrivninger må ikke fortsætte som om intet var hændt — kalderen skal afbryde og begynde forfra."""


class VersionConflict(Exception):
    """Tegningen har fået en nyere version end den, redigeringen startede fra (UI-2). `latest`: nyeste version nu,
    `created_at`: hvornår den blev gemt. `kind`: "version" (en nyere version findes) eller "active" (den udgivne version er skiftet,
    fx rullet tilbage, siden redigeringen startede; `active` er den nuværende udgivne version)."""

    def __init__(self, latest: int, created_at: float | None, kind: str = "version", active: int | None = None):
        super().__init__(f"nyeste version er {latest}")
        self.latest = latest
        self.created_at = created_at
        self.kind = kind
        self.active = active


class Catalog(NamedTuple):
    """Skrivebeskyttet øjebliksbillede af PLC'er og tags (PERF-1). Rækkerne er `MappingProxyType`: en kalder kan ikke
    ændre den delte kopi ved en fejl. `gen` er `Database.catalog_gen` da billedet blev læst."""
    gen: int
    tags: tuple[Mapping[str, Any], ...]               # sorteret efter navn (som list_tags)
    by_name: Mapping[str, Mapping[str, Any]]
    alarm_tags: tuple[Mapping[str, Any], ...]         # kun tags med alarmopsætning (grænser eller til/fra)
    alarm_names: frozenset[str]                       # navnene på alarm_tags
    plcs: tuple[Mapping[str, Any], ...]               # sorteret efter nøgle (som list_plcs)


def search_text(tag: str, plc: str, message: str) -> str:
    """Værdien i `alarm_events.search`: tag, PLC og besked med små bogstaver (Python lower(): SQLites egen kender kun ASCII, så
    æøå ville ikke ramme), adskilt af linjeskift, så et søgeord ikke rammer på tværs af felterne. Skal give samme tekst som
    backfill i `_migrate` (`pylower(tag || char(10) || plc || char(10) || message)`)."""
    return f"{tag}\n{plc}\n{message}".lower()


def _has_alarm_config(t: Mapping[str, Any]) -> bool:
    return t["alarm_on"] is not None or any(t[f"alarm_{k}"] is not None for k in ("hh", "h", "l", "ll"))


def _ro_connect(path: Path) -> sqlite3.Connection:
    """Skrivebeskyttet læseforbindelse til en SQLite-fil (PERF-2): WAL lader læsere køre samtidig med skriveren."""
    con = sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, check_same_thread=False, timeout=30)
    con.row_factory = sqlite3.Row
    return con


class Database:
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

    def _migrate(self) -> None:
        """Tilføj kolonner til eksisterende databaser (CREATE TABLE IF NOT EXISTS ændrer ikke gamle tabeller)."""
        cols = {r[1] for r in self._conn.execute("PRAGMA table_info(users)").fetchall()}
        if "scoped" not in cols:
            # 0 = adgang til alle tegninger (som før) — eksisterende brugere bevarer deres adgang
            self._conn.execute("ALTER TABLE users ADD COLUMN scoped INTEGER NOT NULL DEFAULT 0")
        drawing_cols = {r[1] for r in self._conn.execute("PRAGMA table_info(drawings)").fetchall()}
        if "disabled" not in drawing_cols:
            # v1.6.0: en deaktiveret tegning er offline (ingen live-data, ingen betjening). 0 = aktiv som før.
            self._conn.execute("ALTER TABLE drawings ADD COLUMN disabled INTEGER NOT NULL DEFAULT 0")
        if "parent_id" not in drawing_cols:
            # v6.22.0: valgfri overordnet tegning (ISA-101: overblik → område → detalje). NULL = øverste niveau som før.
            self._conn.execute("ALTER TABLE drawings ADD COLUMN parent_id TEXT")
        tag_cols = {r[1] for r in self._conn.execute("PRAGMA table_info(tags)").fetchall()}
        for col, ddl in {**ALARM_COLUMNS, **TREND_COLUMNS, **ENERGY_COLUMNS, **PRIORITY_COLUMNS}.items():
            if col not in tag_cols:
                self._conn.execute(f"ALTER TABLE tags ADD COLUMN {col} {ddl}")
        # Brugernavne er unikke uanset store/små bogstaver. Findes der allerede dubletter, springes indekset over
        # (de eksisterende konti røres ikke) — oprettelse tjekkes under alle omstændigheder i `get_user_ci`.
        try:
            self._conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS users_username_ci ON users(lower(username))")
        except sqlite3.IntegrityError:
            log.warning("Brugernavne med forskellig store/små bogstaver findes allerede — unikt indeks springes over")
        # NY-4: eskaleringstabellen har skiftet form under udviklingen — manglende kolonner tilføjes med standardværdier (additivt)
        esc_cols = {r[1] for r in self._conn.execute("PRAGMA table_info(alarm_escalations)").fetchall()}
        for col, ddl in {"batch": "TEXT NOT NULL DEFAULT ''", "status": "TEXT NOT NULL DEFAULT 'sent'", "attempts": "INTEGER NOT NULL DEFAULT 1",
                         "targets": "TEXT NOT NULL DEFAULT ''", "done": "TEXT NOT NULL DEFAULT ''", "cleared": "INTEGER NOT NULL DEFAULT 0",
                         "info": "TEXT NOT NULL DEFAULT ''"}.items():
            if esc_cols and col not in esc_cols:
                self._conn.execute(f"ALTER TABLE alarm_escalations ADD COLUMN {col} {ddl}")
        event_cols = {r[1] for r in self._conn.execute("PRAGMA table_info(alarm_events)").fetchall()}
        if "search" not in event_cols:
            # v6.40.0 (schema 24): søgekolonnen til alarmhistorikken. NULL på gamle rækker udfyldes lige nedenfor.
            self._conn.execute("ALTER TABLE alarm_events ADD COLUMN search TEXT")
        # Backfill (også efter en afbrudt migrering og for rækker skrevet uden `search`): ét UPDATE er atomart, så en afbrydelse
        # lader rækkerne stå som NULL, og næste start tager dem igen. Søgningen falder tilbage til felterne for rækker med NULL.
        # En fejl her (fuld disk, låst database) må ikke stoppe opstarten: backfill er en optimering, ikke en forudsætning.
        try:
            if self._conn.execute("SELECT 1 FROM alarm_events WHERE search IS NULL LIMIT 1").fetchone() is not None:
                self._conn.execute("UPDATE alarm_events SET search = pylower(tag || char(10) || plc || char(10) || message) "
                                   "WHERE search IS NULL")
        except sqlite3.OperationalError as exc:
            log.warning("Søgekolonnen i alarmhistorikken kunne ikke udfyldes (%s) — prøves igen ved næste start; søgningen virker", exc)
        # NY-12: spærringer for PLC'er, der ikke findes (fx efter en gendannelse af en anden database): ryddes
        self._conn.execute("DELETE FROM remote_lock WHERE scope != '*' AND scope NOT IN (SELECT key FROM plcs)")
        self._conn.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (str(SCHEMA_VERSION),))

    def close(self) -> None:
        with self._lock:   # låsrækkefølge: `_lock` før `_rlock` (som i TrendDatabase); `_query_ro` tager kun `_rlock`
            with self._rlock:
                self._rclosed = True
                if self._rconn is not None:
                    self._rconn.close()
                    self._rconn = None
            self._conn.close()


    # ---------------------------------------------------------------- hjælp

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

    # ------------------------------------------------- transaktion og katalog (PERF-1)

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Alle skrivninger i blokken i ÉN transaktion (`BEGIN IMMEDIATE` … `COMMIT`; ved en undtagelse `ROLLBACK`). Holder
        skrivelåsen hele vejen, så ingen anden tråd ser en halv tilstand; metoderne på `Database` kan kaldes frit inde i
        blokken (RLock). Indlejret brug går ind i den yderste transaktion. Kalderen skal selv bringe tilstanden i hukommelsen
        i takt med databasen, hvis en undtagelse ruller skrivningerne tilbage."""
        with self._lock:
            if self._tx_depth:
                self._tx_depth += 1
                try:
                    yield
                finally:
                    self._tx_depth -= 1
                return
            self._conn.execute("BEGIN IMMEDIATE")
            self._tx_depth = 1
            try:
                yield
                self._conn.execute("COMMIT")
            except BaseException:
                self._invalidate()
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise
            finally:
                self._tx_depth = 0
                self._sp.clear()

    # --- skrivninger med egen transaktion: BEGIN IMMEDIATE udenfor `transaction()`, SAVEPOINT indeni (R3)

    def in_transaction(self) -> bool:
        """Står forbindelsen i en åben transaktion? Falsk midt i `transaction()` betyder, at SQLite selv har rullet den tilbage."""
        return self._conn.in_transaction

    def _lost(self) -> bool:
        return self._tx_depth > 0 and not self._conn.in_transaction

    def _lose(self, why: BaseException | None = None) -> TransactionLost:
        """Den yderste transaktion er væk: glem savepoints, ugyldiggør kataloget og giv den fejl, kalderen skal kaste."""
        self._sp.clear()
        self._invalidate()
        err = TransactionLost("Databasen rullede transaktionen tilbage (fx fuld disk eller I/O-fejl) — skrivningerne i den er tabt")
        err.__cause__ = why
        return err

    def _sp_push(self) -> None:
        if self._lost():     # ellers ville SAVEPOINT starte en ny transaktion, og de følgende RELEASE gemme den straks (autocommit)
            raise self._lose()
        name = f"sp{len(self._sp)}"
        self._conn.execute(f"SAVEPOINT {name}")
        self._sp.append(name)

    def _sp_release(self) -> None:
        self._conn.execute(f"RELEASE {self._sp[-1]}")
        self._sp.pop()

    def _sp_rollback(self) -> None:
        """Rul tilbage til (og frigiv) det yderste åbne savepoint. Kataloget ugyldiggøres: en rullet skrivning kan være læst."""
        name = self._sp[-1]
        self._invalidate()
        try:
            self._conn.execute(f"ROLLBACK TO {name}")
            self._conn.execute(f"RELEASE {name}")
        finally:
            self._sp.pop()

    def _begin(self, cur: sqlite3.Cursor) -> None:
        """Start en skrivning: `BEGIN IMMEDIATE`, eller — hvis tråden allerede er i `transaction()` — et SAVEPOINT (så
        metoden kan kaldes indeni uden at ødelægge den yderste transaktion). Parres med `_commit`/`_rollback`."""
        if self._nested():
            self._sp_push()
        else:
            cur.execute("BEGIN IMMEDIATE")

    def _commit(self, cur: sqlite3.Cursor) -> None:
        if self._nested():
            self._sp_release()
        else:
            cur.execute("COMMIT")

    def _rollback(self, cur: sqlite3.Cursor) -> None:
        if self._nested():
            if self._lost():
                raise self._lose()
            if self._sp:
                self._sp_rollback()
        else:
            self._invalidate()
            cur.execute("ROLLBACK")

    def _tx_open(self) -> bool:
        """Er en `_begin` fra denne tråd endnu ikke afsluttet?"""
        return bool(self._sp) if self._nested() else self._conn.in_transaction

    def _nested(self) -> bool:
        """Er tråden inde i `transaction()` eller `savepoint()`? Så er en skrivning et SAVEPOINT, ikke en ny transaktion."""
        return self._tx_depth > 0 or bool(self._sp)

    @contextmanager
    def savepoint(self) -> Iterator[None]:
        """Skrivningerne i blokken kan rulles tilbage hver for sig (SAVEPOINT) uden at røre resten af den omgivende
        `transaction()` (kun inde i en sådan; ellers RuntimeError): ved en undtagelse rulles blokkens skrivninger tilbage, og
        undtagelsen kastes videre (fejler selve tilbagerulningen, logges den, og den oprindelige fejl kastes). Har SQLite selv
        rullet hele transaktionen tilbage, kastes `TransactionLost` — og intet skrives før kalderen er begyndt forfra."""
        with self._lock:
            if not self._tx_depth:
                raise RuntimeError("savepoint() kan kun bruges inde i transaction()")
            self._sp_push()
            try:
                yield
            except BaseException as exc:
                if self._lost():
                    raise self._lose(exc) from exc
                try:
                    self._sp_rollback()
                except Exception:
                    log.exception("Tilbagerulning af savepoint fejlede — den oprindelige fejl kastes videre")
                raise
            else:
                if self._lost():
                    raise self._lose()
                self._sp_release()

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

    # ----------------------------------------------------------------- PLC'er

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

    # ---------------------------------------------------- fjern PLC (v3.34.0, services/plc_removal.py)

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

    # ------------------------------------------------------------------- tags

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

    # -------------------------------------------------------------- tegninger

    # ------------------------------------------------------------- interne nøgler (opgraderinger, rapporter)

    def get_meta(self, key: str) -> str | None:
        rows = self._query("SELECT value FROM meta WHERE key = ?", (key,))
        return rows[0]["value"] if rows else None

    def set_meta(self, key: str, value: str | None) -> None:
        """Sæt (eller fjern med None/tom tekst) en intern nøgle i meta — ikke en brugerindstilling."""
        with self._lock:
            if not value:
                self._conn.execute("DELETE FROM meta WHERE key = ?", (key,))
            else:
                self._conn.execute("INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                                   (key, value))
            if not self._nested():   # (inde i transaction()/savepoint() er det den yderste, der gemmer)
                self._conn.commit()

    # ------------------------------------------------------------- indstillinger

    def get_setting(self, key: str) -> str | None:
        rows = self._query("SELECT value FROM meta WHERE key = ?", (f"setting.{key}",))
        return rows[0]["value"] if rows else None

    def set_setting(self, key: str, value: str | None) -> None:
        """Sæt (eller fjern med None) én indstilling — én række, så samtidige ændringer af andre nøgler ikke røres."""
        with self._lock:
            if value is None:
                self._conn.execute("DELETE FROM meta WHERE key = ?", (f"setting.{key}",))
            else:
                self._conn.execute("INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                                   (f"setting.{key}", value))
            if not self._nested():   # (inde i transaction()/savepoint() er det den yderste, der gemmer)
                self._conn.commit()

    # ------------------------------------------------------- gemte trend-visninger (v1.16.0)

    @staticmethod
    def _trendview_key(name: str) -> str:
        return f"trendview.{name.strip().casefold()}"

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

    # ------------------------------------------------------- egne symboler i biblioteket (v3.28.0)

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

    def list_trend_views(self) -> list[dict[str, Any]]:
        out = []
        for r in self._query("SELECT value FROM meta WHERE key >= ? AND key < ?", prefix_range(META_TRENDVIEW)):
            try:
                out.append(json.loads(r["value"]))
            except ValueError:
                continue   # beskadiget række — springes over
        return sorted(out, key=lambda v: str(v.get("name", "")).casefold())

    def set_trend_view(self, name: str, view: dict[str, Any] | None) -> bool:
        """Gem (view) eller slet (None) én visning. → om der var noget at slette (ved gem altid True)."""
        key = self._trendview_key(name)
        if view is None:
            had = self.get_setting(key) is not None
            self.set_setting(key, None)
            return had
        self.set_setting(key, json.dumps(view, ensure_ascii=False))
        return True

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

    # -------------------------------------------------------------- bindinger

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

    # ------------------------------------------------------------ symbolgrupper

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

    # ------------------------------------------------------------ symbolstandard

    def get_symbol_config(self, drawing_id: str, element: str) -> dict[str, Any] | None:
        rows = self._query("SELECT config, updated_at, updated_by FROM symbol_config WHERE drawing_id = ? AND element = ?",
                           (drawing_id, element))
        if not rows:
            return None
        return {**rows[0], "config": json.loads(rows[0]["config"])}

    # ----------------------------------------------------------------- simulatorens scenarier (v6.5.0)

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

    # ----------------------------------------------------------------- forbindelsesgrupper (v6.1.0)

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

    # ----------------------------------------------------------------- signalveje (fjernet v6.0.0-b0395)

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

    def list_symbol_configs(self, drawing_id: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT drawing_id, element, config, updated_at, updated_by FROM symbol_config"
        rows = (self._query(sql + " WHERE drawing_id = ? ORDER BY element", (drawing_id,)) if drawing_id is not None
                else self._query(sql + " ORDER BY drawing_id, element"))
        for r in rows:
            r["config"] = json.loads(r["config"])
        return rows

    def set_symbol_config(self, drawing_id: str, element: str, config: dict[str, Any], username: str) -> None:
        self._execute("INSERT INTO symbol_config(drawing_id, element, config, updated_at, updated_by) VALUES (?,?,?,?,?) "
                      "ON CONFLICT(drawing_id, element) DO UPDATE SET config = excluded.config, "
                      "updated_at = excluded.updated_at, updated_by = excluded.updated_by",
                      (drawing_id, element, json.dumps(config, ensure_ascii=False), time.time(), username))

    def delete_symbol_config(self, drawing_id: str, element: str) -> bool:
        with self._lock:
            cur = self._conn.cursor()
            self._begin(cur)
            try:
                n = cur.execute("DELETE FROM symbol_config WHERE drawing_id = ? AND element = ?",
                                (drawing_id, element)).rowcount
                cur.execute("DELETE FROM symbol_pins WHERE drawing_id = ? AND element = ?", (drawing_id, element))
                cur.execute("DELETE FROM symbol_state WHERE drawing_id = ? AND element = ?", (drawing_id, element))
                self._commit(cur)
            except Exception:
                self._rollback(cur)
                raise
        return n > 0

    def get_symbol_pin_hash(self, drawing_id: str, element: str) -> str | None:
        rows = self._query("SELECT pin_hash FROM symbol_pins WHERE drawing_id = ? AND element = ?", (drawing_id, element))
        return rows[0]["pin_hash"] if rows else None

    def set_symbol_pin_hash(self, drawing_id: str, element: str, pin_hash: str, username: str) -> None:
        self._execute("INSERT INTO symbol_pins(drawing_id, element, pin_hash, set_by, set_at) VALUES (?,?,?,?,?) "
                      "ON CONFLICT(drawing_id, element) DO UPDATE SET pin_hash = excluded.pin_hash, "
                      "set_by = excluded.set_by, set_at = excluded.set_at",
                      (drawing_id, element, pin_hash, username, time.time()))

    def delete_symbol_pin(self, drawing_id: str, element: str) -> bool:
        return self._execute("DELETE FROM symbol_pins WHERE drawing_id = ? AND element = ?", (drawing_id, element)) > 0

    def symbol_pin_keys(self) -> set[tuple[str, str]]:
        return {(r["drawing_id"], r["element"]) for r in self._query("SELECT drawing_id, element FROM symbol_pins")}

    def get_symbol_state(self, drawing_id: str, element: str) -> dict[str, Any] | None:
        rows = self._query("SELECT chosen, chosen_at, chosen_by FROM symbol_state WHERE drawing_id = ? AND element = ?",
                           (drawing_id, element))
        return rows[0] if rows else None

    def list_symbol_states(self) -> list[dict[str, Any]]:
        return self._query("SELECT drawing_id, element, chosen, chosen_at, chosen_by FROM symbol_state")

    def set_symbol_state(self, drawing_id: str, element: str, chosen: int | None, chosen_at: float, chosen_by: str) -> None:
        self._execute("INSERT INTO symbol_state(drawing_id, element, chosen, chosen_at, chosen_by) VALUES (?,?,?,?,?) "
                      "ON CONFLICT(drawing_id, element) DO UPDATE SET chosen = excluded.chosen, "
                      "chosen_at = excluded.chosen_at, chosen_by = excluded.chosen_by",
                      (drawing_id, element, chosen, chosen_at, chosen_by))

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

    # ------------------------------------------------------------- API-nøgler (integrationer)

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

    # ------------------------------------------------------------- brugere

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

    # ------------------------------------------------------------- alarmer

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

    # -- eskalering af notifikationer (NY-4): idempotens pr. (alarm-forekomst = key + raised_at, trin). status: sent (reserveret/sendt),
    #    failed (afsendelsen mislykkedes — må prøves igen), skipped (sprunget over, fordi et højere trin forfaldt samtidig).

    def claim_escalation(self, key: str, raised_at: float, step: int, sent_at: float, batch: str, targets: str) -> bool:
        """Reserver (forekomst, trin). True kun første gang — en genstart eller et dobbelt tick sender aldrig trinnet igen."""
        return self._execute("INSERT OR IGNORE INTO alarm_escalations(key, raised_at, step, sent_at, batch, targets) VALUES (?,?,?,?,?,?)",
                             (key, raised_at, step, sent_at, batch, targets)) > 0

    def claim_escalation_retry(self, key: str, raised_at: float, step: int, now: float, batch: str, targets: str,
                               max_attempts: int, min_gap_s: float) -> bool:
        """Tag et mislykket trin igen: kun hvis det har færre end `max_attempts` forsøg og forrige forsøg er mindst `min_gap_s` gammelt."""
        return self._execute(
            "UPDATE alarm_escalations SET status = 'sent', attempts = attempts + 1, sent_at = ?, batch = ?, targets = ? "
            "WHERE key = ? AND raised_at = ? AND step = ? AND status = 'failed' AND attempts < ? AND sent_at <= ?",
            (now, batch, targets, key, raised_at, step, max_attempts, now - min_gap_s)) > 0

    def escalation_done(self, key: str, raised_at: float, step: int) -> list[str]:
        """Kanalerne (webhook/email), trinnet allerede er leveret til — et genforsøg sender kun til de øvrige."""
        rows = self._query("SELECT done FROM alarm_escalations WHERE key = ? AND raised_at = ? AND step = ?", (key, raised_at, step))
        return list(json.loads(rows[0]["done"] or "[]")) if rows else []

    def add_escalation_done(self, key: str, raised_at: float, step: int, channel: str) -> int:
        """Registrér straks, at en kanal har leveret trinnet (uden statusskift) — så en annullering eller et nedbrud midt i afsendelsen
        ikke får kanalen til at sende den igen ved genforsøget."""
        merged = sorted(set(self.escalation_done(key, raised_at, step)) | {channel})
        return self._execute("UPDATE alarm_escalations SET done = ? WHERE key = ? AND raised_at = ? AND step = ? AND status = 'sent'",
                             (json.dumps(merged), key, raised_at, step))

    def finish_escalation(self, key: str, raised_at: float, step: int, done: list[str], status: str) -> int:
        """Afsendelsens udfald: `done` lægges til de leverede kanaler; status sent (alle igennem), failed (mangler, prøves igen) eller
        skipped (alarmen var ikke længere ukvitteret). Rører kun en række, der er reserveret til afsendelse (status sent)."""
        merged = sorted(set(self.escalation_done(key, raised_at, step)) | set(done))
        return self._execute("UPDATE alarm_escalations SET status = ?, done = ? WHERE key = ? AND raised_at = ? AND step = ? AND status = 'sent'",
                             (status, json.dumps(merged), key, raised_at, step))

    def skip_escalation(self, key: str, raised_at: float, step: int, now: float) -> None:
        """Reserver et lavere trin uden afsendelse (et højere trin blev sendt i stedet). Et mislykket trin sættes til sprunget over."""
        self._execute("INSERT INTO alarm_escalations(key, raised_at, step, sent_at, status) VALUES (?,?,?,?, 'skipped') "
                      "ON CONFLICT(key, raised_at, step) DO UPDATE SET status = 'skipped' WHERE status = 'failed'",
                      (key, raised_at, step, now))

    def list_escalations(self) -> list[dict[str, Any]]:
        return self._query("SELECT * FROM alarm_escalations ORDER BY sent_at")

    def record_escalation_send(self, ts: float, batch: str) -> None:
        """Én udsendt eskaleringsbesked i sendelogget, som loftet pr. time tælles på (uafhængigt af alarmernes rækker)."""
        self._execute("INSERT INTO escalation_sends(ts, batch) VALUES (?, ?)", (ts, batch))

    def count_escalation_sends(self, since: float) -> int:
        rows = self._query("SELECT COUNT(*) AS n FROM escalation_sends WHERE ts >= ?", (since,))
        return int(rows[0]["n"]) if rows else 0

    def prune_escalation_sends(self, before: float) -> int:
        return self._execute("DELETE FROM escalation_sends WHERE ts < ?", (before,))

    def mark_escalation_cleared(self, key: str, raised_at: float, info: str) -> int:
        """Alarmen er ophørt: de sendte trin venter på en "ophørt"-besked (cleared 1). `info`: alarmens tekst som JSON."""
        return self._execute("UPDATE alarm_escalations SET cleared = 1, info = ? WHERE key = ? AND raised_at = ? AND cleared = 0",
                             (info, key, raised_at))

    def claim_escalation_clear(self, key: str, raised_at: float) -> bool:
        return self._execute("UPDATE alarm_escalations SET cleared = 2 WHERE key = ? AND raised_at = ? AND cleared = 1", (key, raised_at)) > 0

    def delete_escalations(self, key: str, raised_at: float) -> int:
        return self._execute("DELETE FROM alarm_escalations WHERE key = ? AND raised_at = ?", (key, raised_at))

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

    # ------------------------------------------------- adgang pr. tegning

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

    # ------------------------------------------------------------ sessioner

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

    # ------------------------------------------------------------------ audit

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

    # ------------------------------------------------------- backup/restore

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

    # -------------------------------------------------------------- ugeprogrammer

    def _schedule_row(self, r: dict[str, Any]) -> dict[str, Any]:
        return {**r, "enabled": bool(r["enabled"]), "entries": json.loads(r["entries"]),
                "exceptions": json.loads(r["exceptions"])}

    def list_schedules(self) -> list[dict[str, Any]]:
        return [self._schedule_row(r) for r in self._query("SELECT * FROM schedules ORDER BY name")]

    def get_schedule(self, sid: int) -> dict[str, Any] | None:
        rows = self._query("SELECT * FROM schedules WHERE id = ?", (sid,))
        return self._schedule_row(rows[0]) if rows else None

    def get_schedule_by_name(self, name: str) -> dict[str, Any] | None:
        rows = self._query("SELECT * FROM schedules WHERE name = ?", (name,))
        return self._schedule_row(rows[0]) if rows else None

    def insert_schedule(self, s: dict[str, Any]) -> int:
        now = time.time()
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO schedules(name, tag, enabled, default_value, entries, exceptions, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (s["name"], s["tag"], int(s["enabled"]), s["default_value"], json.dumps(s["entries"]),
                 json.dumps(s["exceptions"]), now, now))
            if not self._nested():   # (inde i transaction()/savepoint() er det den yderste, der gemmer)
                self._conn.commit()
            return int(cur.lastrowid)

    def update_schedule(self, sid: int, s: dict[str, Any]) -> None:
        self._execute("UPDATE schedules SET name = ?, tag = ?, enabled = ?, default_value = ?, entries = ?, "
                      "exceptions = ?, updated_at = ? WHERE id = ?",
                      (s["name"], s["tag"], int(s["enabled"]), s["default_value"], json.dumps(s["entries"]),
                       json.dumps(s["exceptions"]), time.time(), sid))

    def delete_schedule(self, sid: int) -> bool:
        self._execute("DELETE FROM schedule_state WHERE schedule_id = ?", (sid,))
        return self._execute("DELETE FROM schedules WHERE id = ?", (sid,)) > 0

    # --- ugeprogrammets anvendte tilstand (GEN-2): overlever en SCADA-genstart, så den ikke skriver blindt ved start
    def list_schedule_states(self) -> dict[int, dict[str, Any]]:
        return {r["schedule_id"]: r for r in self._query("SELECT * FROM schedule_state")}

    def set_schedule_state(self, sid: int, target: float, last_seen: float | None) -> None:
        self._execute(
            "INSERT INTO schedule_state(schedule_id, target, last_seen, updated_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(schedule_id) DO UPDATE SET target = excluded.target, last_seen = excluded.last_seen, "
            "updated_at = excluded.updated_at", (sid, target, last_seen, time.time()))

    def delete_schedule_state(self, sid: int) -> None:
        self._execute("DELETE FROM schedule_state WHERE schedule_id = ?", (sid,))

    # --- igangværende puls og "ikke nulstillet" (GEN-1): hvileværdien skrives igen efter en genstart midt i en puls
    # ------------------------------------------------- lokal/fjern-spærring (NY-12, services/write_guard.py)

    def list_remote_locks(self) -> list[dict[str, Any]]:
        return self._query("SELECT * FROM remote_lock ORDER BY scope")

    def set_remote_lock_manual(self, scope: str, locked: bool, reason: str, set_by: str, set_at: float) -> None:
        """Sæt/hæv den manuelle spærring for `scope` (PLC-nøgle eller '*') — rører kun de manuelle felter (ingen read-modify-write)."""
        self._execute(
            "INSERT INTO remote_lock(scope, manual, reason, set_by, set_at) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(scope) DO UPDATE SET manual = excluded.manual, reason = excluded.reason, set_by = excluded.set_by, "
            "set_at = excluded.set_at", (scope, 1 if locked else 0, reason, set_by, set_at))

    def set_remote_lock_signal(self, scope: str, tag: str | None, set_by: str, set_at: float) -> None:
        """Vælg (eller fjern med None) PLC'ens lokal-signal-tag — rører kun signalfelterne."""
        self._execute(
            "INSERT INTO remote_lock(scope, local_tag, local_by, local_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(scope) DO UPDATE SET local_tag = excluded.local_tag, local_by = excluded.local_by, "
            "local_at = excluded.local_at", (scope, tag, set_by, set_at))

    def remote_lock_signal_users(self, tag: str) -> list[str]:
        """PLC'er, der bruger tagget som lokal-signal."""
        return [r["scope"] for r in self._query("SELECT scope FROM remote_lock WHERE local_tag = ? ORDER BY scope", (tag,))]

    def remote_lock_signal_tags(self) -> set[str]:
        return {r["local_tag"] for r in self._query("SELECT local_tag FROM remote_lock WHERE local_tag IS NOT NULL")}

    def list_pulse_pending(self) -> list[dict[str, Any]]:
        return self._query("SELECT * FROM pulse_pending ORDER BY started_at")

    def set_pulse_pending(self, tag: str, plc: str, source: str, rest: str, started_at: float, session: str) -> None:
        # En eksisterende post beholder sin session: en post fra før en genstart forbliver genopretningens ansvar, også efter
        # en ny puls i denne proces (den nye pulses hvileværdi er den samme, og kilden opdateres)
        self._execute("INSERT INTO pulse_pending(tag, plc, source, rest, started_at, session, stuck) VALUES (?, ?, ?, ?, ?, ?, NULL) "
                      "ON CONFLICT(tag) DO UPDATE SET "
                      # kilde og hvileværdi fra før genstarten bevares, til genopretningen har afgjort den gamle post
                      "source = CASE WHEN session = excluded.session THEN excluded.source ELSE source END, "
                      "rest = CASE WHEN session = excluded.session THEN excluded.rest ELSE rest END",
                      (tag, plc, source, rest, started_at, session))

    def adopt_pulse_pending(self, tag: str, session: str, stuck: str) -> None:
        """Genopretning opgivet: posten overtages af denne proces (prøves ikke igen før næste genstart), alarmen står."""
        self._execute("UPDATE pulse_pending SET session = ?, stuck = ? WHERE tag = ?", (session, stuck, tag))

    def set_pulse_stuck(self, tag: str, message: str) -> None:
        self._execute("UPDATE pulse_pending SET stuck = ? WHERE tag = ?", (message, tag))

    def delete_pulse_pending(self, tag: str) -> None:
        self._execute("DELETE FROM pulse_pending WHERE tag = ?", (tag,))

    def list_energy_tags(self) -> list[dict[str, Any]]:
        return self._query("SELECT * FROM tags WHERE energy IS NOT NULL ORDER BY name")

    def list_trend_tags(self) -> list[dict[str, Any]]:
        return self._query("SELECT * FROM tags WHERE trend = 1 ORDER BY name")

    def list_all_bindings(self) -> list[dict[str, Any]]:
        rows = self._query("SELECT drawing_id, element, position, tag, anim, params FROM bindings "
                           "ORDER BY drawing_id, element, position")
        for r in rows:
            r["params"] = json.loads(r["params"])
        return rows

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

    def _update(self, table: str, pk: str, key: str, changes: dict[str, Any], allowed: tuple[str, ...]) -> bool:
        fields = [f for f in changes if f in allowed]
        if not fields:
            return self._query(f"SELECT 1 FROM {table} WHERE {pk} = ?", (key,)) != []
        sets = ", ".join(f'"{f}" = ?' for f in fields)
        args = (*(_db(f, changes[f]) for f in fields), time.time(), key)
        return self._execute(f'UPDATE {table} SET {sets}, updated_at = ? WHERE {pk} = ?', args) > 0


def _active_admins(cur: sqlite3.Cursor) -> int:
    return int(cur.execute("SELECT COUNT(*) FROM users WHERE role = 'admin' AND disabled = 0").fetchone()[0])


def _db(field: str, value: Any) -> Any:
    if field in _BOOL_FIELDS and value is not None:
        return 1 if value else 0
    return value


def _row(row: sqlite3.Row) -> dict[str, Any]:
    out = dict(row)
    for f in _BOOL_FIELDS & out.keys():
        out[f] = bool(out[f])
    return out
