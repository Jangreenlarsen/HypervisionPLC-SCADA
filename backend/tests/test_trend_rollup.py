"""NY-5: nedsampling (rollup) af gammel trendhistorik — korrekthed, idempotens, genoptagelse, sletning først efter commit,
automatisk kildevalg, tællere, migrering, sammenfletning og indstillinger."""

import sqlite3
import time

import pytest
from fastapi.testclient import TestClient

import app.services.clock as clock_mod
from app.config import Settings
from app.main import create_app
from app.services import metrics, sysconfig
from app.services.clock import Clock
from app.services.errors import ServiceError
from app.services.live_cache import LiveCache
from app.services.trends import TrendRecorder
from app.storage.trends_db import TrendDatabase, compute_rollup, floor_hour

H = 3600.0
D = 86400.0
BASE = 1_700_000_000.0 - (1_700_000_000.0 % H)   # hel time


@pytest.fixture
def tdb(tmp_path):
    t = TrendDatabase(tmp_path / "t.db")
    yield t
    t.close()


def fill(tdb, name, start, end, every=300.0, value=lambda t: 10.0):
    rows = []
    t = start
    while t < end:
        rows.append((name, t, value(t)))
        t += every
        if len(rows) >= 50_000:
            tdb.insert_many(rows)
            rows = []
    tdb.insert_many(rows)


def table(tdb, name):
    order = "tag_id" if name == "rollup_state" else "tag_id, ts"
    return tdb._conn.execute(f"SELECT * FROM {name} ORDER BY {order}").fetchall()


def wm_of(tdb):
    """{tag_id: done_ts}"""
    return {r[0]: r[1] for r in table(tdb, "rollup_state")}


# ------------------------------------------------------------------ korrekthed
def test_compute_rollup_min_max_avg_count_og_top_bevares():
    rows = [(BASE + 10, 5.0), (BASE + 20, 50.0), (BASE + 30, 5.0)]    # en top på 10 s
    minutes, hours = compute_rollup(rows, None, BASE, BASE + H)
    assert len(minutes) == 1          # 10-minuts-spand: kun spand med data får en række (værdien holdes højst 6 min → ét spand)
    ts, n, dur, lo, hi, avg, last = minutes[0]
    assert (ts, n, lo, hi, last) == (int(BASE), 3, 5.0, 50.0, 5.0)
    # tidsvægtet: 10..20 s = 5, 20..30 s = 50, 30..390 s = 5 (MAX_HOLD) → (50 + 500 + 1800) / 380
    assert dur == pytest.approx(380.0) and avg == pytest.approx(2350 / 380)
    (hts, hn, hdur, hlo, hhi, havg, hlast), = hours
    # værdien 5 gælder højst 360 s efter sidste måling (MAX_HOLD) → til 390 s
    assert (hts, hn, hlo, hhi, hlast) == (int(BASE), 3, 5.0, 50.0, 5.0)
    assert hdur == pytest.approx(380.0) and havg == pytest.approx((5 * 10 + 50 * 10 + 5 * 360) / 380)


def test_compute_rollup_hul_og_holdt_vaerdi_fra_for_chunk():
    # kun et hul (NULL) → række uden værdier (ikke "ingen data")
    minutes, hours = compute_rollup([(BASE + 10, None)], None, BASE, BASE + H)
    assert minutes[0][1] == 1 and minutes[0][2] == 0 and minutes[0][3:6] == (None, None, None)
    assert hours[0][5] is None
    # værdi fra før intervallet gælder ind i det (højst MAX_HOLD) — også uden rå punkter i timen
    minutes, hours = compute_rollup([], (BASE - 100, 7.0), BASE, BASE + H)
    assert [(m[1], m[3], m[4], m[6]) for m in minutes] == [(0, 7.0, 7.0, 7.0)]   # n = 0: kun den holdte værdi
    (_, n, dur, lo, hi, avg, last), = hours
    assert (n, lo, hi, avg, last) == (0, 7.0, 7.0, 7.0, 7.0) and dur == pytest.approx(260.0)
    # intet før og ingen punkter → ingen rækker
    assert compute_rollup([], None, BASE, BASE + H) == ([], [])


# ------------------------------------------------------------------ idempotens og genoptagelse
def test_rollup_er_idempotent(tdb):
    fill(tdb, "A", BASE, BASE + 3 * D, every=45.0, value=lambda t: (t - BASE) % 97)
    r1 = tdb.rollup(BASE + 3 * D, budget_s=60)
    assert r1["complete"] and r1["lag_s"] == 0 and r1["rows"] > 0
    before = (table(tdb, "rollup_10m"), table(tdb, "rollup_1h"), table(tdb, "rollup_state"))
    r2 = tdb.rollup(BASE + 3 * D, budget_s=60)
    assert r2["chunks"] == 0 and r2["complete"]
    assert (table(tdb, "rollup_10m"), table(tdb, "rollup_1h"), table(tdb, "rollup_state")) == before
    # en tvungen genberegning (vandmærket nulstillet) giver nøjagtig de samme rækker
    tdb._conn.execute("DELETE FROM rollup_state")
    tdb.rollup(BASE + 3 * D, budget_s=60)
    assert (table(tdb, "rollup_10m"), table(tdb, "rollup_1h")) == before[:2]


def test_rollup_genoptages_efter_afbrydelse(tmp_path):
    def build(path):
        t = TrendDatabase(path)
        fill(t, "A", BASE, BASE + 3 * D, every=30.0, value=lambda x: (x - BASE) % 53)
        fill(t, "B", BASE + D, BASE + 3 * D, every=60.0, value=lambda x: 100 + (x - BASE) % 7)
        return t

    full = build(tmp_path / "full.db")
    broken = build(tmp_path / "broken.db")
    try:
        full.rollup(BASE + 3 * D, budget_s=60, chunk_s=6 * H)
        orig = broken._rollup_chunk
        calls = {"n": 0}

        def crash(*a, **kw):
            calls["n"] += 1
            if calls["n"] == 4:
                raise sqlite3.OperationalError("disk I/O error (simuleret)")
            return orig(*a, **kw)

        broken._rollup_chunk = crash          # type: ignore[method-assign]
        with pytest.raises(sqlite3.OperationalError):
            broken.rollup(BASE + 3 * D, budget_s=60, chunk_s=6 * H)
        marks = wm_of(broken)
        assert marks and all(v < BASE + 3 * D for v in marks.values())     # delvist rullet op, vandmærket står ved portionerne
        broken._rollup_chunk = orig           # type: ignore[method-assign]
        res = broken.rollup(BASE + 3 * D, budget_s=60, chunk_s=6 * H)
        assert res["complete"]
        for name in ("rollup_10m", "rollup_1h", "rollup_state"):
            assert table(broken, name) == table(full, name)
    finally:
        full.close()
        broken.close()


def test_rollup_budget_giver_rest_og_fortsaetter(tdb):
    fill(tdb, "A", BASE, BASE + 4 * D, every=300.0)
    res = tdb.rollup(BASE + 4 * D, budget_s=0.0)
    assert not res["complete"] and res["chunks"] == 0 and res["lag_s"] == pytest.approx(4 * D, abs=H + 360)
    res = tdb.rollup(BASE + 4 * D, budget_s=60)
    assert res["complete"] and res["lag_s"] == 0


def test_rollup_skriver_i_smaa_transaktioner(tdb):
    """Hver portion er højst ét tag og højst `chunk_s` rå tid — ingen lang skrivelås (optagelsen venter ikke)."""
    for name in ("A", "B", "C"):
        fill(tdb, name, BASE, BASE + 5 * D, every=60.0)
    seen = []

    class Spy:
        def __init__(self, con):
            self._c = con

        def execute(self, sql, *a):
            if sql.strip() == "COMMIT":
                seen.append(sql)
            return self._c.execute(sql, *a)

        def executemany(self, *a):
            return self._c.executemany(*a)

        def __getattr__(self, k):
            return getattr(self._c, k)

    real = tdb._conn
    tdb._conn = Spy(real)             # type: ignore[assignment]
    try:
        res = tdb.rollup(BASE + 5 * D, budget_s=60)
    finally:
        tdb._conn = real
    assert res["chunks"] == 15 and len(seen) == 15      # 3 tags × 5 døgn, én transaktion pr. portion
    assert res["max_tx_s"] < 1.0


# ------------------------------------------------------------------ sletning først efter commit
def test_raa_punkter_slettes_foerst_naar_rollup_er_committet(tdb):
    fill(tdb, "A", BASE, BASE + 10 * D, every=300.0)
    cutoff = BASE + 8 * D
    assert tdb.purge_before(cutoff, rolled_only=True) == 0          # intet vandmærke → intet slettes
    assert tdb.stats()["A"]["samples"] == 10 * 288
    tdb.rollup(BASE + 5 * D, budget_s=60)                           # kun de første 5 døgn rullet op
    removed = tdb.purge_before(cutoff, rolled_only=True)
    assert removed == 5 * 288 - 1                                    # kun det rullede (−360 s: `before` til næste portion bevares)
    assert tdb.stats()["A"]["oldest"] == pytest.approx(BASE + 5 * D, abs=H + 300)
    tdb.rollup(BASE + 10 * D, budget_s=60)
    assert tdb.purge_before(cutoff, rolled_only=True) > 0
    assert tdb.stats()["A"]["oldest"] >= cutoff - 300
    # uden `rolled_only` som før (fx scada-maint)
    assert tdb.purge_before(BASE + 9 * D) > 0


def test_rollup_fejl_sletter_intet(tdb):
    fill(tdb, "A", BASE, BASE + 3 * D, every=300.0)

    def boom(*a, **kw):
        raise sqlite3.OperationalError("database is locked")

    tdb._rollup_chunk = boom       # type: ignore[method-assign]
    with pytest.raises(sqlite3.OperationalError):
        tdb.rollup(BASE + 3 * D, budget_s=60)
    assert tdb.purge_before(BASE + 3 * D, rolled_only=True) == 0
    assert tdb.stats()["A"]["samples"] == 3 * 288


def test_forget_fjerner_rollup(tdb):
    fill(tdb, "A", BASE, BASE + 2 * D)
    tdb.rollup(BASE + 2 * D, budget_s=60)
    assert table(tdb, "rollup_1h") and table(tdb, "rollup_state")
    tdb.forget("A")
    assert not table(tdb, "rollup_10m") and not table(tdb, "rollup_1h") and not table(tdb, "rollup_state")


# ------------------------------------------------------------------ automatisk kildevalg og toppe
def _year(tdb, days=60, spike_day=3):
    """`days` døgn med 10.0 hvert 5. min og en kort top (95) på dag `spike_day`; rullet op, rå ældre end 30 døgn slettet."""
    spike = BASE + spike_day * D + 7 * H + 20
    rows = []
    t = BASE
    while t < BASE + days * D:
        rows.append(("A", t, 10.0))
        t += 300.0
    rows += [("A", spike, 95.0), ("A", spike + 20, 10.0)]
    tdb.insert_many(rows)
    tdb.rollup(BASE + (days - 30) * D + D, budget_s=120)      # som i drift: kun afskæring + 1 døgn rulles op
    tdb.purge_before(BASE + (days - 30) * D, rolled_only=True)
    return spike


def test_aarsgraf_viser_toppen_fra_rollup(tdb):
    spike = _year(tdb)
    start, end = BASE, BASE + 60 * D
    pts, src = tdb.series_ex("A", start, end, (end - start) / 600)       # ~2,4 time pr. spand → timerækker
    assert src == ["1h", "raw"]
    top = [p for p in pts if abs(p[0] - spike) <= 8640]     # (en timerække lægges i spandet med dens midte)
    assert top and max(p[3] for p in top) == 95.0                         # max-bånd viser toppen
    assert all(p[2] == 10.0 for p in pts if p[3] != 95.0)       # (min er 10 overalt)
    assert all(p[1] == pytest.approx(10.0, abs=1.0) for p in pts if p[1] is not None)
    # uden rollup var toppen væk: de rå punkter fra dag 3 er slettet
    assert tdb.raw(["A"], spike - 5, spike + 5, 10) is not None and not list(tdb.raw(["A"], spike - 5, spike + 5, 10))


def test_kort_periode_er_uaendret_og_rå(tdb):
    _year(tdb)
    end = BASE + 60 * D
    start = end - 2 * D
    pts, src = tdb.series_ex("A", start, end, (end - start) / 600)
    assert src == ["raw"]
    # identisk med en database uden rollup (eksisterende visning ændres ikke)
    plain = TrendDatabase(tdb.path.with_name("plain.db"))
    try:
        for name, ts, v in tdb.raw(["A"], 0, 1e12, 1_000_000):
            plain.insert_many([(name, ts, v)])
        assert pts == plain.series("A", start, end, (end - start) / 600)
    finally:
        plain.close()


def test_smalt_tidsspand_bruger_ét_minuts_raekker_og_breddere_timer(tdb):
    _year(tdb)
    # 6 timer omkring toppen: spand på 5 min → under 2 timer → 10-minuts-rækker (rå punkter er slettet)
    spike = BASE + 3 * D + 7 * H + 20
    pts, src = tdb.series_ex("A", spike - 3 * H, spike + 3 * H, 300.0)
    assert src == ["10m"] and max(p[3] for p in pts) == 95.0
    # 10-minuts-rækker er ældre end deres opbevaring → timerækker i stedet
    tdb.purge_rollup(BASE + 10 * D, 0)
    pts, src = tdb.series_ex("A", spike - 3 * H, spike + 3 * H, 300.0)
    assert src == ["1h"] and max(p[3] for p in pts) == 95.0
    pts, src = tdb.series_ex("A", spike - 3 * H, spike + 3 * H, 10800.0 / 3)
    assert src == ["1h"]


def test_ingen_rollup_giver_som_foer(tdb):
    fill(tdb, "A", BASE, BASE + 3 * D, every=300.0)
    pts, src = tdb.series_ex("A", BASE - D, BASE + 3 * D, 3600.0)
    assert src == ["raw"] and pts == tdb.series("A", BASE - D, BASE + 3 * D, 3600.0)
    assert tdb.series_ex("Findes-ikke", BASE, BASE + D, 60.0) == ([], [])


def test_taeller_rulles_op_med_sidste_vaerdi_ikke_gennemsnit(tdb):
    # tæller der stiger 1 pr. minut, målt hvert minut; rå punkter ældre end 5 døgn slettes
    fill(tdb, "E", BASE, BASE + 10 * D, every=60.0, value=lambda t: (t - BASE) / 60.0)
    tdb.rollup(BASE + 10 * D, budget_s=120)
    tdb.purge_before(BASE + 5 * D, rolled_only=True)
    start, end = BASE, BASE + 4 * D
    step = (end - start) / 48                      # 2 timer pr. spand → timerækker
    avg, src = tdb.series_ex("E", start, end, step)
    cnt, _ = tdb.series_ex("E", start, end, step, counter=True)
    assert src[0] == "1h"
    k = 10                                          # spand nr. 10 = time 20-21 (2 timer = 120 målinger: 1200..1319)
    a, c = avg[k], cnt[k]
    assert c[1] == pytest.approx(1319.0 + 0.0, abs=1.0)                    # tællerens sidste værdi i spandet
    assert a[1] == pytest.approx(1259.5, abs=1.0) and a[1] < c[1]          # gennemsnit er noget andet
    assert c[2] == a[2] and c[3] == a[3]                                    # min/max uændret
    # stigningen mellem to spand er korrekt (forskel af sidste værdier) — energi gøres ikke af gennemsnit
    assert cnt[k + 1][1] - cnt[k][1] == pytest.approx(120.0, abs=1.0)


# ------------------------------------------------------------------ migrering, backup, sammenfletning
def test_eksisterende_database_migreres_additivt(tmp_path):
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE trend_tags (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
        CREATE TABLE samples (tag_id INTEGER NOT NULL, ts REAL NOT NULL, value REAL, PRIMARY KEY (tag_id, ts)) WITHOUT ROWID;
        INSERT INTO trend_tags VALUES (1, 'Gammel');
    """)
    con.executemany("INSERT INTO samples VALUES (1, ?, ?)", [(BASE + i * 300.0, float(i % 9)) for i in range(2000)])
    con.commit()
    con.close()
    t = TrendDatabase(path)
    try:
        names = {r[0] for r in t._conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert {"rollup_10m", "rollup_1h", "rollup_state"} <= names
        assert t.stats()["Gammel"]["samples"] == 2000                    # eksisterende data urørt
        assert t.series("Gammel", BASE, BASE + 2 * D, 600.0)             # og læsning virker som før
        res = t.rollup(BASE + 10 * D, budget_s=60)
        assert res["complete"] and table(t, "rollup_1h")
    finally:
        t.close()
    t2 = TrendDatabase(path)                                              # åbnes igen uden fejl (IF NOT EXISTS)
    try:
        assert t2.stats()["Gammel"]["samples"] == 2000 and table(t2, "rollup_state")
    finally:
        t2.close()


def test_snapshot_og_flet_bevarer_rollup(tmp_path):
    a = TrendDatabase(tmp_path / "a.db")
    b = TrendDatabase(tmp_path / "b.db")
    try:
        fill(a, "A", BASE, BASE + 5 * D, value=lambda t: (t - BASE) % 11)
        a.rollup(BASE + 5 * D, budget_s=60)
        snap = tmp_path / "snap.db"
        a.snapshot(snap)
        assert TrendDatabase.check_file(snap)["samples"] == 5 * 288
        info = b.merge_from(snap)
        assert info["samples_added"] == 5 * 288
        assert table(b, "rollup_1h") == [(1, *r[1:]) for r in table(a, "rollup_1h")]
        assert table(b, "rollup_10m") == [(1, *r[1:]) for r in table(a, "rollup_10m")]
    finally:
        a.close()
        b.close()


def test_flet_aeldre_raa_punkter_rulles_op_igen(tmp_path):
    a = TrendDatabase(tmp_path / "a.db")
    b = TrendDatabase(tmp_path / "b.db")
    try:
        fill(a, "A", BASE, BASE + 2 * D, value=lambda t: 3.0)
        fill(b, "A", BASE + 2 * D, BASE + 4 * D, value=lambda t: 4.0)
        b.rollup(BASE + 4 * D, budget_s=60)
        mark_before = wm_of(b)
        snap = tmp_path / "snap.db"
        a.snapshot(snap)
        b.merge_from(snap)
        mark_after = wm_of(b)
        assert mark_after[1] <= BASE + 0.1 < mark_before[1]                # vandmærket sat tilbage til de nye, ældre punkter
        b.rollup(BASE + 4 * D, budget_s=60)
        hours = {r[1]: r for r in table(b, "rollup_1h")}
        assert hours[int(BASE)][6] == 3.0 and hours[int(BASE + 2 * D)][6] == 4.0
        assert wm_of(b)[1] >= BASE + 3 * D
    finally:
        a.close()
        b.close()


def test_genberegning_fra_ufuldstaendige_punkter_overskriver_ikke_fuldstaendig_raekke(tdb):
    fill(tdb, "A", BASE, BASE + 2 * D, every=60.0)
    tdb.rollup(BASE + 2 * D, budget_s=60)
    good = table(tdb, "rollup_1h")
    tdb._conn.execute("DELETE FROM samples WHERE ts < ?", (BASE + 30 * 60,))     # halvdelen af første time er væk
    tdb._conn.execute("DELETE FROM rollup_state")
    tdb.rollup(BASE + 2 * D, budget_s=60)
    assert table(tdb, "rollup_1h") == good


# ------------------------------------------------------------------ opsamleren, status, metrics
class _Db:
    def list_trend_tags(self):
        return []

    def list_energy_tags(self):
        return []


class _Mgr:
    def __init__(self):
        self.db = _Db()
        self.cache = LiveCache()


@pytest.fixture
def valid_clock(monkeypatch):
    monkeypatch.setattr(clock_mod, "sync_source", lambda: True)


def test_oprydning_ruller_foerst_op_og_sletter_saa(tmp_path, valid_clock):
    tdb = TrendDatabase(tmp_path / "t.db")
    try:
        now = BASE + 40 * D
        fill(tdb, "A", BASE, now, every=300.0)
        rec = TrendRecorder(_Mgr(), tdb, retention_days=10, rollup_10m_days=30, rollup_hour_days=365)
        rec.clock = Clock(floor=0)
        rec.purge(now)
        st = rec.rollup_status
        assert st["runs"] == 1 and st["complete"] is True and st["lag_s"] == 0 and st["last_error"] == ""
        assert tdb.stats()["A"]["oldest"] >= now - 10 * D - 300          # rå punkter ældre end 10 døgn slettet …
        assert table(tdb, "rollup_1h") and table(tdb, "rollup_10m")       # … efter de blev rullet op
        assert min(r[1] for r in table(tdb, "rollup_10m")) >= now - 30 * D - 3600   # 10-minuts-rækker ældre end 30 døgn væk
        # ingen dobbeltlagring: kun det, der nærmer sig slutningen af den rå opbevaring (afskæring + 1 døgn), er rullet op
        assert max(r[1] for r in table(tdb, "rollup_10m")) <= now - 10 * D + D
        assert min(r[1] for r in table(tdb, "rollup_1h")) <= BASE + 3600                 # timerækker bevaret (365 døgn)
        assert st["rows_1h"] and st["rows_10m"] is not None
    finally:
        tdb.close()


def test_opsamleren_venter_paa_uret_og_taeller_fejl(tmp_path, monkeypatch):
    tdb = TrendDatabase(tmp_path / "t.db")
    try:
        fill(tdb, "A", BASE, BASE + 3 * D)
        rec = TrendRecorder(_Mgr(), tdb)
        rec.clock = Clock(floor=time.time() + 3600)                      # uret før installationen → ikke til at stole på
        assert rec.rollup(BASE + 3 * D) is False
        assert tdb.stats()["A"]["samples"] and not table(tdb, "rollup_state") and rec.rollup_status["runs"] == 0
        rec.clock = Clock(floor=0)
        monkeypatch.setattr(clock_mod, "sync_source", lambda: True)

        def boom(*a, **kw):
            raise sqlite3.OperationalError("disk full")

        monkeypatch.setattr(tdb, "rollup", boom)
        assert rec.rollup(BASE + 10 * D) is False
        assert rec.rollup_status["errors"] == 1 and "disk full" in rec.rollup_status["last_error"]
        assert not rec.rollup_due()                                       # prøver igen om lidt
    finally:
        tdb.close()


def test_metrics_og_status_for_rollup():
    d = {"trends": {"db_bytes": 5, "rows": 1, "flushes": 1, "rows_per_day": None,
                    "rollup": {"lag_s": 3600.0, "runs": 4, "errors": 1, "last_ok": 1.7e9, "max_tx_s": 0.01,
                               "rows_10m": 10, "rows_1h": 2, "bytes_10m": 4096, "bytes_1h": None}}}
    text = metrics.render(d)
    assert "scada_trend_rollup_lag_seconds 3600.0" in text
    assert 'scada_trend_rollup_rows{tier="10m"} 10' in text and 'scada_trend_rollup_bytes{tier="10m"} 4096' in text
    assert 'scada_trend_rollup_bytes{tier="1h"}' not in text            # ukendt størrelse udelades
    assert "scada_trend_rollup_errors_total 1" in text


# ------------------------------------------------------------------ indstillinger og API
GOOD = {"retention_days": 60, "flush_s": 30, "energy_days": 400}


def test_indstillinger_for_rollup_valideres():
    out = sysconfig.validate_trend_settings({**GOOD, "rollup_10m_days": 90, "rollup_hour_days": 1825})
    assert out["rollup_10m_days"] == 90.0 and out["rollup_hour_days"] == 1825.0
    assert "rollup_10m_days" not in sysconfig.validate_trend_settings(GOOD)      # valgfri
    for key, bad in (("rollup_10m_days", 1), ("rollup_hour_days", 10), ("rollup_hour_days", 99999)):
        with pytest.raises(ServiceError, match="mellem"):
            sysconfig.validate_trend_settings({**GOOD, "rollup_10m_days": 90, "rollup_hour_days": 1825, key: bad})
    with pytest.raises(ServiceError, match="1-times-historik må ikke være kortere"):
        sysconfig.validate_trend_settings({**GOOD, "rollup_10m_days": 400, "rollup_hour_days": 100})


@pytest.fixture
def client(tmp_path):
    s = Settings(data_dir=tmp_path, poll_fast_s=0.05, poll_slow_s=0.2, plc_rate=9, frontend_dir=tmp_path / "nope",
                 admin_password="test-admin-pw-1", backup_hours=0)
    with TestClient(create_app(s)) as c:
        assert c.post("/api/auth/login", json={"username": "admin", "password": "test-admin-pw-1"}).status_code == 200
        yield c


def test_indstillinger_gaelder_straks_og_huskes_og_er_kun_for_admin(tmp_path):
    def settings():
        return Settings(data_dir=tmp_path, poll_fast_s=0.05, poll_slow_s=0.2, plc_rate=9, frontend_dir=tmp_path / "nope",
                        admin_password="test-admin-pw-1", backup_hours=0)

    with TestClient(create_app(settings())) as c:
        assert c.put("/api/system/config/trends", json={**GOOD, "rollup_10m_days": 30}).status_code in (401, 403)
        c.post("/api/auth/login", json={"username": "admin", "password": "test-admin-pw-1"})
        cfg = c.get("/api/system/config").json()["trends"]
        assert (cfg["rollup_10m_days"], cfg["rollup_hour_days"]) == (365.0, 1825.0) and "rollup" in cfg
        bad = c.put("/api/system/config/trends", json={**GOOD, "rollup_10m_days": 3})
        assert bad.status_code == 400 and "10-minuts" in bad.json()["error"]
        r = c.put("/api/system/config/trends", json={**GOOD, "rollup_10m_days": 30, "rollup_hour_days": 730})
        assert r.status_code == 200 and r.json()["rollup_10m_days"] == 30.0
        rec = c.app.state.trend_recorder
        assert (rec.rollup_10m_days, rec.rollup_hour_days) == (30.0, 730.0)
        # en ældre klient uden felterne ændrer dem ikke
        assert c.put("/api/system/config/trends", json=GOOD).json()["rollup_hour_days"] == 730.0
    with TestClient(create_app(settings())) as c2:
        assert c2.app.state.trend_recorder.rollup_hour_days == 730.0


def test_api_data_vaelger_kilde_automatisk_og_taellere(client, monkeypatch):
    now = time.time()
    tdb = client.app.state.trend_db
    start = floor_hour(now) - 60 * D
    rows = [("E", t, (t - start) / 3600.0) for t in (start + i * 600.0 for i in range(int(60 * D / 600)))]
    rows += [("T", start + 5 * D + 7 * H + 20, 95.0)] + [("T", start + i * 300.0, 10.0) for i in range(int(60 * D / 300))]
    tdb.insert_many(rows)
    tdb.rollup(now - 2 * H, budget_s=120)
    tdb.purge_before(now - 30 * D, rolled_only=True)
    monkeypatch.setattr(client.app.state.tag_service, "list", lambda: [
        {"name": "E", "energy": "counter", "unit": "kWh", "description": "", "decimals": 1},
        {"name": "T", "energy": None, "unit": "C", "description": "", "decimals": 1}])
    wide = client.get(f"/api/trends/data?tags=E,T&start={start}&end={now}&points=600").json()
    assert wide["source"]["T"] == ["1h", "raw"] and wide["source"]["E"] == ["1h", "raw"]
    assert max(p[3] for p in wide["series"]["T"] if p[3] is not None) == 95.0          # toppen ses i den brede graf
    short = client.get(f"/api/trends/data?tags=T&start={now - 3600}&end={now}&points=200").json()
    assert short["source"]["T"] == ["raw"]
    # tælleren (energi) får sidste værdi pr. spand: kurven er stigende og ligger over gennemsnittet i hvert rullet spand
    e = [p for p in wide["series"]["E"] if p[1] is not None]
    assert all(b[1] >= a[1] for a, b in zip(e, e[1:]))
    assert e[1][1] >= e[1][3] - 3 * (wide["step"] / 3600.0) and e[1][1] > e[1][2]


def test_rollup_vises_i_status(client):
    h = client.get("/api/health/details")
    assert h.status_code == 200
    ru = h.json()["trends"]["rollup"]
    assert {"lag_s", "errors", "rows_10m", "rows_1h"} <= set(ru)


def test_check_file_afviser_rollup_tabel_med_forkerte_kolonner(tmp_path):
    path = tmp_path / "bad.db"
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE trend_tags (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
        CREATE TABLE samples (tag_id INTEGER NOT NULL, ts REAL NOT NULL, value REAL, PRIMARY KEY (tag_id, ts)) WITHOUT ROWID;
        CREATE TABLE rollup_1h (tag_id INTEGER, ts INTEGER);
    """)
    con.close()
    with pytest.raises(ValueError, match="ikke en trend-historik"):
        TrendDatabase.check_file(path)


def test_kun_data_taet_paa_raa_afskaering_rulles_op(tmp_path, valid_clock):
    tdb = TrendDatabase(tmp_path / "t.db")
    try:
        now = BASE + 40 * D
        fill(tdb, "A", BASE, now, every=300.0)
        rec = TrendRecorder(_Mgr(), tdb, retention_days=30)
        rec.clock = Clock(floor=0)
        assert rec.rollup(now)
        marks = wm_of(tdb)
        assert marks[1] == floor_hour(now - 30 * D + D)          # højst til afskæring + 1 døgn — ikke hele historikken
        assert tdb.stats()["A"]["samples"] == 40 * 288           # intet rå slettet af opruldningen
        # i løbet af opbevaringen: intet rullet op
        tdb2 = TrendDatabase(tmp_path / "t2.db")
        fill(tdb2, "A", BASE, BASE + 5 * D, every=300.0)
        rec2 = TrendRecorder(_Mgr(), tdb2, retention_days=30)
        rec2.clock = Clock(floor=0)
        assert rec2.rollup(BASE + 5 * D) and not table(tdb2, "rollup_10m") and not table(tdb2, "rollup_state")
        tdb2.close()
    finally:
        tdb.close()


def test_energi_tags_ruller_op_efter_deres_egen_graense(tdb):
    fill(tdb, "A", BASE, BASE + 10 * D, every=300.0)
    fill(tdb, "E", BASE, BASE + 10 * D, every=300.0)
    tdb.rollup(BASE + 8 * D, budget_s=60, until_by_name={"E": BASE + 3 * D})
    marks = {r[0]: r[1] for r in table(tdb, "rollup_state")}
    assert marks[1] == BASE + 8 * D and marks[2] == BASE + 3 * D


def test_ny_database_kan_returnere_frie_sider_og_gammel_goer_det_ikke(tmp_path):
    t = TrendDatabase(tmp_path / "new.db")
    try:
        assert t._conn.execute("PRAGMA auto_vacuum").fetchone()[0] == 2           # incremental
        fill(t, "A", BASE, BASE + 20 * D, every=30.0)
        t.rollup(BASE + 20 * D, budget_s=60)
        t._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        big = t.path.stat().st_size
        assert t.purge_before(BASE + 19 * D, rolled_only=True) > 0
        freed = t.reclaim(budget_s=30)
        t._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        assert freed > 0 and t.path.stat().st_size < big * 0.5
        assert t.stats()["A"]["samples"] > 0 and t.reclaim() == 0                   # intet at frigive nu
    finally:
        t.close()
    old = tmp_path / "old.db"
    con = sqlite3.connect(old)
    con.executescript("CREATE TABLE trend_tags (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);"
                      "CREATE TABLE samples (tag_id INTEGER NOT NULL, ts REAL NOT NULL, value REAL, PRIMARY KEY (tag_id, ts)) WITHOUT ROWID;")
    con.close()
    t2 = TrendDatabase(old)
    try:
        assert t2._conn.execute("PRAGMA auto_vacuum").fetchone()[0] == 0 and t2.reclaim() == 0   # eksisterende fil røres ikke
    finally:
        t2.close()


# ====================================================================== reviewer-rettelser (NY-5)
def hour_row(tdb, ts):
    return tdb._conn.execute("SELECT n, vmax, vmin FROM rollup_1h WHERE ts = ?", (ts,)).fetchall()


def test_sent_punkt_under_vandmaerket_rulles_op_foer_det_kan_slettes(tdb):
    """KRITISK: et rå punkt (fx genlagt efter 'database is locked') med ts < vandmærket må hverken forsvinde ved oprydning
    eller mangle i rollup."""
    fill(tdb, "A", BASE, BASE + 2 * D, every=60.0)
    tdb.rollup(BASE + D + 1800)                                       # vandmærket står ved BASE + 1 døgn
    assert wm_of(tdb)[1] == BASE + D
    tdb.insert_many([("A", BASE + D - 30, 999.0)])                    # sen top, før vandmærket
    assert wm_of(tdb)[1] == BASE + D - H        # sænket i samme transaktion (til timen)
    assert tdb._wm[1] == BASE + D - H                                 # og i hukommelsen
    # oprydning før opruldningen: den sene top må ikke slettes
    tdb.purge_before(BASE + D, rolled_only=True)
    assert tdb._conn.execute("SELECT COUNT(*) FROM samples WHERE value = 999").fetchone()[0] == 1
    tdb.rollup(BASE + D + 1800)
    assert hour_row(tdb, BASE + D - H)[0][1] == 999.0                 # toppen er med i timeraekken (max)
    assert tdb._conn.execute("SELECT MAX(vmax) FROM rollup_10m WHERE ts = ?", (BASE + D - 600,)).fetchone()[0] == 999.0
    tdb.rollup(BASE + D + 2 * H)                                       # vandmærket videre: punktet er nu mere end 360 s bagved
    tdb.purge_before(BASE + D, rolled_only=True)
    assert tdb._conn.execute("SELECT COUNT(*) FROM samples WHERE value = 999").fetchone()[0] == 0   # slettet først NU
    assert hour_row(tdb, BASE + D - H)[0][1] == 999.0                 # …og bevaret i rollup


def test_insert_foer_ny_taeller_ingen_vandmaerke_for_nye_tags_eller_nyere_punkter(tdb):
    tdb.insert_many([("A", BASE, 1.0)])                               # intet vandmærke endnu: intet at sænke
    assert not table(tdb, "rollup_state") and tdb._wm == {}
    fill(tdb, "A", BASE, BASE + 2 * D, every=600.0)
    tdb.rollup(BASE + D + 1800)
    mark = wm_of(tdb)[1]
    tdb.insert_many([("A", BASE + 2 * D + 5, 2.0)])                   # nyere end vandmærket: uændret
    assert wm_of(tdb)[1] == mark


def test_sent_punkt_der_kommer_midt_i_en_portion_gaar_ikke_tabt(tdb, monkeypatch):
    """Læsningen i en portion sker uden lås: et punkt, der lander før skrivningen, må ikke ligge uden for vandmærket bagefter."""
    from app.storage import trends_db as mod
    fill(tdb, "A", BASE, BASE + 3 * H, every=60.0)
    real = mod.compute_rollup
    fired = {"n": 0}

    def late(*a, **kw):
        out = real(*a, **kw)
        if not fired["n"]:
            fired["n"] = 1
            tdb.insert_many([("A", BASE + 100.5, 777.0)])             # lander efter læsningen, før skrivningen
        return out

    monkeypatch.setattr(mod, "compute_rollup", late)
    tdb.rollup(BASE + 3 * H, budget_s=30)
    assert hour_row(tdb, BASE)[0][1] == 777.0                         # portionen blev regnet om, toppen er med
    assert wm_of(tdb)[1] >= BASE + 2 * H


def test_mal_for_opruldning_er_hoejst_nu_minus_2_timer(tdb):
    now = time.time()
    fill(tdb, "A", now - 6 * H, now, every=60.0)
    res = tdb.rollup(now + 10 * D, budget_s=30)                       # urimeligt mål: begrænses til nu − 2 t
    assert res["complete"]
    assert wm_of(tdb)[1] <= floor_hour(now - 2 * H) + 1


def test_oprydning_sletter_ikke_foer_before_punktet_er_brugt(tdb):
    fill(tdb, "A", BASE, BASE + 2 * D, every=300.0)
    tdb.rollup(BASE + D, budget_s=30)                                  # vandmærke BASE + 1 døgn
    tdb.purge_before(BASE + 2 * D, rolled_only=True)
    oldest = tdb.stats()["A"]["oldest"]
    assert BASE + D - 360 <= oldest < BASE + D                          # sidste rå punkter før vandmærket bevares (hold ≤ 6 min)


def test_konflikt_bevarer_toppe_og_den_raekke_der_daekker_mest(tdb):
    up = "rollup_10m"
    from app.storage.trends_db import _ROLLUP_UPSERT
    sql = _ROLLUP_UPSERT.format(t=up)
    tdb._conn.execute(sql, (1, 600, 5, 300.0, 1.0, 99.0, 10.0, 7.0))        # gammel: top 99
    tdb._conn.execute(sql, (1, 600, 3, 120.0, 4.0, 50.0, 20.0, 9.0))        # mindre dækning, lavere max, højere min
    row = tdb._conn.execute(f"SELECT n, dur, vmin, vmax, vavg, vlast FROM {up}").fetchone()
    assert row == (5, 300.0, 1.0, 99.0, 10.0, 7.0)                          # toppe bevaret; gammel række dækker mest
    tdb._conn.execute(sql, (1, 600, 8, 600.0, 0.5, 60.0, 30.0, 11.0))       # mere dækning: nyt gennemsnit, men max bevares
    row = tdb._conn.execute(f"SELECT n, dur, vmin, vmax, vavg, vlast FROM {up}").fetchone()
    assert row == (8, 600.0, 0.5, 99.0, 30.0, 11.0)
    tdb._conn.execute(sql, (1, 600, 1, 700.0, None, None, None, None))      # hul-række med NULL: min/max slettes ikke
    assert tdb._conn.execute(f"SELECT vmin, vmax FROM {up}").fetchone() == (0.5, 99.0)


def test_flet_bevarer_toppe_og_afviser_forkerte_typer(tmp_path):
    a = TrendDatabase(tmp_path / "a.db")
    b = TrendDatabase(tmp_path / "b.db")
    try:
        fill(a, "A", BASE, BASE + 2 * D, every=60.0, value=lambda t: 5.0)
        a.rollup(BASE + 2 * D, budget_s=60)
        # b har samme time med en højere top (fx fra en anden kopi)
        b.insert_many([("A", BASE + 100, 5.0)])
        b._conn.execute("INSERT INTO rollup_1h(tag_id, ts, n, dur, vmin, vmax, vavg, vlast) VALUES (1, ?, 1, 10.0, 5.0, 80.0, 5.0, 5.0)",
                        (int(BASE),))
        snap = tmp_path / "snap.db"
        a.snapshot(snap)
        # en ondsindet/ødelagt fil: tekst i tal-kolonner og et punkt med tekst som tidspunkt
        con = sqlite3.connect(snap)
        con.execute("INSERT INTO samples VALUES (1, 'sent', 3.0)")
        con.execute("UPDATE samples SET value = 'tekst' WHERE ts = ?", (BASE + 600,))
        con.execute("UPDATE rollup_1h SET vavg = 'x', vmax = 'y' WHERE ts = ?", (int(BASE + H),))
        con.commit()
        con.close()
        b.merge_from(snap)
        assert hour_row(b, int(BASE))[0][1] == 80.0                       # b's top bevaret ved konflikt
        assert b._conn.execute("SELECT typeof(value) FROM samples WHERE ts = ?", (BASE + 600,)).fetchone()[0] == "null"
        assert b._conn.execute("SELECT COUNT(*) FROM samples WHERE typeof(ts) != 'real'").fetchone()[0] == 0
        assert b._conn.execute("SELECT typeof(vavg), typeof(vmax) FROM rollup_1h WHERE ts = ?", (int(BASE + H),)).fetchone() == ("null", "null")
    finally:
        a.close()
        b.close()


def test_raekketaelling_holder_ikke_laeselaasen(tdb):
    fill(tdb, "A", BASE, BASE + 2 * D, every=60.0)
    tdb.rollup(BASE + 2 * D, budget_s=60)
    with tdb._rlock:                    # (hvis tællingen brugte _rlock, ville den hænge her)
        info = tdb.rollup_info()
        assert tdb.rollup_count_before(BASE + D, BASE + D) == (sum(1 for r in table(tdb, "rollup_10m") if r[1] < BASE + D),
                                                                sum(1 for r in table(tdb, "rollup_1h") if r[1] < BASE + D))
    assert info["rows_10m"] == len(table(tdb, "rollup_10m")) and info["bytes_1h"] == info["rows_1h"] * 59


def test_stoette_gammelt_punkt_giver_ingen_hul_i_vandmaerke_graensen(tdb):
    """Grænsen mellem rollup og rå er vandmærket, ikke den ældste rå måling: et enkelt gammelt rå punkt giver intet hul."""
    fill(tdb, "A", BASE, BASE + 40 * D, every=300.0)
    cut = BASE + 10 * D
    tdb.rollup(cut + D, budget_s=60)
    tdb.purge_before(cut, rolled_only=True)
    # et enkelt gammelt punkt midt i den rullede periode (indsat direkte, uden at røre vandmærket)
    tdb._conn.execute("INSERT INTO samples VALUES (1, ?, 10.0)", (BASE + 9.5 * D + 17,))
    pts, src = tdb.series_ex("A", BASE, BASE + 20 * D, 10800.0)
    assert src == ["1h", "raw"]
    xs = [p[0] for p in pts]
    assert all(b - a <= 2 * 10800.0 + 1 for a, b in zip(xs, xs[1:]))                      # ingen huller (< 2 spand imellem punkter)
    assert all(p[1] == pytest.approx(10.0) for p in pts)                                  # og ingen dobbeltvægt


def test_taeller_med_blandet_kilde(tdb):
    fill(tdb, "E", BASE, BASE + 10 * D, every=60.0, value=lambda t: (t - BASE) / 60.0)
    tdb.rollup(BASE + 5 * D + D, budget_s=120)                       # vandmærke BASE + 6 døgn
    tdb.purge_before(BASE + 5 * D, rolled_only=True)                  # rå ældre end 5 døgn (−360 s) slettet
    start, end = BASE, BASE + 9 * D
    step = (end - start) / 72                                         # 3 timer pr. spand → timerækker + rå
    pts, src = tdb.series_ex("E", start, end, step, counter=True)
    assert src == ["1h", "raw"]
    vals = [p[1] for p in pts]
    assert all(b >= a for a, b in zip(vals, vals[1:]))                # tælleren er ikke-aftagende i hele grafen
    k = int((BASE + 2 * D + 1.5 * H - start) // step)                  # et rullet spand: tællerens sidste værdi i spandet
    avg_pts, _ = tdb.series_ex("E", start, end, step, counter=False)
    assert pts[k][1] > avg_pts[k][1]                                   # sidste værdi > gennemsnit i et rullet spand
    j = int((BASE + 8 * D - start) // step)                            # et rå spand: uændret (gennemsnit)
    assert pts[j][1] == pytest.approx(avg_pts[j][1])
    # spandet, hvor kilderne mødes (vandmærket BASE + 6 d): fortsætter stigende
    w = int((BASE + 6 * D - start) // step)
    assert pts[w + 1][1] > pts[w - 1][1]


def test_permanent_fejlende_opruldning_bevarer_raa_og_giver_advarsel(tmp_path, valid_clock, monkeypatch):
    tdb = TrendDatabase(tmp_path / "t.db")
    try:
        now = BASE + 40 * D
        fill(tdb, "A", BASE, now, every=300.0)
        rec = TrendRecorder(_Mgr(), tdb, retention_days=10)
        rec.clock = Clock(floor=0)

        def boom(*a, **kw):
            raise sqlite3.OperationalError("disk I/O error")

        monkeypatch.setattr(tdb, "rollup", boom)
        for _ in range(3):
            rec.purge(now)
        assert tdb.stats()["A"]["samples"] == 40 * 288                     # intet rå slettet uden rollup
        assert rec.rollup_status["errors"] == 3 and "disk I/O" in rec.rollup_status["last_error"]
        from app.services import health
        probs = health.assess({"trends": {"rollup": dict(rec.rollup_status)}})["problems"]
        assert any(p.get("code") == "trend_rollup" and "disk I/O" in p["message"] for p in probs)
        # og en rest > 2 døgn giver også en advarsel
        probs = health.assess({"trends": {"rollup": {"lag_s": 3 * D, "last_error": ""}}})["problems"]
        assert any(p.get("code") == "trend_rollup" and "bagud" in p["message"] for p in probs)
        probs = health.assess({"trends": {"rollup": {"lag_s": 3600.0, "last_error": ""}}})["problems"]
        assert not any(p.get("code") == "trend_rollup" for p in probs)
    finally:
        tdb.close()


def test_saenket_retention_sletter_ikke_ud_over_vandmaerket(tmp_path, valid_clock, monkeypatch):
    from app.services import trends as tr
    tdb = TrendDatabase(tmp_path / "t.db")
    try:
        now = BASE + 60 * D
        fill(tdb, "A", BASE, now, every=300.0)
        tdb.rollup(BASE + 20 * D, budget_s=60)                                # kun 20 døgn rullet op
        rec = TrendRecorder(_Mgr(), tdb, retention_days=30)
        rec.clock = Clock(floor=0)
        rec.retention_days = 2                                                # sænket fra 30 til 2 døgn (nu er afskæringen langt efter vandmærket)
        monkeypatch.setattr(tr, "ROLLUP_BUDGET_S", 0.0)                       # opruldningen når ikke at hente ind i denne kørsel
        rec.purge(now)
        oldest = tdb.stats()["A"]["oldest"]
        assert BASE + 20 * D - 360 <= oldest < BASE + 20 * D                   # intet slettet ud over vandmærket
        monkeypatch.setattr(tr, "ROLLUP_BUDGET_S", 60.0)
        rec.purge(now)                                                         # med tid: rulles op, derefter slettet
        assert tdb.stats()["A"]["oldest"] >= now - 2 * D - 300
    finally:
        tdb.close()


def test_forældreløse_raekker_ryddes(tdb):
    fill(tdb, "A", BASE, BASE + 2 * D)
    tdb.rollup(BASE + 2 * D, budget_s=60)
    tdb._conn.execute("INSERT INTO rollup_1h VALUES (99, 1000, 1, 1.0, 1.0, 1.0, 1.0, 1.0)")
    tdb._conn.execute("INSERT INTO rollup_10m VALUES (98, 1000, 1, 1.0, 1.0, 1.0, 1.0, 1.0)")
    tdb._conn.execute("INSERT INTO rollup_state(tag_id, done_ts) VALUES (97, 5.0)")
    keep = (len(table(tdb, "rollup_10m")), len(table(tdb, "rollup_1h")))
    assert tdb.cleanup_orphans() == 3
    assert (len(table(tdb, "rollup_10m")), len(table(tdb, "rollup_1h"))) == (keep[0] - 1, keep[1] - 1)
    assert wm_of(tdb).keys() == {1} and tdb._wm.keys() == {1}


def test_miljoevariabler_for_rollup_er_begraenset(monkeypatch):
    from app import config, envcheck
    assert envcheck.RANGES["SCADA_TREND_ROLLUP_10M_DAYS"] == config.ROLLUP_10M_LIMITS == tuple(sysconfig.TREND_LIMITS["rollup_10m_days"][:2])
    assert envcheck.RANGES["SCADA_TREND_ROLLUP_HOUR_DAYS"] == config.ROLLUP_HOUR_LIMITS == tuple(sysconfig.TREND_LIMITS["rollup_hour_days"][:2])
    for name, bad in (("SCADA_TREND_ROLLUP_10M_DAYS", "0"), ("SCADA_TREND_ROLLUP_10M_DAYS", "-5"), ("SCADA_TREND_ROLLUP_HOUR_DAYS", "inf"),
                      ("SCADA_TREND_ROLLUP_HOUR_DAYS", "nan"), ("SCADA_TREND_ROLLUP_HOUR_DAYS", "99999")):
        errors, _ = envcheck.check_environ({name: bad})
        assert errors and "dage" in errors[0], (name, bad)
        monkeypatch.setenv(name, bad)
        with pytest.raises(ValueError):
            config.Settings()
        monkeypatch.delenv(name)
    assert envcheck.check_environ({"SCADA_TREND_ROLLUP_10M_DAYS": "365"}) == ([], [])
    assert config.Settings().trend_rollup_10m_days == 365.0


def test_retention_for_raa_data_er_mindst_2_dage():
    with pytest.raises(ServiceError, match="mellem"):
        sysconfig.validate_trend_settings({**GOOD, "retention_days": 1})
    assert sysconfig.validate_trend_settings({**GOOD, "retention_days": 2})["retention_days"] == 2.0


def test_kortere_rollup_opbevaring_kraever_bekraeftelse_og_auditeres(client, valid_clock):
    rec = client.app.state.trend_recorder
    tdb = client.app.state.trend_db
    now = time.time()
    # 1 år gammel nedsamplet historik (kun rollup, som i drift) for et tag
    tdb.insert_many([("A", now - 400 * D, 1.0)])
    rows = [(1, int(floor_hour(now - 300 * D) + i * 600), 1, 600.0, 1.0, 2.0, 1.5, 1.5) for i in range(500)]
    tdb._conn.executemany("INSERT INTO rollup_10m VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
    tdb._conn.execute("DELETE FROM samples")
    body = {"retention_days": 30, "flush_s": 5, "energy_days": 400, "rollup_10m_days": 30, "rollup_hour_days": 1825}
    imp = client.get("/api/system/config/trends/impact?rollup_10m_days=30&rollup_hour_days=1825").json()
    assert imp["rows_10m"] == 500 and imp["rows_1h"] == 0 and imp["bytes"] == 500 * 59
    r = client.put("/api/system/config/trends", json=body)                          # uden bekræftelse
    assert r.status_code == 409 and "500" in r.json()["error"] and "bekræft" in r.json()["error"]
    assert rec.rollup_10m_days == 365.0                                              # intet ændret
    r = client.put("/api/system/config/trends", json={**body, "confirm_rollup_delete": True})
    assert r.status_code == 200 and rec.rollup_10m_days == 30.0
    # en ikke-sænkning kræver intet
    assert client.put("/api/system/config/trends", json={**body, "rollup_10m_days": 40}).status_code == 200
    # selve sletningen (oprydningen) auditeres med antal rækker
    rec.rollup_10m_days = 30.0
    rec.clock = Clock(floor=0)
    rec._ref = None
    rec.purge(now)
    log = client.get("/api/audit").json()
    entries = log["entries"] if isinstance(log, dict) else log
    ev = [e for e in entries if e["action"] == "trend.rollup.purge"]
    assert ev and ev[0]["detail"]["rows_10m"] == 500
    assert not table(tdb, "rollup_10m")


# ====================================================================== reviewer runde 2 (NY-5)
class _HookLock:
    """Pakker en lås ind og kører `hook` én gang lige efter den første frigivelse (uden for låsen)."""

    def __init__(self, real, hook):
        self._real, self._hook, self._fired = real, hook, False

    def __enter__(self):
        self._real.acquire()
        return self

    def __exit__(self, *exc):
        self._real.release()
        if not self._fired:
            self._fired = True
            self._hook()


def test_oprydning_laeser_vandmaerket_i_samme_saetning_som_sletningen(tdb):
    """KRITISK: et vandmærke, der sænkes mellem oprydningens opslag og selve sletningen, må ikke koste punkter."""
    fill(tdb, "A", BASE, BASE + 2 * D, every=60.0)
    tdb.rollup(BASE + D + 1800)                                        # vandmærke BASE + 1 døgn
    real = tdb._lock
    tdb._lock = _HookLock(real, lambda: tdb.insert_many([("A", BASE + D - 30, 999.0)]))   # sent punkt lige efter opslaget
    try:
        tdb.purge_before(BASE + D + 2 * H, rolled_only=True)
    finally:
        tdb._lock = real
    assert tdb._conn.execute("SELECT COUNT(*) FROM samples WHERE value = 999").fetchone()[0] == 1   # ikke slettet


def test_to_processer_paa_samme_fil_sent_punkt_taber_ikke(tmp_path):
    """ADVARSEL: `scada-maint` flytter vandmærket i databasen, mens tjenestens cache står for lavt."""
    NOW = BASE + 10 * D
    svc = TrendDatabase(tmp_path / "t.db")
    try:
        svc.insert_many([("a", BASE + i * 60, 10.0) for i in range(int(9 * D / 60))])
        svc.rollup(BASE + 2 * D, now=NOW)                               # tjenestens vandmærke og cache: BASE + 2 døgn
        maint = TrendDatabase(tmp_path / "t.db")                         # anden proces/forbindelse
        maint.rollup(BASE + 6 * D, now=NOW)
        maint.close()
        assert svc._wm[1] == BASE + 2 * D and wm_of(svc)[1] == BASE + 6 * D        # cachen er forældet
        svc.insert_many([("a", BASE + 4 * D - 30, 999.0)])              # sent punkt mellem cache og databasens vandmærke
        assert wm_of(svc)[1] == BASE + 4 * D - H                         # databasen er sænket (ikke kun cachen)
        svc.rollup(BASE + 6 * D, now=NOW)
        assert svc._conn.execute("SELECT MAX(vmax) FROM rollup_1h").fetchone()[0] == 999.0
        svc.rollup(BASE + 6 * D + 2 * H, now=NOW)
        svc.purge_before(BASE + 6 * D, rolled_only=True)
        assert svc._conn.execute("SELECT COUNT(*) FROM samples WHERE value = 999").fetchone()[0] == 0
        assert svc._conn.execute("SELECT MAX(vmax) FROM rollup_1h").fetchone()[0] == 999.0
    finally:
        svc.close()


def test_chunk_med_forkert_vandmaerke_skriver_intet(tdb):
    """Betinget skrivning: er vandmærket ændret af en anden, rulles tilbage og intet skrives."""
    fill(tdb, "A", BASE, BASE + 3 * H, every=60.0)
    tdb.rollup(BASE + 2 * H, now=BASE + 10 * D)
    before = (table(tdb, "rollup_10m"), table(tdb, "rollup_1h"), wm_of(tdb))
    res = tdb._rollup_chunk(1, BASE, BASE + H, 360.0)                    # forventer vandmærke BASE, men det er BASE + 2 t
    assert res == (0, 0.0, BASE + 2 * H)
    assert (table(tdb, "rollup_10m"), table(tdb, "rollup_1h"), wm_of(tdb)) == before


def test_tag_uden_vandmaerke_er_beskyttet_under_foerste_portion(tdb, monkeypatch):
    """ADVARSEL: et rå punkt, der lander FØR første portion (intet vandmærke at sænke), må ikke ende uden for opruldningen."""
    from app.storage import trends_db as mod
    fill(tdb, "A", BASE + 5 * H, BASE + 8 * H, every=60.0)
    real = mod.compute_rollup
    fired = {"n": 0}

    def late(*a, **kw):
        out = real(*a, **kw)
        if not fired["n"]:
            fired["n"] = 1
            tdb.insert_many([("A", BASE + H + 5, 555.0)])                # ældre end tagets første time; ingen tilstand endnu
        return out

    monkeypatch.setattr(mod, "compute_rollup", late)
    assert not table(tdb, "rollup_state")
    tdb.rollup(BASE + 8 * H, budget_s=30, now=BASE + 10 * D)
    assert hour_row(tdb, BASE + H)[0][1] == 555.0                         # med i rollup
    assert wm_of(tdb)[1] == BASE + 8 * H
    tdb.rollup(BASE + 9 * H, budget_s=30, now=BASE + 10 * D)
    tdb.purge_before(BASE + 9 * H, rolled_only=True)
    assert tdb._conn.execute("SELECT COUNT(*) FROM samples WHERE value = 555").fetchone()[0] == 0   # slettet først efter opruldning


def test_stor_flet_giver_ingen_tomme_portioner_huller_eller_falsk_rest(tmp_path):
    NOW = BASE + 60 * D
    a = TrendDatabase(tmp_path / "a.db")
    b = TrendDatabase(tmp_path / "b.db")
    try:
        # b: lokale data 5-40 døgn, rullet op til døgn 30 (rå ældre end 30 slettet) → højeste vandmærke = døgn 30
        fill(b, "A", BASE + 5 * D, BASE + 40 * D, every=300.0)
        b.rollup(BASE + 30 * D, now=NOW)
        b.purge_before(BASE + 30 * D, rolled_only=True)
        high = BASE + 30 * D
        # a: nogle få gamle rå punkter fra døgn 1 (fx en gammel kopi) — flettes ind og sænker vandmærket langt tilbage
        a.insert_many([("A", BASE + D + i * 600, 7.0) for i in range(6)])
        snap = tmp_path / "snap.db"
        a.snapshot(snap)
        b.merge_from(snap)
        assert wm_of(b)[1] == BASE + D                                   # vandmærket sænket (mange døgn)
        # grafer: grænsen er det HØJESTE vandmærke → rollup er stadig brugt for døgn 5-30 (ingen hul), rå fra døgn 30
        pts, src = b.series_ex("A", BASE + 5 * D, BASE + 40 * D, 10800.0)
        assert src == ["1h", "raw"]
        xs = [p[0] for p in pts]
        assert all(y - x <= 2 * 10800.0 + 1 for x, y in zip(xs, xs[1:]))
        # Status: resten måles over det højeste vandmærke — genrulning af den sænkede periode er ikke "bagud"
        res = b.rollup(high, budget_s=0.0, now=NOW)
        assert res["lag_s"] == 0.0
        # den sænkede strækning rulles op uden et utal af tomme portioner (6 punkter, så ~29 døgn uden data springes over)
        res = b.rollup(high, budget_s=60, now=NOW)
        assert res["complete"] and res["chunks"] <= 4
        assert wm_of(b)[1] == high and b._conn.execute("SELECT high_ts FROM rollup_state").fetchone()[0] == high
        assert hour_row(b, int(BASE + D))                               # de flettede punkter er rullet op
    finally:
        a.close()
        b.close()


def test_eksisterende_rollup_state_faar_high_ts_ved_aabning(tmp_path):
    path = tmp_path / "t.db"
    t = TrendDatabase(path)
    fill(t, "A", BASE, BASE + D, every=300.0)
    t.rollup(BASE + D, now=BASE + 10 * D)
    t._conn.execute("ALTER TABLE rollup_state DROP COLUMN high_ts")      # som en fil fra før kolonnen
    t.close()
    t2 = TrendDatabase(path)
    try:
        assert t2._conn.execute("SELECT done_ts, high_ts FROM rollup_state").fetchone() == (BASE + D, BASE + D)
    finally:
        t2.close()


# ====================================================================== reviewer runde 3 (NY-5)
def _spike_db(tdb, spike_at):
    """Raa data 40 døgn (10.0 hvert 5. min) + én top; rullet op til afskæring (døgn 30) + 1 døgn, rå ældre end døgn 30 slettet."""
    fill(tdb, "A", BASE, BASE + 40 * D, every=300.0)
    tdb.insert_many([("A", spike_at, 999.0), ("A", spike_at + 30, 10.0)])
    cut = BASE + 30 * D
    tdb.rollup(cut + D, budget_s=120, now=BASE + 60 * D)
    tdb.purge_before(cut, rolled_only=True)
    return cut


def test_vandmaerker_i_fremtiden_goer_ikke_graferne_tomme(tdb):
    fill(tdb, "A", BASE, BASE + 3 * D, every=300.0)
    tdb.rollup(BASE + D, now=BASE + 10 * D)
    far = time.time() + 30 * D                                             # et ur, der stod en måned for langt fremme
    tdb._conn.execute("UPDATE rollup_state SET high_ts = ?, raw_from = ?", (far, far))
    pts, src = tdb.series_ex("A", BASE, BASE + 3 * D, 3600.0)
    assert src == ["raw"] and pts and all(p[1] == 10.0 for p in pts)      # værdier i fremtiden = "intet slettet" → kun rå
    # oprydningen og opruldningen retter værdierne (aldrig i fremtiden)
    tdb.purge_before(BASE + D, rolled_only=True)
    raw_from, high = tdb._conn.execute("SELECT raw_from, high_ts FROM rollup_state").fetchone()
    assert raw_from <= time.time() and raw_from == BASE + D - 360
    tdb._conn.execute("UPDATE rollup_state SET high_ts = ?", (far,))
    tdb.rollup(BASE + 2 * D, now=BASE + 10 * D)
    assert tdb._conn.execute("SELECT high_ts FROM rollup_state").fetchone()[0] <= time.time() + 1


def test_skel_mellem_timer_og_10_minuts_raekker_giver_intet_hul(tdb):
    _spike_db(tdb, BASE + 20 * D + 7 * H)
    tdb.purge_rollup(BASE + 10 * D + 3000, 0)                              # ældste 10-minuts-række midt i en time
    start, end = BASE + 9 * D, BASE + 12 * D
    pts, src = tdb.series_ex("A", start, end, (end - start) / 600)         # spand på 7 min: 10-minuts-niveau foretrækkes
    assert src == ["1h", "10m"]
    # timen BASE + 10 d (som den ældste 10-minuts-række ligger i) er dækket af en timerække: intet hul
    assert any(abs(p[0] - (BASE + 10 * D + 1800)) <= 432 for p in pts)


def test_periode_der_slutter_midt_i_en_rullet_time_mister_ikke_sidste_raekke(tdb):
    spike = BASE + 10 * D + 610
    _spike_db(tdb, spike)
    start, end = BASE + 7 * D, BASE + 10 * D + 1800                        # slutter 30 min inde i timen med toppen
    pts, src = tdb.series_ex("A", start, end, (end - start) / 36)           # spand ≥ 2 timer → timerækker
    assert src == ["1h"] and max(p[3] for p in pts) == 999.0


@pytest.mark.parametrize("minute", [0, 3, 54, 57, 59])
def test_rollup_er_uafhaengig_af_klokkeslet_inden_for_timen(tdb, minute):
    """Hold (6 min) går ind i næste time ved minut 54-59: antal timerækker følger data, ikke tilfældige klokkeslæt."""
    t = BASE + 5 * D + minute * 60
    tdb.insert_many([("A", t, 1.0), ("A", BASE + 9 * D, 2.0)])
    tdb.rollup(BASE + 8 * D, now=BASE + 20 * D)
    expected = {int(floor_hour(t))} | ({int(floor_hour(t + 359))} if floor_hour(t + 359) != floor_hour(t) else set())
    assert {r[1] for r in table(tdb, "rollup_1h")} == expected


def test_forget_async_rydder_buffer_og_database_uden_at_blokere(tdb):
    import asyncio
    fill(tdb, "A", BASE, BASE + D, every=300.0)
    tdb.rollup(BASE + D, now=BASE + 10 * D)
    rec = TrendRecorder(_Mgr(), tdb)
    rec._buffer = [("A", 1.0, 1.0), ("B", 2.0, 2.0)]
    assert asyncio.run(rec.forget_async("A")) == 288
    assert rec._buffer == [("B", 2.0, 2.0)]
    assert "A" not in tdb.stats() and not table(tdb, "rollup_1h") and not table(tdb, "rollup_state")
