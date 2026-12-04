"""Fælles konstanter, undtagelser og hjælpefunktioner for `Database` (db.py og db_*.py). Ingen afhængighed af andre db_*-moduler."""

from __future__ import annotations

import logging
import re
import sqlite3
from typing import Any, Mapping, NamedTuple



log = logging.getLogger("app.storage.db")   # samme logger som før opdelingen (db.py: __name__)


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

def _db(field: str, value: Any) -> Any:
    if field in _BOOL_FIELDS and value is not None:
        return 1 if value else 0
    return value


def _row(row: sqlite3.Row) -> dict[str, Any]:
    out = dict(row)
    for f in _BOOL_FIELDS & out.keys():
        out[f] = bool(out[f])
    return out
