-- Skema som schema_version 23 (genereret fra den historiske db.py; ingen data). Bruges af test_qa3_migration.py.
CREATE TABLE alarm_events (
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
    message   TEXT NOT NULL DEFAULT ''
);
CREATE TABLE alarm_shelf (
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
CREATE TABLE alarm_state (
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
CREATE TABLE api_keys (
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
CREATE TABLE audit (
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
CREATE TABLE bindings (
    drawing_id  TEXT NOT NULL REFERENCES drawings(id) ON DELETE CASCADE,
    element     TEXT NOT NULL,
    position    INTEGER NOT NULL,
    tag         TEXT NOT NULL,
    anim        TEXT NOT NULL,
    params      TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (drawing_id, element, position)
);
CREATE TABLE connection_groups (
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
CREATE TABLE drawing_versions (
    drawing_id  TEXT NOT NULL REFERENCES drawings(id) ON DELETE CASCADE,
    version     INTEGER NOT NULL,
    comment     TEXT NOT NULL DEFAULT '',
    size        INTEGER NOT NULL,
    width       REAL,
    height      REAL,
    created_at  REAL NOT NULL,
    PRIMARY KEY (drawing_id, version)
);
CREATE TABLE drawings (
    id             TEXT PRIMARY KEY,
    name           TEXT NOT NULL,
    active_version INTEGER NOT NULL,
    created_at     REAL NOT NULL,
    updated_at     REAL NOT NULL,
    disabled       INTEGER NOT NULL DEFAULT 0,
    parent_id      TEXT
);
CREATE TABLE library_symbols (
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
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE plcs (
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
CREATE TABLE pulse_pending (
    tag         TEXT PRIMARY KEY,
    plc         TEXT NOT NULL,
    source      TEXT NOT NULL,
    rest        TEXT NOT NULL,
    started_at  REAL NOT NULL,
    session     TEXT NOT NULL,
    stuck       TEXT
);
CREATE TABLE schedule_state (
    schedule_id INTEGER PRIMARY KEY REFERENCES schedules(id) ON DELETE CASCADE,
    target      REAL NOT NULL,
    last_seen   REAL,
    updated_at  REAL NOT NULL
);
CREATE TABLE schedules (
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
CREATE TABLE sessions (
    token_hash  TEXT PRIMARY KEY,
    username    TEXT NOT NULL REFERENCES users(username) ON DELETE CASCADE,
    created_at  REAL NOT NULL,
    expires_at  REAL NOT NULL,
    ip          TEXT NOT NULL DEFAULT ''
);
CREATE TABLE signal_paths (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    drawing_id  TEXT NOT NULL REFERENCES drawings(id) ON DELETE CASCADE,
    name        TEXT NOT NULL,
    data        TEXT NOT NULL,
    updated_at  REAL NOT NULL,
    updated_by  TEXT NOT NULL,
    UNIQUE (drawing_id, name)
);
CREATE TABLE sim_scenarios (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    drawing_id  TEXT NOT NULL REFERENCES drawings(id) ON DELETE CASCADE,
    name        TEXT NOT NULL COLLATE NOCASE,   -- unikt uden hensyn til store/små bogstaver (som backuppens kontrol)
    vals        TEXT NOT NULL,
    positions   TEXT NOT NULL,
    updated_at  REAL NOT NULL,
    updated_by  TEXT NOT NULL,
    UNIQUE (drawing_id, name)
);
CREATE TABLE symbol_config (
    drawing_id  TEXT NOT NULL REFERENCES drawings(id) ON DELETE CASCADE,
    element     TEXT NOT NULL,
    config      TEXT NOT NULL,
    updated_at  REAL NOT NULL,
    updated_by  TEXT NOT NULL,
    PRIMARY KEY (drawing_id, element)
);
CREATE TABLE symbol_group_anims (
    group_id    INTEGER NOT NULL REFERENCES symbol_groups(id) ON DELETE CASCADE,
    element     TEXT NOT NULL,
    anims       TEXT NOT NULL,
    updated_at  REAL NOT NULL,
    updated_by  TEXT NOT NULL,
    PRIMARY KEY (group_id, element)
);
CREATE TABLE symbol_group_members (
    group_id    INTEGER NOT NULL REFERENCES symbol_groups(id) ON DELETE CASCADE,
    element     TEXT NOT NULL,
    sort        INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (group_id, element)
);
CREATE TABLE symbol_groups (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    drawing_id  TEXT NOT NULL REFERENCES drawings(id) ON DELETE CASCADE,
    name        TEXT NOT NULL,
    kind        TEXT NOT NULL,
    sort        INTEGER NOT NULL DEFAULT 0,
    updated_at  REAL NOT NULL,
    updated_by  TEXT NOT NULL,
    UNIQUE (drawing_id, name)
);
CREATE TABLE symbol_meta (
    drawing_id  TEXT NOT NULL REFERENCES drawings(id) ON DELETE CASCADE,
    element     TEXT NOT NULL,
    description TEXT NOT NULL,
    PRIMARY KEY (drawing_id, element)
);
CREATE TABLE symbol_pins (
    drawing_id  TEXT NOT NULL REFERENCES drawings(id) ON DELETE CASCADE,
    element     TEXT NOT NULL,
    pin_hash    TEXT NOT NULL,
    set_by      TEXT NOT NULL,
    set_at      REAL NOT NULL,
    PRIMARY KEY (drawing_id, element)
);
CREATE TABLE symbol_state (
    drawing_id  TEXT NOT NULL REFERENCES drawings(id) ON DELETE CASCADE,
    element     TEXT NOT NULL,
    chosen      INTEGER,
    chosen_at   REAL NOT NULL,
    chosen_by   TEXT NOT NULL,
    PRIMARY KEY (drawing_id, element)
);
CREATE TABLE tags (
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
, alarm_hh REAL, alarm_h REAL, alarm_l REAL, alarm_ll REAL, alarm_deadband REAL NOT NULL DEFAULT 0, alarm_delay_s REAL NOT NULL DEFAULT 0, alarm_on TEXT, alarm_consequence TEXT, alarm_action TEXT, alarm_response_min INTEGER, alarm_priority TEXT, trend INTEGER NOT NULL DEFAULT 0, trend_interval_s REAL NOT NULL DEFAULT 10, energy TEXT, energy_factor REAL NOT NULL DEFAULT 1, priority TEXT NOT NULL DEFAULT 'normal');
CREATE TABLE user_drawings (
    username    TEXT NOT NULL,
    drawing_id  TEXT NOT NULL,
    PRIMARY KEY (username, drawing_id)
);
CREATE TABLE users (
    username             TEXT PRIMARY KEY,
    password_hash        TEXT NOT NULL,
    role                 TEXT NOT NULL,
    disabled             INTEGER NOT NULL DEFAULT 0,
    must_change_password INTEGER NOT NULL DEFAULT 0,
    created_at           REAL NOT NULL,
    updated_at           REAL NOT NULL
, scoped INTEGER NOT NULL DEFAULT 0);
CREATE INDEX alarm_events_ts ON alarm_events(ts);
CREATE INDEX audit_ts ON audit(ts);
CREATE UNIQUE INDEX library_symbols_label_ci ON library_symbols(lower(label));
CREATE INDEX sessions_user ON sessions(username);
CREATE INDEX tags_plc ON tags(plc);
CREATE UNIQUE INDEX users_username_ci ON users(lower(username));
