"""Trend-historik i en separat SQLite-fil (holder hoveddatabase og backups små). Lag 4b.

samples: (tag_id, ts, value) — value NULL markerer et hul (ingen gyldig værdi).

Nedsampling (NY-5, additiv skemaudvidelse — `CREATE TABLE IF NOT EXISTS`, så en eksisterende database migreres ved åbning):
- `samples` = rå punkter, beholdes i `retention_days` (som før).
- `rollup_10m` = 10-minuts-rækker, `rollup_1h` = timerækker (begge kun for spand med data). Hver række har
  antal rå målinger (`n`), tid med gyldig værdi (`dur`, sekunder), min, max, TIDSVÆGTET gennemsnit og sidste værdi (`vlast`).
  Min/max gør, at en kort top ikke forsvinder, når grafen er et år bred. `vlast` bruges til tællere (energi): en tællers
  værdi i et tidsspand er dens sidste værdi (stigningen = forskel mellem spand), aldrig gennemsnittet.
- `rollup_state` = vandmærke pr. tag: alle rå punkter før `done_ts` er rullet op OG committet. Opdateres i SAMME transaktion
  som rækkerne, så en afbrydelse genoptages præcis hvor den slap, og kørslen er idempotent (INSERT … ON CONFLICT).
  Rå punkter slettes først, når de ligger før vandmærket (`purge_before(rolled_only=True)`).
- Ingen dobbeltlagring: kun data, der nærmer sig slutningen af den rå opbevaring (ældre end afskæringen + 1 døgn), rulles op;
  rå og rollup overlapper derfor højst ca. ét døgn. Læsningen bruger rå, hvor de findes.
- Rollup køres i små portioner (ét tag, op til ét døgn ad gangen, én kort skrivetransaktion), læsningen sker på læseforbindelsen,
  så optagelsen (`insert_many`) aldrig venter på en lang skrivelås — samme mønster som `purge_before`.
- Læsning (`series_ex`): rå punkter bruges hvor de findes; rollup kun for tiden FØR den ældste rå måling (dér er de rå punkter
  slettet), så korte perioder er uændrede. 10-minuts-rækker ved smalle tidsspand, timerækker ved brede (≥ 2 timer).
"""

from __future__ import annotations

import math
import sqlite3
import logging
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .. import safeio
from ..logthrottle import log_throttle

_SCHEMA = """
CREATE TABLE IF NOT EXISTS trend_tags (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS samples (
    tag_id INTEGER NOT NULL,
    ts     REAL NOT NULL,
    value  REAL,
    PRIMARY KEY (tag_id, ts)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS rollup_10m (
    tag_id INTEGER NOT NULL, ts INTEGER NOT NULL, n INTEGER NOT NULL, dur REAL NOT NULL,
    vmin REAL, vmax REAL, vavg REAL, vlast REAL,
    PRIMARY KEY (tag_id, ts)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS rollup_1h (
    tag_id INTEGER NOT NULL, ts INTEGER NOT NULL, n INTEGER NOT NULL, dur REAL NOT NULL,
    vmin REAL, vmax REAL, vavg REAL, vlast REAL,
    PRIMARY KEY (tag_id, ts)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS rollup_state (tag_id INTEGER PRIMARY KEY, done_ts REAL NOT NULL, high_ts REAL, raw_from REAL);
"""

log = logging.getLogger(__name__)

# En gemt værdi gælder til næste række, dog højst så længe (opsamleren gemmer en uændret værdi hvert 5. min) —
# derudover er der ingen data (fx tjenesten stoppet)
MAX_HOLD_S = 360.0

# Nedsampling (se modulets beskrivelse)
ROLLUP_CHUNK_S = 86400.0     # højst så meget rå tid pr. transaktion (et helt antal timer)
HOUR_STEP_S = 7200.0         # tidsspand fra og med dette bruger timerækker (ellers 10-minuts-rækker, hvis de findes)
# Valg af mellemniveau (disk mod graf-kvalitet): et 1-minuts-niveau gav ca. lige så mange rækker som de rå ved 1 måling/min
# (og ~2x bytes: 57 B/række mod ~28 B) — ingen nedsampling, kun ekstra disk. 10 minutter giver højst 144 rækker/døgn/tag uanset
# målefrekvens (10x færre end 1 måling/min). Toppe bevares via min/max pr. 10 min, og en graf med spand under 10 minutter
# kræver rå punkter (som findes i opbevaringstiden) — ældre historik vises i 10-minutters-/timeopløsning.
BUCKET_S = 600.0
ROLLUP_LAG_S = 7200.0        # opruldningens mål er højst `nu − 2 timer` (rækker i flush/genlæg når at lande, før de rulles op)
ROLLUP_ROW_BYTES = 59        # målt: ca. 59 byte pr. rollup-række (docs/PLATFORM_OG_KRAV.md) — til størrelsesoverslag
_MERGE_V = "CASE WHEN excluded.{c} IS NULL THEN {t}.{c} WHEN {t}.{c} IS NULL THEN excluded.{c} ELSE {f}(excluded.{c}, {t}.{c}) END"
# Ved konflikt (genberegning, sammenfletning) bevares toppene altid: min = MIN, max = MAX; antal og dækning = MAX; gennemsnit og
# sidste værdi følger den række, der dækker mest (>=, så en komplet genberegning med samme dækning opdaterer dem).
# n = MAX er bevidst KONSERVATIVT: efter en sammenfletning kan n være større end antallet af rå punkter, der findes lokalt (rækken kan
# komme fra en anden kopi); det giver aldrig for få, og n bruges kun som "der var målinger" — aldrig til beregning af værdier.
_ROLLUP_CONFLICT = (
    " ON CONFLICT(tag_id, ts) DO UPDATE SET n = MAX({t}.n, excluded.n), dur = MAX({t}.dur, excluded.dur), "
    "vmin = " + _MERGE_V.replace("{f}", "MIN").replace("{c}", "vmin") + ", vmax = " + _MERGE_V.replace("{f}", "MAX").replace("{c}", "vmax")
    + ", vavg = CASE WHEN excluded.dur >= {t}.dur THEN excluded.vavg ELSE {t}.vavg END, "
    "vlast = CASE WHEN excluded.dur >= {t}.dur THEN excluded.vlast ELSE {t}.vlast END")
_ROLLUP_UPSERT = "INSERT INTO {t}(tag_id, ts, n, dur, vmin, vmax, vavg, vlast) VALUES (?, ?, ?, ?, ?, ?, ?, ?)" + _ROLLUP_CONFLICT
# (en genberegning fra ufuldstændige rå punkter — fx efter sammenfletning — overskriver aldrig en fuldstændigere række)


def _numeric(col: str) -> str:
    """SQL: kolonnens værdi som REAL, hvis den er et tal — ellers NULL (en uploadet fil er upålidelig: tekst/blob må ikke ind)."""
    return f"CASE WHEN typeof({col}) IN ('integer', 'real') THEN CAST({col} AS REAL) END"


RollupRow = tuple[int, int, float, float | None, float | None, float | None, float | None]   # ts, n, dur, min, max, avg, last


def _migrate(conn: sqlite3.Connection) -> None:
    """Additive skemaændringer af en eksisterende fil (kaldes efter `_SCHEMA`)."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(rollup_state)")}
    if "raw_from" not in cols:
        conn.execute("ALTER TABLE rollup_state ADD COLUMN raw_from REAL")    # NULL = oprydningen har endnu ikke slettet rå punkter
    if "high_ts" not in cols:
        conn.execute("ALTER TABLE rollup_state ADD COLUMN high_ts REAL")
        conn.execute("UPDATE rollup_state SET high_ts = done_ts WHERE high_ts IS NULL")


def floor_hour(ts: float) -> float:
    return math.floor(ts / 3600.0) * 3600.0


def ceil_hour(ts: float) -> float:
    return math.ceil(ts / 3600.0) * 3600.0


def compute_rollup(rows: list[tuple[float, float | None]], before: tuple[float, float | None] | None, t0: float, t1: float,
                   max_hold: float = MAX_HOLD_S) -> tuple[list[RollupRow], list[RollupRow]]:
    """Rul rå punkter op til (10-minuts-rækker, timerækker) for [t0, t1). `t0`/`t1` er hele timer. `rows` er de rå punkter i
    intervallet (sorteret), `before` det sidste før `t0` (en værdi gælder højst `max_hold` s, også ind over `t0`).

    Samme regler som `TrendDatabase.series`: en værdi gælder til næste række (højst `max_hold`), gennemsnittet er tidsvægtet,
    min/max omfatter også værdien, der er holdt ind i spandet. Et 10-minuts-spand og en time får en række, så snart der er data
    (også kun en holdt værdi). Rækker er (ts, n, dur, min, max, avg, last)."""
    nb = int(round((t1 - t0) / BUCKET_S))
    if nb <= 0:
        return [], []
    wsum = [0.0] * nb
    dur = [0.0] * nb
    lo: list[float | None] = [None] * nb
    hi: list[float | None] = [None] * nb
    cnt = [0] * nb
    last: list[float | None] = [None] * nb
    seen = [False] * nb

    def mark(i: int, v: float) -> None:
        if lo[i] is None or v < lo[i]:   # type: ignore[operator]
            lo[i] = v
        if hi[i] is None or v > hi[i]:   # type: ignore[operator]
            hi[i] = v

    def hold(a: float, b: float, v: float | None) -> None:
        """Værdien `v` gælder fra a til b: fordel tiden på spandene (højst ét-to spand ad gangen: hold ≤ 6 min < 10 min)."""
        if a < t0:
            a = t0
        if b > t1:
            b = t1
        i = int((a - t0) // BUCKET_S)
        while a < b and i < nb:
            stop = min(b, t0 + (i + 1) * BUCKET_S)
            seen[i] = True
            if v is not None and stop > a:
                wsum[i] += v * (stop - a)
                dur[i] += stop - a
                mark(i, v)
                last[i] = v
            a = stop
            i += 1

    prev = before
    for ts, v in rows:
        if prev is not None:
            hold(prev[0], min(ts, prev[0] + max_hold), prev[1])
        i = int((ts - t0) // BUCKET_S)
        if 0 <= i < nb:
            cnt[i] += 1
            seen[i] = True
            if v is not None:
                mark(i, v)
                last[i] = v
        prev = (ts, v)
    if prev is not None:
        hold(prev[0], prev[0] + max_hold, prev[1])

    def avg_of(w: float, d: float, a: float | None, b: float | None) -> float | None:
        if d > 0:
            return w / d
        return None if a is None or b is None else (a + b) / 2   # kun værdier uden varighed

    buckets: list[RollupRow] = [
        (int(t0 + i * BUCKET_S), cnt[i], dur[i], lo[i], hi[i], avg_of(wsum[i], dur[i], lo[i], hi[i]), last[i])
        for i in range(nb) if seen[i]]
    hours: list[RollupRow] = []
    per = int(3600 // BUCKET_S)
    for h in range(nb // per):
        sl = range(h * per, h * per + per)
        if not any(seen[i] for i in sl):
            continue
        los = [lo[i] for i in sl if lo[i] is not None]
        his = [hi[i] for i in sl if hi[i] is not None]
        lasts = [last[i] for i in sl if last[i] is not None]
        d = sum(dur[i] for i in sl)
        mn = min(los) if los else None          # type: ignore[type-var]
        mx = max(his) if his else None          # type: ignore[type-var]
        hours.append((int(t0 + h * 3600), sum(cnt[i] for i in sl), d, mn, mx, avg_of(sum(wsum[i] for i in sl), d, mn, mx),
                      lasts[-1] if lasts else None))
    return buckets, hours


class TrendDatabase:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._lock = threading.Lock()
        # Læseforbindelse (PERF-2): series/raw/stats/samples_with_prev/newest_ts kan vare sekunder ved store intervaller og må
        # ikke holde `_lock`, så optagelsen (`insert_many`) og `ping` ikke venter. Åbnes ved første brug; egen lås.
        # Låsrækkefølge: `_lock` før `_rlock` (aldrig omvendt).
        self._rlock = threading.Lock()
        self._rconn: sqlite3.Connection | None = None
        self._rclosed = False
        self._ids: dict[str, int] = {}
        # tagets vandmærke (rollup_state.done_ts) i hukommelsen: `insert_many` sænker det, når der kommer rå punkter før det (sene,
        # genlagte eller efter et ur, der er rettet tilbage), uden en forespørgsel pr. skrivning. Ændres kun under `_lock`.
        self._wm: dict[int, float] = {}
        with self._lock:
            # SIK-11: en uploadet historik (merge_from → ATTACH) er upålidelig. Med trusted_schema=OFF kan views, triggere og
            # SQL-funktioner i dens skema ikke køre kode/funktioner på tjenestens forbindelse. Gælder også vedhæftede databaser.
            self._conn.execute("PRAGMA trusted_schema=OFF")
            # NY-5: en NY database får auto_vacuum=INCREMENTAL (kan kun sættes, før den første tabel oprettes), så sider, der
            # frigøres af sletning af rå punkter, kan returneres til filsystemet (`reclaim`). En eksisterende fil ændres ikke
            # (det kræver en fuld VACUUM) — den genbruger sine frie sider, men skrumper ikke (`scada-maint trends --shrink`).
            if self._conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0] == 0:
                self._conn.execute("PRAGMA auto_vacuum=INCREMENTAL")
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")  # skåner SD-kortet; WAL gør det sikkert nok
            self._conn.executescript(_SCHEMA)
            _migrate(self._conn)
            for row in self._conn.execute("SELECT id, name FROM trend_tags"):
                self._ids[row[1]] = row[0]
            self._load_wm()

    def _load_wm(self) -> None:
        """Genlæs vandmærkerne (kald under `_lock`)."""
        self._wm = {int(t): float(d) for t, d in self._conn.execute("SELECT tag_id, done_ts FROM rollup_state")}

    def _read(self) -> sqlite3.Connection | None:
        """Læseforbindelsen (kald under `_rlock`), åbnet ved første brug på den nuværende fil. None hvis den ikke kan åbnes
        eller databasen er lukket — kalderen bruger så hovedforbindelsen."""
        if self._rconn is None and not self._rclosed:
            try:
                self._rconn = sqlite3.connect(self.path.absolute().as_uri() + "?mode=ro", uri=True, check_same_thread=False,
                                              timeout=30)
            except (sqlite3.Error, OSError, ValueError):
                log_throttle.error("trends_db.read_conn", "Læseforbindelsen til trend-databasen kunne ikke åbnes — bruger hovedforbindelsen",
                                   exc_info=True, logger=log)
                self._rconn = None
        return self._rconn

    def _drop_read(self) -> None:
        """Luk læseforbindelsen (kald under `_rlock`); den genåbnes ved næste læsning på den aktuelle fil."""
        if self._rconn is not None:
            self._rconn.close()
            self._rconn = None

    @contextmanager
    def _session(self) -> Iterator[sqlite3.Connection]:
        """Forbindelsen til en læsning: læseforbindelsen under `_rlock` (holder ikke `_lock`, så optagelsen ikke venter) — eller
        hovedforbindelsen under `_lock`, hvis læseforbindelsen ikke kan åbnes."""
        with self._rlock:
            con = self._read()
            if con is not None:
                yield con
                return
        with self._lock:
            yield self._conn

    def ping(self) -> None:
        """`SELECT 1` (dybt helbredstjek, /api/health?deep=1). Kaster sqlite3.Error hvis databasen ikke svarer."""
        with self._lock:
            self._conn.execute("SELECT 1").fetchone()

    def relocate(self, new_path: Path) -> Path:
        """Flyt databasen til en anden fil/disk mens den kører: konsistent kopi (SQLites backup-API) under låsen, kontrol af
        kopien (quick_check + samme antal rækker), derefter skiftes forbindelsen. Den gamle fil omdøbes til `<navn>.moved`
        (og returneres), så intet slettes. Fejler noget, er den gamle database uændret i brug."""
        new_path = Path(new_path)
        if new_path.exists():
            raise FileExistsError(f"{new_path} findes allerede")
        tmp = new_path.with_name(new_path.name + ".tmp")
        for suffix in ("", "-wal", "-shm"):
            Path(str(tmp) + suffix).unlink(missing_ok=True)
        with self._lock:
            try:
                dest = sqlite3.connect(str(tmp))
                try:
                    self._conn.backup(dest)
                finally:
                    dest.close()
                check = sqlite3.connect(str(tmp))
                try:
                    if check.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                        raise OSError("Kontrol af kopien fejlede (quick_check)")
                    copied = check.execute("SELECT COUNT(*) FROM samples").fetchone()[0]
                finally:
                    check.close()
                original = self._conn.execute("SELECT COUNT(*) FROM samples").fetchone()[0]
                if copied != original:
                    raise OSError(f"Kopien har {copied} rækker, originalen {original}")
                safeio.replace(tmp, new_path)
                conn = sqlite3.connect(str(new_path), check_same_thread=False, isolation_level=None)
                conn.execute("PRAGMA trusted_schema=OFF")
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
                conn.executescript(_SCHEMA)
                _migrate(conn)
            except Exception:
                for suffix in ("", "-wal", "-shm"):
                    Path(str(tmp) + suffix).unlink(missing_ok=True)
                raise
            old, old_path = self._conn, self.path
            ids = {row[1]: row[0] for row in conn.execute("SELECT id, name FROM trend_tags")}
            wm = {int(t): float(d) for t, d in conn.execute("SELECT tag_id, done_ts FROM rollup_state")}
            with self._rlock:   # (PERF-2) læseforbindelsen følger med: den gamle lukkes (også så filen kan omdøbes på Windows)
                self._conn, self.path = conn, new_path
                self._ids = ids
                self._wm = wm
                self._drop_read()
            old.close()
        moved = old_path.with_name(old_path.name + ".moved")
        moved.unlink(missing_ok=True)
        safeio.replace(old_path, moved)
        for suffix in ("-wal", "-shm"):
            Path(str(old_path) + suffix).unlink(missing_ok=True)
        return moved

    def snapshot(self, dest: Path) -> None:
        """Konsistent kopi via SQLites backup-API på en SEPARAT forbindelse (WAL: læsning blokerer ikke
        opsamlingen). Kan køres i en baggrundstråd."""
        dest.unlink(missing_ok=True)
        src = sqlite3.connect(str(self.path), timeout=30)
        target = sqlite3.connect(str(dest))
        try:
            src.backup(target, pages=4096)
        finally:
            target.close()
            src.close()

    @staticmethod
    def check_file(path: Path) -> dict[str, int]:
        """Er filen en trend-historik? → {tags, samples}. ValueError med dansk tekst ellers."""
        try:
            con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
        except sqlite3.Error:
            raise ValueError("Filen kan ikke åbnes som database") from None
        try:
            con.execute("PRAGMA trusted_schema=OFF")     # filen er upålidelig (SIK-11)
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            if not {"trend_tags", "samples"} <= tables:
                raise ValueError("Filen er ikke en trend-historik fra HypervisionPLC SCADA")
            cols = {r[1] for r in con.execute("PRAGMA table_info(samples)")}
            if not {"tag_id", "ts", "value"} <= cols:
                raise ValueError("Filen er ikke en trend-historik fra HypervisionPLC SCADA")
            for rollup in sorted({"rollup_10m", "rollup_1h"} & tables):   # (NY-5) nyere filer har også nedsamplet historik
                if not {"tag_id", "ts", "n", "dur", "vmin", "vmax", "vavg", "vlast"} <= {r[1] for r in con.execute(f"PRAGMA table_info({rollup})")}:
                    raise ValueError("Filen er ikke en trend-historik fra HypervisionPLC SCADA")
            if con.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("Databasen i filen er beskadiget")
            return {"tags": con.execute("SELECT COUNT(*) FROM trend_tags").fetchone()[0],
                    "samples": con.execute("SELECT COUNT(*) FROM samples").fetchone()[0]}
        except sqlite3.DatabaseError:
            raise ValueError("Filen er ikke en gyldig SQLite-database") from None
        finally:
            con.close()

    def merge_from(self, src: Path) -> dict[str, int]:
        """Flet en anden trend-historik ind: tags matches på navn, og eksisterende (tag, tidspunkt) bevares —
        intet overskrives. Flettes tag for tag, så opsamlingen kun venter kort ad gangen."""
        info = self.check_file(src)
        added = 0
        with self._lock:
            self._conn.execute("ATTACH DATABASE ? AS src", (str(src),))
        try:
            with self._lock:
                names = [r[0] for r in self._conn.execute("SELECT name FROM src.trend_tags")]
            with self._lock:
                src_rollups = {r[0] for r in self._conn.execute("SELECT name FROM src.sqlite_master WHERE type = 'table'")
                               } & {"rollup_10m", "rollup_1h"}
            for name in names:
                with self._lock:
                    self._conn.execute("BEGIN")
                    try:
                        self._conn.execute("INSERT OR IGNORE INTO trend_tags(name) VALUES (?)", (name,))
                        cur = self._conn.execute(
                            "INSERT OR IGNORE INTO samples(tag_id, ts, value) "
                            f"SELECT (SELECT id FROM trend_tags WHERE name = ?), CAST(s.ts AS REAL), {_numeric('s.value')} "
                            "FROM src.samples s JOIN src.trend_tags st ON st.id = s.tag_id "
                            "WHERE st.name = ? AND typeof(s.ts) IN ('integer', 'real')",
                            (name, name))
                        added += max(0, cur.rowcount)
                        # NY-5: filens egne rollup-rækker flettes også (de ældre perioder findes ofte kun dér) …
                        # (kolonnerne tjekkes med typeof/CAST: filen er upålidelig; ved konflikt bevares toppene, se _ROLLUP_CONFLICT)
                        for table in sorted(src_rollups):
                            self._conn.execute(
                                f"INSERT INTO {table}(tag_id, ts, n, dur, vmin, vmax, vavg, vlast) "
                                f"SELECT (SELECT id FROM trend_tags WHERE name = ?), CAST(r.ts AS INTEGER), CAST(r.n AS INTEGER), "
                                f"CAST(r.dur AS REAL), {_numeric('r.vmin')}, {_numeric('r.vmax')}, {_numeric('r.vavg')}, {_numeric('r.vlast')} "
                                f"FROM src.{table} r JOIN src.trend_tags st ON st.id = r.tag_id "
                                f"WHERE st.name = ? AND typeof(r.ts) IN ('integer', 'real') AND typeof(r.n) IN ('integer', 'real') "
                                f"AND typeof(r.dur) IN ('integer', 'real')" + _ROLLUP_CONFLICT.format(t=table), (name, name))
                        # … og nye rå punkter før vandmærket rulles op igen (idempotent; en ufuldstændig genberegning
                        # overskriver aldrig en fuldstændigere række, se _ROLLUP_UPSERT)
                        oldest = self._conn.execute(
                            "SELECT MIN(CAST(s.ts AS REAL)) FROM src.samples s JOIN src.trend_tags st ON st.id = s.tag_id "
                            "WHERE st.name = ? AND typeof(s.ts) IN ('integer', 'real')",
                            (name,)).fetchone()[0]
                        if cur.rowcount > 0 and oldest is not None:
                            self._conn.execute(
                                "UPDATE rollup_state SET done_ts = MIN(done_ts, ?) WHERE tag_id = (SELECT id FROM trend_tags WHERE name = ?)",
                                (floor_hour(oldest), name))
                        self._conn.execute("COMMIT")
                    except Exception:
                        self._conn.execute("ROLLBACK")
                        raise
        finally:
            with self._lock:
                self._conn.execute("DETACH DATABASE src")
                self._ids = {row[1]: row[0] for row in self._conn.execute("SELECT id, name FROM trend_tags")}
                self._load_wm()
        return {"tags": len(names), "samples_in_file": info["samples"], "samples_added": added}

    def close(self) -> None:
        with self._lock:
            with self._rlock:
                self._rclosed = True
                self._drop_read()
            self._conn.close()

    def _id(self, name: str, create: bool) -> int | None:
        if name in self._ids:
            return self._ids[name]
        if not create:
            return None
        cur = self._conn.execute("INSERT OR IGNORE INTO trend_tags(name) VALUES (?)", (name,))
        tid = cur.lastrowid if cur.rowcount else self._conn.execute(
            "SELECT id FROM trend_tags WHERE name = ?", (name,)).fetchone()[0]
        self._ids[name] = int(tid)
        return int(tid)

    def insert_many(self, rows: list[tuple[str, float, float | None]]) -> None:
        """Én transaktion pr. batch (få, store skrivninger i stedet for mange små).

        NY-5: rå punkter FØR et tags vandmærke (sene/genlagte, eller et ur der er rettet tilbage) ville aldrig blive rullet op og
        så blive slettet af oprydningen. Derfor sænkes vandmærket i SAMME transaktion til timen for det ældste punkt, så de
        rulles op ved næste kørsel. Almindelige skrivninger (ts ≈ nu) koster intet ekstra: kun punkter ældre end `nu − 2 t`
        (opruldningens loft) eller før vandmærket i hukommelsen tjekkes — og de tjekkes mod DATABASEN, ikke kun cachen, fordi en
        anden proces (`scada-maint`) kan have flyttet vandmærket, uden at denne proces' cache ved det."""
        if not rows:
            return
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                data = [(self._id(name, True), ts, value) for name, ts, value in rows]
                self._conn.executemany("INSERT OR REPLACE INTO samples(tag_id, ts, value) VALUES (?, ?, ?)", data)
                horizon = time.time() - ROLLUP_LAG_S
                oldest: dict[int, float] = {}
                for tid, ts, _v in data:
                    if tid is not None and (ts < horizon or ts < self._wm.get(tid, -math.inf)) and ts < oldest.get(tid, math.inf):
                        oldest[tid] = ts
                synced: dict[int, float | None] = {}
                lowered = 0
                for tid, ts in oldest.items():
                    new = floor_hour(ts)
                    cur = self._conn.execute("UPDATE rollup_state SET done_ts = ? WHERE tag_id = ? AND done_ts > ?", (new, tid, new))
                    if cur.rowcount > 0:
                        synced[tid] = new
                        lowered += 1
                    else:   # vandmærket var allerede lavt nok (eller findes ikke): hold cachen i trit med databasen
                        row = self._conn.execute("SELECT done_ts FROM rollup_state WHERE tag_id = ?", (tid,)).fetchone()
                        synced[tid] = None if row is None else float(row[0])
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
            for tid, wm in synced.items():    # (først efter COMMIT: en tilbagerulning efterlader hukommelsen i trit med disken)
                if wm is None:
                    self._wm.pop(tid, None)
                else:
                    self._wm[tid] = wm
            if lowered:
                log.info("Trend: %d tag fik sene rå punkter før vandmærket — rulles op igen", lowered)

    def _rollup_segments(self, con: sqlite3.Connection, tid: int, start: float, end: float,
                         step: float) -> tuple[float, list[tuple[str, float, list[tuple[Any, ...]]]]]:
        """Hvilke rollup-rækker der dækker den del af [start, end], hvor de rå punkter er slettet (delt af `series_ex` og `history`).
        → (raw_from, [(kilde, rækkebredde, rækker)] ældste først). `raw_from` = hvorfra de rå punkter er komplette (= start, hvis
        intet er slettet). Kald på en forbindelse fra `_session`."""
        segs: list[tuple[str, float, list[tuple[Any, ...]]]] = []
        raw_from = start
        # Rå punkter er komplette fra `raw_from` (oprydningen har slettet alt ældre, efter det blev rullet op). Dækker de starten
        # (eller er intet slettet endnu), bruges kun rå — som før. Ellers bruges rollup for tiden før det højeste vandmærke og
        # rå derfra. Grænsen er ALDRIG "den ældste rå måling": et enkelt gammelt punkt (fletning, sent punkt) ville give hul.
        st = con.execute("SELECT COALESCE(high_ts, done_ts), raw_from FROM rollup_state WHERE tag_id = ?", (tid,)).fetchone()
        now_real = time.time()
        # (værdier i fremtiden stammer fra et ur, der stod forkert: "intet slettet" → kun rå; højeste vandmærke klemmes til nu)
        if st is not None and st[1] is not None and st[1] <= now_real and start < st[1] and min(st[0], now_real) > start:
            high = min(float(st[0]), now_real)
            stop = min(high, end)
            raw_from = stop
            partial_end = end < high             # perioden slutter midt i det rullede: sidste række må stikke lidt ud over `end`
            plan: list[tuple[str, float, float, float]] = []   # (tabel, bredde, fra, til)
            o10 = con.execute("SELECT ts FROM rollup_10m WHERE tag_id = ? ORDER BY ts LIMIT 1", (tid,)).fetchone()
            if step < HOUR_STEP_S and o10 is not None:
                # skel mellem timerækker og 10-minuts-rækker: hele timen over den ældste 10-minuts-række (ellers hul/overlap)
                bnd = ceil_hour(float(o10[0]))
                if start < min(bnd, stop):
                    plan.append(("rollup_1h", 3600.0, start, min(bnd, stop)))
                if max(start, bnd) < stop:
                    plan.append(("rollup_10m", BUCKET_S, max(start, bnd), stop))
            else:
                plan.append(("rollup_1h", 3600.0, start, stop))
            for table, width, a, b in plan:
                if partial_end and b == stop:
                    cond = "ts < ?"                         # sidste række i perioden: hele rækken, også hvis den når forbi `end`
                    args: tuple[Any, ...] = (tid, a, b)
                else:
                    cond = "ts + ? <= ?"                    # ellers kun rækker helt inden for [fra, til] (ingen dobbeltvægt)
                    args = (tid, a, width, b)
                got = con.execute(f"SELECT ts, dur, vavg, vmin, vmax, vlast FROM {table} "
                                  f"WHERE tag_id = ? AND ts >= ? AND {cond} ORDER BY ts", args).fetchall()
                if got:
                    segs.append((table.split("_")[1], width, got))
        return raw_from, segs

    def series(self, name: str, start: float, end: float, step: float, max_hold: float = MAX_HOLD_S,
               counter: bool = False) -> list[list[Any]]:
        """Nedsamplet serie (se `series_ex`) — kun punkterne."""
        return self.series_ex(name, start, end, step, max_hold, counter)[0]

    def series_ex(self, name: str, start: float, end: float, step: float, max_hold: float = MAX_HOLD_S,
                  counter: bool = False) -> tuple[list[list[Any]], list[str]]:
        """Nedsamplet serie: ([[t, gennemsnit, min, max], ...], kilder) — én række pr. tidsspand med data.
        Et spand med kun huller giver [t, None, None, None]. Første punkt er sidste værdi før `start`.

        Opsamleren gemmer kun ved ændring (og hvert 5. min uændret), så en værdi gælder til næste række — højst `max_hold`
        sekunder (længere uden rækker = opsamleren kørte ikke). Gennemsnittet er derfor TIDSVÆGTET (v1.21.2): en fejlmåling,
        der kun stod i 10 s, vejer ikke som en værdi, der stod i 5 minutter (før: gennemsnit pr. række → dyk på op til 18 °C).

        Kilde (NY-5): rå punkter, hvor de findes. Er den ældste rå måling yngre end `start`, er de ældre rå punkter slettet, og
        tiden før den hentes fra rollup — timerækker ved `step` ≥ 2 timer, ellers 10-minuts-rækker (timerækker hvor de ikke
        rækker tilbage). En rollup-række lægges i det tidsspand, dens midte ligger i; min/max bevares, så toppe ses stadig.
        `kilder` er de brugte, fx ["1h", "10m", "raw"] (tom liste = ingen data). `counter` (energi-tæller): et spand med rollup
        får tællerens SIDSTE værdi som kurveværdi (ikke gennemsnittet); rå spand er uændrede."""
        tid = self._ids.get(name)   # (kun opslag i _ids — ingen lås nødvendig)
        if tid is None:
            return [], []
        with self._session() as con:
            raw_from, segs = self._rollup_segments(con, tid, start, end, step)
            before = con.execute(
                "SELECT ts, value FROM samples WHERE tag_id = ? AND ts < ? ORDER BY ts DESC LIMIT 1",
                (tid, raw_from)).fetchone()
            rows = con.execute(
                "SELECT ts, value FROM samples WHERE tag_id = ? AND ts >= ? AND ts <= ? ORDER BY ts",
                (tid, raw_from, end)).fetchall()
        n = max(1, math.ceil((end - start) / step - 1e-9))
        # pr. spand: værdi·tid, tid med værdi, min, max, hul (lister frem for objekter: løkken kører over alle rækker)
        wsum = [0.0] * n
        dur = [0.0] * n
        lo: list[float | None] = [None] * n
        hi: list[float | None] = [None] * n
        gap = [False] * n
        last = n - 1
        clip = max(start, raw_from)               # de rå punkters hold regnes først fra her (før: rollup)
        rolled = [False] * n                      # spandet har rollup-bidrag (kun brugt til tællere)
        lastv: list[float | None] = [None] * n    # tællerens sidste værdi i spandet (kun `counter`)

        for _src, width, got in segs:
            half = width / 2
            for ts, d, vavg, vmin, vmax, vlast in got:
                b = int((ts + half - start) // step)
                b = 0 if b < 0 else last if b > last else b
                rolled[b] = True
                if vmin is None:
                    gap[b] = True
                else:
                    if lo[b] is None or vmin < lo[b]:   # type: ignore[operator]
                        lo[b] = vmin
                    if hi[b] is None or vmax > hi[b]:   # type: ignore[operator]
                        hi[b] = vmax
                if d > 0 and vavg is not None:
                    wsum[b] += vavg * d
                    dur[b] += d
                if counter and vlast is not None:
                    lastv[b] = vlast

        def mark(b: int, v: float | None) -> None:
            if v is None:
                gap[b] = True
            else:
                if lo[b] is None or v < lo[b]:   # type: ignore[operator]
                    lo[b] = v
                if hi[b] is None or v > hi[b]:   # type: ignore[operator]
                    hi[b] = v

        def hold(t0: float, t1: float, v: float | None) -> None:
            """Værdien `v` gælder fra t0 til t1: fordel tiden på spandene."""
            if t0 < clip:
                t0 = clip
            if t1 > end:
                t1 = end
            if t1 <= t0:
                return
            b = int((t0 - start) // step)
            if b > last:
                b = last
            edge = t1 if b == last else start + (b + 1) * step
            if t1 <= edge:   # det almindelige: hele stykket i ét spand
                if v is None:
                    gap[b] = True
                else:
                    wsum[b] += v * (t1 - t0)
                    dur[b] += t1 - t0
                return
            while t1 > t0:   # b vokser hver gang, og det sidste spand tager resten — løkken slutter altid
                stop = t1 if b >= last else min(t1, start + (b + 1) * step)
                if stop > t0:
                    mark(b, v)
                    if v is not None:
                        wsum[b] += v * (stop - t0)
                        dur[b] += stop - t0
                    t0 = stop
                b += 1

        prev = before
        if before is not None and raw_from <= start and before[0] + max_hold > start:
            mark(0, before[1])   # værdien fra før perioden gælder ind i første spand
        for ts, v in rows:
            if prev is not None:
                pt = prev[0]
                hold(pt, ts if ts < pt + max_hold else pt + max_hold, prev[1])
            b = int((ts - start) // step)
            b = b if b < last else last
            mark(b, v)   # også en værdi, der ikke nåede at stå (fx lige ved `end`)
            if counter and v is not None:
                lastv[b] = v
            prev = (ts, v)
        if prev is not None:
            hold(prev[0], min(end, prev[0] + max_hold), prev[1])

        out: list[list[Any]] = []
        if before is not None and raw_from <= start:
            out.append([start, before[1], before[1], before[1]])
        for b in range(n):
            t = min(start + (b + 0.5) * step, end)   # midt i tidsspandet
            if dur[b] > 0:
                mean = lastv[b] if counter and rolled[b] and lastv[b] is not None else wsum[b] / dur[b]
                out.append([t, mean, lo[b] if lo[b] is not None else wsum[b] / dur[b],
                            hi[b] if hi[b] is not None else wsum[b] / dur[b]])
            elif lo[b] is not None:
                mean = lastv[b] if counter and rolled[b] and lastv[b] is not None else (lo[b] + hi[b]) / 2   # type: ignore[operator]
                out.append([t, mean, lo[b], hi[b]])   # kun værdier uden varighed
            elif gap[b]:
                out.append([t, None, None, None])
        sources = [s for s, _w, _g in segs]
        if rows or (before is not None and raw_from <= start):
            sources.append("raw")
        return out, sources

    def history(self, name: str, start: float, end: float, *, fine: bool, max_rows: int) -> dict[str, Any]:
        """Historikken for rapporter (NY-6): samme kildevalg som `series_ex`, men uden nedsampling til spand, så kalderen selv kan
        regne på kalenderperioder (dage, uger, måneder i dansk tid). Rå punkter hvor de findes; før `raw_from` rollup-rækker
        (`fine`: 10-minuts-rækker hvor de findes, ellers timerækker; ikke `fine`: kun timerækker — færrest rækker, og min/max og
        tidsvægtet gennemsnit kan slås sammen uden tab).
        → {"raw_from", "before": (ts, værdi) | None, "rows": [(ts, værdi)], "rollup": [(kilde, bredde, [(ts, dur, avg, min, max, last)])],
        "truncated": bool}. `truncated`: der fandtes flere end `max_rows` rå punkter i perioden (resten er udeladt)."""
        tid = self._ids.get(name)
        if tid is None:
            return {"raw_from": start, "before": None, "rows": [], "rollup": [], "truncated": False}
        with self._session() as con:
            raw_from, segs = self._rollup_segments(con, tid, start, end, BUCKET_S if fine else HOUR_STEP_S)
            before = con.execute("SELECT ts, value FROM samples WHERE tag_id = ? AND ts < ? ORDER BY ts DESC LIMIT 1",
                                 (tid, raw_from)).fetchone()
            rows = con.execute("SELECT ts, value FROM samples WHERE tag_id = ? AND ts >= ? AND ts <= ? ORDER BY ts LIMIT ?",
                               (tid, raw_from, end, max_rows + 1)).fetchall()
        truncated = len(rows) > max_rows
        return {"raw_from": raw_from, "before": (before[0], before[1]) if before else None,
                "rows": rows[:max_rows] if truncated else rows, "rollup": segs, "truncated": truncated}

    def raw(self, names: list[str], start: float, end: float, limit: int) -> Iterator[tuple[str, float, float | None]]:
        known = self._ids
        ids = {known[n]: n for n in names if n in known}
        if not ids:
            return iter(())
        marks = ",".join("?" * len(ids))
        with self._session() as con:
            rows = con.execute(
                f"SELECT tag_id, ts, value FROM samples WHERE tag_id IN ({marks}) AND ts >= ? AND ts <= ? "
                f"ORDER BY ts LIMIT ?", (*ids, start, end, limit)).fetchall()
        return ((ids[t], ts, v) for t, ts, v in rows)

    def stats(self) -> dict[str, dict[str, Any]]:
        with self._session() as con:
            rows = con.execute(
                "SELECT t.name, COUNT(*), MIN(s.ts), MAX(s.ts) FROM samples s JOIN trend_tags t ON t.id = s.tag_id "
                "GROUP BY s.tag_id").fetchall()
        return {r[0]: {"samples": r[1], "oldest": r[2], "newest": r[3]} for r in rows}

    def newest_ts(self) -> float | None:
        """Tidspunktet for den nyeste måling (pr. tag via primærnøglen — ingen fuld scanning)."""
        newest: float | None = None
        with self._session() as con:
            ids = [r[0] for r in con.execute("SELECT id FROM trend_tags").fetchall()]
            for tid in ids:
                ts = con.execute("SELECT MAX(ts) FROM samples WHERE tag_id = ?", (tid,)).fetchone()[0]
                if ts is not None and (newest is None or ts > newest):
                    newest = float(ts)
        return newest

    def purge_before(self, cutoff: float, keep: dict[str, float] | None = None, *, rolled_only: bool = False) -> int:
        """Slet værdier ældre end `cutoff` — undtagen tags i `keep` ({navn: egen cutoff}, fx energi-tags)."""
        # Pr. tag (kodeanalyse 26.10.2026, F2): `ts < ?` alene kan ikke bruge primærnøglen (tag_id, ts) og scannede hele
        # tabellen hver time. `tag_id = ? AND ts < ?` er et kort intervalopslag, og låsen slippes mellem hvert tag, så
        # opsamlerens indsættelser ikke venter på hele oprydningen.
        # NY-5 `rolled_only`: kun rå punkter, hvis rollup er committet (ts < tagets vandmærke), slettes — et tag uden vandmærke
        # får intet slettet. Uden: som før (fx `scada-maint trends`, hvor admin selv vælger at frigøre plads).
        keep = keep or {}
        with self._lock:
            ids = list(self._conn.execute("SELECT id, name FROM trend_tags").fetchall())
        n = 0
        for tid, name in ids:
            cut = keep.get(name, cutoff)
            with self._lock:
                if rolled_only:
                    # Vandmærket læses i SAMME sætning som sletningen (ikke et øjebliksbillede): en samtidig fletning eller et sent
                    # punkt, der sænker vandmærket, kan ikke nå at miste punkter. Uden tilstand: intet (MIN med NULL = NULL).
                    # `− MAX_HOLD_S`: det sidste punkt før vandmærket er `before` til næste portion og bevares.
                    removed = self._conn.execute(
                        "DELETE FROM samples WHERE tag_id = ? AND ts < MIN(?, (SELECT done_ts FROM rollup_state WHERE tag_id = ?) - ?)",
                        (tid, cut, tid, MAX_HOLD_S)).rowcount
                    n += removed
                    # `raw_from`: rå punkter er komplette fra her (hvad der er slettet, er rullet op) — grafer bruger rå, hvor de dækker
                    # (aldrig i fremtiden: et ur, der stod langt fremme, må ikke efterlade en `raw_from`, der gør grafer tomme — og en
                    # allerede forkert værdi i fremtiden nulstilles)
                    self._conn.execute(
                        "UPDATE rollup_state SET raw_from = MAX(COALESCE(CASE WHEN raw_from > :now THEN NULL ELSE raw_from END, 0), "
                        "MIN(:cut, done_ts - :hold, :now)) WHERE tag_id = :tid",
                        {"cut": cut, "hold": MAX_HOLD_S, "now": time.time(), "tid": tid})
                else:
                    n += self._conn.execute("DELETE FROM samples WHERE tag_id = ? AND ts < ?", (tid, cut)).rowcount
                    self._conn.execute(
                        "UPDATE rollup_state SET raw_from = MAX(COALESCE(CASE WHEN raw_from > :now THEN NULL ELSE raw_from END, 0), "
                        "MIN(:cut, :now)) WHERE tag_id = :tid", {"cut": cut, "now": time.time(), "tid": tid})
        return n

    # ------------------------------------------------------------------ nedsampling (NY-5)
    def rollup(self, until: float, budget_s: float = 20.0, chunk_s: float = ROLLUP_CHUNK_S,
               max_hold: float = MAX_HOLD_S, until_by_name: dict[str, float] | None = None,
               now: float | None = None) -> dict[str, Any]:
        """Rul rå punkter op til 10-minuts- og timerækker, pr. tag fra tagets vandmærke og højst til `until` (rundet ned til hel
        time; kalderen lægger en sikkerhedsmargin på, så sene rækker i bufferen ikke går glip). Arbejdet deles i portioner (ét tag,
        højst `chunk_s` rå tid, ét kort skriveskridt) og fordeles rundt mellem tagene; stopper efter `budget_s` sekunder og tages
        op igen ved næste kald (vandmærket gemmes sammen med rækkerne). Idempotent. Må køre i en tråd.
        `until_by_name`: egen grænse for enkelte tags (fx energi-tags, hvis rå punkter opbevares længere). Målet er under alle
        omstændigheder højst `now − 2 timer` (`now` standard: uret).
        → {chunks, rows, max_tx_s (længste skrivetransaktion), lag_s (største rest), complete}."""
        deadline = time.monotonic() + budget_s
        cap = (time.time() if now is None else now) - ROLLUP_LAG_S
        until = floor_hour(min(until, cap))
        with self._lock:
            tags = [(r[0], r[1]) for r in self._conn.execute("SELECT id, name FROM trend_tags").fetchall()]
            states = {r[0]: (float(r[1]), float(r[2]) if r[2] is not None else float(r[1]))
                      for r in self._conn.execute("SELECT tag_id, done_ts, high_ts FROM rollup_state").fetchall()}
        high: dict[int, float] = {}         # tag → højeste vandmærke nogensinde (sænkes aldrig; se `series_ex`)
        todo: dict[int, list[float]] = {}   # tag → [vandmærke, mål]
        with self._session() as con:
            for tid, tname in tags:
                newest = con.execute("SELECT ts FROM samples WHERE tag_id = ? ORDER BY ts DESC LIMIT 1", (tid,)).fetchone()
                if newest is None:
                    continue
                if tid in states:
                    mark, high[tid] = states[tid]
                else:
                    oldest = con.execute("SELECT ts FROM samples WHERE tag_id = ? ORDER BY ts LIMIT 1", (tid,)).fetchone()
                    mark = floor_hour(oldest[0])
                # højst til hele timer, der rummer alle rå punkter (og den sidste værdis hold): holder tagget op med at levere,
                # er det rullet helt op, og rå punkter kan slettes efter opbevaringstiden
                target = min(floor_hour(min((until_by_name or {}).get(tname, until), cap)), ceil_hour(newest[0] + max_hold))
                if target > mark:
                    todo[tid] = [mark, target]
        stats: dict[str, Any] = {"chunks": 0, "rows": 0, "max_tx_s": 0.0, "lag_s": 0.0, "complete": True}
        while todo and time.monotonic() < deadline:
            for tid in list(todo):
                if time.monotonic() >= deadline:
                    break
                mark, target = todo[tid]
                t1 = min(mark + chunk_s, target)
                result = self._rollup_chunk(tid, mark, t1, max_hold, target)
                if result is None:        # tagget er slettet imens
                    del todo[tid]
                    continue
                stats["chunks"] += 1
                stats["rows"] += result[0]
                stats["max_tx_s"] = max(stats["max_tx_s"], result[1])
                if result[2] >= target:
                    del todo[tid]
                else:
                    todo[tid][0] = result[2]    # (normalt t1; ved sene rå punkter under portionen: det sænkede vandmærke)
        stats["complete"] = not todo
        # Resten er det, der endnu ikke er rullet op NOGENSINDE (over højeste vandmærke): at genrulle en periode, der blev sænket af en
        # fletning eller et sent punkt, er reparation og giver ingen falsk "bagud"-advarsel
        stats["lag_s"] = max((t - max(m, high.get(tid, m)) for tid, (m, t) in todo.items()), default=0.0)
        return stats

    def _rollup_chunk(self, tid: int, t0: float, t1: float, max_hold: float,
                      limit: float | None = None) -> tuple[int, float, float] | None:
        """Ét tag, [t0, t1) (hele timer): læs på læseforbindelsen, regn uden lås, skriv rækker + vandmærke i ÉN kort transaktion.
        → (skrevne rækker, transaktionens varighed i s, tagets vandmærke bagefter), eller None hvis tagget er væk.

        Læsningen sker uden lås, så der kan nå at komme rå punkter ind i portionen — fra denne proces (`insert_many`, `merge_from`)
        eller en anden (`scada-maint`) — før skrivningen. Skrivningen er derfor `BEGIN IMMEDIATE` (database-skrivelås, også mod andre
        processer) med tjek INDE i transaktionen: vandmærket er stadig t0 (betinget opdatering, rowcount-tjek), antallet af rå punkter i
        portionen er uændret, og — hvis tagget endnu ikke har et vandmærke — der findes ingen rå punkter før t0. Ellers rulles
        tilbage, og næste kørsel regner portionen om: ingen sene punkter går tabt.
        Er portionen helt tom (ingen punkter og intet hold ind i den), springes den tomme strækning over til timen for næste punkt
        (højst `limit`) i samme tilstandsskrivning — en stor fletning giver ikke tusindvis af tomme portioner."""
        with self._session() as con:
            before = con.execute("SELECT ts, value FROM samples WHERE tag_id = ? AND ts < ? ORDER BY ts DESC LIMIT 1",
                                 (tid, t0)).fetchone()
            rows = con.execute("SELECT ts, value FROM samples WHERE tag_id = ? AND ts >= ? AND ts < ? ORDER BY ts",
                               (tid, t0, t1)).fetchall()
            nxt = None
            if not rows:
                nxt = con.execute("SELECT ts FROM samples WHERE tag_id = ? AND ts >= ? ORDER BY ts LIMIT 1", (tid, t1)).fetchone()
        minutes, hours = compute_rollup(rows, before, t0, t1, max_hold)
        hi = t1
        if not rows and not minutes and not hours and limit is not None and limit > t1:
            hi = limit if nxt is None else min(limit, max(t1, floor_hour(nxt[0])))
        began = time.monotonic()
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                if self._conn.execute("SELECT 1 FROM trend_tags WHERE id = ?", (tid,)).fetchone() is None:
                    self._conn.execute("ROLLBACK")
                    return None
                state = self._conn.execute("SELECT done_ts FROM rollup_state WHERE tag_id = ?", (tid,)).fetchone()
                count = self._conn.execute("SELECT COUNT(*) FROM samples WHERE tag_id = ? AND ts >= ? AND ts < ?", (tid, t0, hi)).fetchone()[0]
                stale: float | None = None
                if state is not None and float(state[0]) != t0:
                    stale = float(state[0])
                elif state is None:
                    older = self._conn.execute("SELECT MIN(ts) FROM samples WHERE tag_id = ? AND ts < ?", (tid, t0)).fetchone()[0]
                    if older is not None:           # punkter før første portion (uden vandmærke ingen beskyttelse): start dér
                        stale = floor_hour(older)
                if stale is None and count != len(rows):
                    stale = t0 if state is None else float(state[0])
                if stale is not None:
                    self._conn.execute("ROLLBACK")
                    return 0, 0.0, stale             # forældet: regnes om næste gang (fra tagets faktiske vandmærke)
                self._conn.executemany(_ROLLUP_UPSERT.format(t="rollup_10m"), [(tid, *r) for r in minutes])
                self._conn.executemany(_ROLLUP_UPSERT.format(t="rollup_1h"), [(tid, *r) for r in hours])
                if state is None:
                    self._conn.execute("INSERT INTO rollup_state(tag_id, done_ts, high_ts) VALUES (?, ?, ?)", (tid, hi, hi))
                else:
                    cur = self._conn.execute(
                        "UPDATE rollup_state SET done_ts = :hi, high_ts = MAX(MIN(COALESCE(high_ts, :hi), :now), :hi) "
                        "WHERE tag_id = :tid AND done_ts = :t0", {"hi": hi, "now": time.time(), "tid": tid, "t0": t0})
                    if cur.rowcount != 1:
                        raise sqlite3.OperationalError("vandmærket blev ændret under opruldningen")   # (kan ikke ske under IMMEDIATE)
                self._conn.execute("COMMIT")
            except Exception:
                try:
                    self._conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass                              # (allerede rullet tilbage ovenfor)
                raise
            self._wm[tid] = hi
        return len(minutes) + len(hours), time.monotonic() - began, hi

    def reclaim(self, budget_s: float = 5.0, pages: int = 2000) -> int:
        """Returnér frigjorte sider til filsystemet (`incremental_vacuum`) i små stykker med låsen sluppet imellem. Kun for databaser
        oprettet med auto_vacuum=INCREMENTAL; ellers 0. → antal frigjorte sider."""
        with self._lock:
            if self._conn.execute("PRAGMA auto_vacuum").fetchone()[0] != 2:
                return 0
        freed = 0
        deadline = time.monotonic() + budget_s
        while time.monotonic() < deadline:
            with self._lock:
                before = self._conn.execute("PRAGMA freelist_count").fetchone()[0]
                if not before:
                    break
                self._conn.execute(f"PRAGMA incremental_vacuum({int(pages)})").fetchall()   # (skal gennemløbes for at virke)
                freed += before - self._conn.execute("PRAGMA freelist_count").fetchone()[0]
        return freed

    def purge_rollup(self, cutoff_10m: float, cutoff_1h: float) -> tuple[int, int]:
        """Slet rollup-rækker ældre end opbevaringstiden (pr. tag, lås slippes imellem — som `purge_before`).
        → (slettede 10-minuts-rækker, slettede timerækker)."""
        with self._lock:
            ids = [r[0] for r in self._conn.execute("SELECT id FROM trend_tags").fetchall()]
        n10 = n1h = 0
        for tid in ids:
            with self._lock:
                n10 += self._conn.execute("DELETE FROM rollup_10m WHERE tag_id = ? AND ts < ?", (tid, cutoff_10m)).rowcount
                n1h += self._conn.execute("DELETE FROM rollup_1h WHERE tag_id = ? AND ts < ?", (tid, cutoff_1h)).rowcount
        return n10, n1h

    @contextmanager
    def _aux(self) -> Iterator[sqlite3.Connection]:
        """Kortlivet, særskilt skrivebeskyttet forbindelse til tunge tællinger (Status, overslag): holder hverken `_lock` eller
        `_rlock`, så grafer og optagelse aldrig venter på dem."""
        con = sqlite3.connect(self.path.absolute().as_uri() + "?mode=ro", uri=True, timeout=30)
        try:
            con.execute("PRAGMA trusted_schema=OFF")
            yield con
        finally:
            con.close()

    def rollup_info(self) -> dict[str, Any]:
        """Rækker og overslag over bytes pr. rollup-tabel, til Status/metrics. Tæller rækker på en SÆRSKILT forbindelse (kan tage
        sekunder ved millioner af rækker) — kald sjældent, i en tråd. Bytes er et overslag (`ROLLUP_ROW_BYTES` pr. række)."""
        out: dict[str, Any] = {}
        with self._aux() as con:
            for table in ("rollup_10m", "rollup_1h"):
                tier = table.split("_")[1]
                out[f"rows_{tier}"] = n = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                out[f"bytes_{tier}"] = n * ROLLUP_ROW_BYTES
        return out

    def rollup_count_before(self, cutoff_10m: float, cutoff_1h: float) -> tuple[int, int]:
        """Antal rollup-rækker, der ville blive slettet med disse afskæringer (til bekræftelsesdialogen). Særskilt forbindelse."""
        n10 = n1h = 0
        with self._aux() as con:
            for (tid,) in con.execute("SELECT id FROM trend_tags").fetchall():
                n10 += con.execute("SELECT COUNT(*) FROM rollup_10m WHERE tag_id = ? AND ts < ?", (tid, cutoff_10m)).fetchone()[0]
                n1h += con.execute("SELECT COUNT(*) FROM rollup_1h WHERE tag_id = ? AND ts < ?", (tid, cutoff_1h)).fetchone()[0]
        return n10, n1h

    def cleanup_orphans(self) -> int:
        """Slet rollup-rækker og vandmærker for tag-id'er, der ikke findes mere (efterladt af en afbrudt sletning eller flytning).
        Hopper fra tag-id til tag-id via primærnøglen — ingen fuld gennemløb. → antal slettede rækker. Kald i en tråd."""
        removed = 0
        for table in ("rollup_10m", "rollup_1h", "rollup_state"):
            last = -1
            while True:
                with self._lock:
                    row = self._conn.execute(f"SELECT tag_id FROM {table} WHERE tag_id > ? ORDER BY tag_id LIMIT 1", (last,)).fetchone()
                    if row is None:
                        break
                    last = row[0]
                    if self._conn.execute("SELECT 1 FROM trend_tags WHERE id = ?", (last,)).fetchone() is None:
                        removed += self._conn.execute(f"DELETE FROM {table} WHERE tag_id = ?", (last,)).rowcount
        with self._lock:
            self._load_wm()
        return removed

    def samples_with_prev(self, name: str, start: float, end: float) -> list[tuple[float, float | None]]:
        """Alle værdier i [start, end] plus den sidste gyldige værdi før `start` (udgangspunkt for tællere)."""
        tid = self._ids.get(name)
        if tid is None:
            return []
        with self._session() as con:
            prev = con.execute("SELECT ts, value FROM samples WHERE tag_id = ? AND ts < ? AND value IS NOT NULL "
                               "ORDER BY ts DESC LIMIT 1", (tid, start)).fetchall()
            rows = con.execute("SELECT ts, value FROM samples WHERE tag_id = ? AND ts >= ? AND ts <= ? ORDER BY ts",
                               (tid, start, end)).fetchall()
        return [(r[0], r[1]) for r in prev + rows]

    def forget(self, name: str) -> None:
        with self._lock:
            tid = self._ids.pop(name, None)
            if tid is not None:
                self._conn.execute("DELETE FROM samples WHERE tag_id = ?", (tid,))
                for table in ("rollup_10m", "rollup_1h", "rollup_state"):
                    self._conn.execute(f"DELETE FROM {table} WHERE tag_id = ?", (tid,))
                self._wm.pop(tid, None)
                self._conn.execute("DELETE FROM trend_tags WHERE id = ?", (tid,))

    def size_bytes(self) -> int:
        total = 0
        for suffix in ("", "-wal"):
            p = Path(str(self.path) + suffix)
            if p.exists():
                total += p.stat().st_size
        return total
