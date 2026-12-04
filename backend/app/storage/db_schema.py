"""Skema og migrering: `SCHEMA_VERSION`, `_SCHEMA`, nedgraderingsværn (DRI-9) og `SchemaMixin._migrate`."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from .db_common import ALARM_COLUMNS, ENERGY_COLUMNS, log, PRIORITY_COLUMNS, TREND_COLUMNS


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

class SchemaMixin:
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
