"""NY-6: drifts- og driftstidsrapporter — driftstimer/starter/kørselslængder ved huller og kanter, rollup som kilde, analog
min/max/gennemsnit, alarmtal, adgang (scope), CSV-injektion, loft."""

import time
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.services.auth import CurrentUser
from app.services.energy import TZ
from app.services.errors import ServiceError
from app.services.reports import (Grid, ReportService, analog_stats, hold_segments, resolve_range,
                                  runtime_stats)
from app.storage.trends_db import TrendDatabase

H = 3600.0
D = 86400.0
BASE = 1_700_000_000.0 - (1_700_000_000.0 % H)   # hel time (UTC)
ADMIN_PW = "test-admin-pw-1"


def hist(rows, before=None, raw_from=None, rollup=None):
    return {"raw_from": rows[0][0] if raw_from is None and rows else (raw_from or 0.0), "before": before, "rows": rows,
            "rollup": rollup or [], "truncated": False}


def samples(on_intervals, start, end, keepalive=300.0):
    """Opsamlerens rækker: ved hver ændring og hvert `keepalive`. sekund (værdien er 1 inden for et til-tidsrum)."""
    times = {start + k * keepalive for k in range(int((end - start) // keepalive) + 1) if start + k * keepalive <= end}
    for a, b in on_intervals:
        times.update((a, b))
    return [(t, 1.0 if any(a <= t < b for a, b in on_intervals) else 0.0) for t in sorted(t for t in times if start <= t <= end)]


def grid2():
    return Grid([(BASE, BASE + D), (BASE + D, BASE + 2 * D)])


# ------------------------------------------------------------------ rå punkter: driftstid
def test_runtime_raw_hours_starts_longest_shortest():
    on = [(BASE + 1 * H, BASE + 3 * H), (BASE + 5 * H, BASE + 5 * H + 1800)]
    r = runtime_stats(hist(samples(on, BASE, BASE + 2 * D)), grid2(), BASE + 2 * D)
    b0, b1 = r["buckets"]
    assert b0["on_s"] == pytest.approx(2 * H + 1800, abs=1) and b0["starts"] == 2
    assert b0["longest_s"] == pytest.approx(2 * H, abs=1) and b0["shortest_s"] == pytest.approx(1800, abs=1)
    assert b1["on_s"] == 0 and b1["starts"] == 0 and b1["longest_s"] is None
    assert r["totals"]["starts"] == 2 and r["source"] == ["raw"] and r["precision_s"] == 0
    assert r["totals"]["coverage"] == pytest.approx(1.0, abs=0.01)


def test_run_across_midnight_counts_start_in_first_period_and_hours_in_both():
    on = [(BASE + 23 * H, BASE + D + 2 * H)]
    r = runtime_stats(hist(samples(on, BASE, BASE + 2 * D)), grid2(), BASE + 2 * D)
    b0, b1 = r["buckets"]
    assert (b0["starts"], b1["starts"]) == (1, 0)
    assert b0["on_s"] == pytest.approx(1 * H, abs=1) and b1["on_s"] == pytest.approx(2 * H, abs=1)
    assert b0["longest_s"] == pytest.approx(3 * H, abs=1) and b1["longest_s"] is None    # hele kørslen hører til startperioden


def test_run_in_progress_at_period_start_is_no_start():
    """Kører ved periodens start (værdien holdes ind fra før): timerne tæller, men det er ingen start og ingen kørselslængde."""
    rows = samples([(BASE - H, BASE + H)], BASE, BASE + D)
    r = runtime_stats(hist(rows, before=(BASE - 100.0, 1.0), raw_from=BASE), grid2(), BASE + D)
    assert r["buckets"][0]["on_s"] == pytest.approx(H, abs=1)
    assert r["buckets"][0]["starts"] == 0 and r["buckets"][0]["longest_s"] is None


def test_start_right_after_stopped_before_period_is_a_start():
    rows = [(BASE + 120.0, 1.0), (BASE + 420.0, 1.0), (BASE + 720.0, 0.0)]
    r = runtime_stats(hist(rows, before=(BASE - 100.0, 0.0), raw_from=BASE), grid2(), BASE + D)
    assert r["buckets"][0]["starts"] == 1 and r["buckets"][0]["longest_s"] == pytest.approx(600.0, abs=1)


def test_gap_ends_run_and_is_not_counted_as_running_or_as_start():
    """En hul (ingen punkter længere end holdet) tæller hverken som kørende eller stoppet; efter hullet er en 'til' ingen set start."""
    rows = [(BASE, 0.0), (BASE + 300, 1.0), (BASE + 600, 1.0),            # start ved +300, holdes til +960 (600 + 360)
            (BASE + 3 * H, 1.0), (BASE + 3 * H + 300, 0.0)]              # hullet +960 … +3 timer; "til" efter hullet = ingen start
    r = runtime_stats(hist(rows), grid2(), BASE + D)
    b = r["buckets"][0]
    assert b["starts"] == 1
    assert b["on_s"] == pytest.approx((960 - 300) + 300, abs=1)
    assert b["longest_s"] == pytest.approx(660, abs=1)                    # kun kørslen med set start
    assert b["known_s"] < D                                                # datadækning < 100 %
    assert r["totals"]["coverage"] < 0.1


def test_null_sample_is_a_gap_not_a_stop():
    rows = [(BASE, 1.0), (BASE + 100, None), (BASE + 200, 1.0)]
    r = runtime_stats(hist(rows), grid2(), BASE + D)
    assert r["buckets"][0]["on_s"] == pytest.approx(100 + 360, abs=1)
    assert r["buckets"][0]["starts"] == 0


def test_in_progress_run_is_measured_to_now_and_future_is_none():
    now = BASE + 2 * H
    rows = samples([(BASE + H, BASE + 5 * H)], BASE, now)
    r = runtime_stats(hist(rows), grid2(), now)
    assert r["buckets"][0]["on_s"] == pytest.approx(H, abs=400)          # højst holdet ud over sidste punkt, aldrig forbi nu
    assert r["buckets"][0]["starts"] == 1 and r["buckets"][1]["on_s"] is None and r["buckets"][1]["starts"] is None


def test_no_data_gives_none_not_zero():
    r = runtime_stats(hist([]), grid2(), BASE + 2 * D)
    assert r["buckets"][0]["on_s"] is None and r["totals"]["on_s"] is None and r["totals"]["starts"] is None
    assert r["source"] == []


def test_hold_segments_clip_and_end():
    segs = list(hold_segments((BASE - 50, 5.0), [(BASE + 100, 6.0)], BASE, BASE + 1000))
    assert segs == [(BASE, BASE + 100, 5.0), (BASE + 100, BASE + 460, 6.0)]
    assert list(hold_segments(None, [(BASE, 1.0)], BASE, BASE + 100)) == [(BASE, BASE + 100, 1.0)]


# ------------------------------------------------------------------ rollup som kilde (rækker: ts, dur, avg, min, max, last)
def row(ts, dur, avg, vmin, vmax, last):
    return (int(ts), dur, avg, vmin, vmax, last)


def test_runtime_from_rollup_rows_hours_exact_starts_are_a_minimum():
    rows = [row(BASE, 600, 0.5, 0, 1, 1),           # start i rækken (stop → kør set inden for rækken)
            row(BASE + 600, 600, 1.0, 1, 1, 1),     # kører hele rækken
            row(BASE + 1200, 600, 0.5, 0, 1, 0)]    # stopper i rækken
    r = runtime_stats(hist([], raw_from=BASE, rollup=[("10m", 600.0, rows)]), grid2(), BASE + D)
    b = r["buckets"][0]
    assert b["on_s"] == pytest.approx(1200) and b["starts"] == 1 and b["longest_s"] == pytest.approx(1200)
    assert b["approx"] is True and r["source"] == ["10m"] and r["precision_s"] == 600
    assert r["totals"]["longest_s"] == pytest.approx(1200)


def test_rollup_start_after_known_stop_and_several_starts_in_one_row_count_as_one():
    rows = [row(BASE, 600, 0.0, 0, 0, 0),
            row(BASE + 600, 600, 0.5, 0, 1, 1),     # stop → (stop, kør, stop, kør?): kun én start kan ses
            row(BASE + 1200, 600, 0.5, 0, 1, 0)]    # kører og stopper i rækken: kørsel uden for en række-grænse
    r = runtime_stats(hist([], raw_from=BASE, rollup=[("10m", 600.0, rows)]), grid2(), BASE + D)
    assert r["buckets"][0]["starts"] == 1               # (anden række: stoppet før, kørende → stoppet = ingen ny sikker start)
    assert r["buckets"][0]["on_s"] == pytest.approx(600)


def test_rollup_row_with_stop_then_run_after_run_counts_a_start_and_closes_the_old_run():
    rows = [row(BASE, 600, 0.0, 0, 0, 0),
            row(BASE + 600, 600, 1.0, 1, 1, 1),     # start ved rækkens begyndelse (forrige række stoppet)
            row(BASE + 1200, 600, 0.5, 0, 1, 1)]    # kørende → stop → kørende: forrige kørsel slutter, en ny starter
    r = runtime_stats(hist([], raw_from=BASE, rollup=[("10m", 600.0, rows)]), grid2(), BASE + D)
    assert r["buckets"][0]["starts"] == 2


def test_rollup_row_gap_ends_run_and_next_on_is_not_a_start():
    rows = [row(BASE, 600, 1.0, 1, 1, 1),           # kører ved rækkens start (ingen set start)
            row(BASE + 1800, 600, 1.0, 1, 1, 1)]    # række mangler imellem → hul: kører igen, men ingen set start
    r = runtime_stats(hist([], raw_from=BASE, rollup=[("10m", 600.0, rows)]), grid2(), BASE + D)
    assert r["buckets"][0]["starts"] == 0 and r["buckets"][0]["on_s"] == pytest.approx(1200)


def test_hour_rows_are_marked_with_hour_precision_and_mixed_with_raw():
    rollup = [("1h", 3600.0, [row(BASE, 3600, 1.0, 1, 1, 1)]), ("10m", 600.0, [row(BASE + H, 600, 0.0, 0, 0, 0)])]
    raw = [(BASE + 2 * H, 1.0), (BASE + 2 * H + 300, 0.0)]
    r = runtime_stats(hist(raw, raw_from=BASE + 2 * H, rollup=rollup), grid2(), BASE + D)
    assert r["source"] == ["1h", "10m", "raw"] and r["precision_s"] == 3600
    assert r["buckets"][0]["on_s"] == pytest.approx(H + 300 + 0, abs=1) and r["buckets"][0]["approx"] is True


# ------------------------------------------------------------------ rollup i en rigtig database (kildevalg)
def _seed_rolled(tmp_path):
    tdb = TrendDatabase(tmp_path / "t.db")
    on = [(BASE + 8 * H + k * D, BASE + 10 * H + k * D) for k in range(3)]          # 2 timer hver dag kl. 8-10
    tdb.insert_many([("P", t, v) for t, v in samples(on, BASE, BASE + 3 * D)]
                    + [("T", BASE + k * 600.0, 20.0 + (k % 7)) for k in range(int(3 * D // 600))])
    tdb.rollup(BASE + 2 * D, budget_s=60)
    tdb.purge_before(BASE + 2 * D, rolled_only=True)                                  # de første to døgn findes kun som rollup
    return tdb, on


def test_runtime_uses_rollup_for_old_days_and_raw_for_recent(tmp_path):
    tdb, _ = _seed_rolled(tmp_path)
    grid = Grid([(BASE + k * D, BASE + (k + 1) * D) for k in range(3)])
    h = tdb.history("P", BASE, BASE + 3 * D, fine=True, max_rows=100_000)
    r = runtime_stats(h, grid, BASE + 3 * D)
    assert "10m" in r["source"] and r["source"][-1] == "raw" and r["precision_s"] == 600
    for b in r["buckets"]:
        assert b["on_s"] == pytest.approx(2 * H, abs=700) and b["starts"] == 1
        assert b["longest_s"] == pytest.approx(2 * H, abs=700)
    assert r["buckets"][0]["approx"] is True and r["buckets"][2]["approx"] is False
    assert r["buckets"][2]["on_s"] == pytest.approx(2 * H, abs=1)                     # rå dag: præcis
    tdb.close()


def test_analog_merges_rollup_and_raw_without_losing_extremes(tmp_path):
    tdb, _ = _seed_rolled(tmp_path)
    grid = Grid([(BASE + k * D, BASE + (k + 1) * D) for k in range(3)])
    for fine in (True, False):
        r = analog_stats(tdb.history("T", BASE, BASE + 3 * D, fine=fine, max_rows=100_000), grid, BASE + 3 * D)
        for b in r["buckets"]:
            assert b["min"] == 20.0 and b["max"] == 26.0 and 22.0 < b["avg"] < 24.0
        assert r["buckets"][0]["approx"] is True and r["buckets"][2]["approx"] is False
        assert "raw" in r["source"] and any(s in r["source"] for s in ("10m", "1h"))
    tdb.close()


def test_history_flags_too_many_raw_rows(tmp_path):
    tdb = TrendDatabase(tmp_path / "t.db")
    tdb.insert_many([("A", BASE + i, 1.0) for i in range(50)])
    h = tdb.history("A", BASE, BASE + 100, fine=True, max_rows=10)
    assert h["truncated"] is True and len(h["rows"]) == 10
    assert tdb.history("Ukendt", BASE, BASE + 100, fine=True, max_rows=10)["rows"] == []
    tdb.close()


# ------------------------------------------------------------------ analog: min/max/gennemsnit
def test_analog_time_weighted_average_min_max():
    rows = [(BASE, 10.0), (BASE + 300, 20.0), (BASE + 600, 20.0)]
    r = analog_stats(hist(rows), grid2(), BASE + 960)
    b = r["buckets"][0]
    assert b["min"] == 10.0 and b["max"] == 20.0
    assert b["avg"] == pytest.approx((10 * 300 + 20 * 300 + 20 * 360) / 960)
    assert r["buckets"][1] is None and r["totals"]["min"] == 10.0 and r["totals"]["max"] == 20.0
    assert r["totals"]["avg"] == pytest.approx(b["avg"]) and r["source"] == ["raw"]


def test_analog_value_from_before_the_period_and_zero_duration_sample():
    rows = [(BASE + D + 100, 99.0)]                                       # kun et punkt i anden periode
    r = analog_stats(hist(rows, before=(BASE + D - 100, 5.0), raw_from=BASE + D), Grid([(BASE + D, BASE + 2 * D)]), BASE + 2 * D)
    b = r["buckets"][0]
    assert b["min"] == 5.0 and b["max"] == 99.0


# ------------------------------------------------------------------ periode og loft
def test_resolve_range_dates_in_danish_time_and_validation():
    now = datetime(2026, 12, 4, 12, 0, tzinfo=TZ).timestamp()
    s, e = resolve_range("day", "2026-11-01", "2026-11-03", now)
    assert datetime.fromtimestamp(s, TZ).isoformat() == "2026-11-01T00:00:00+01:00"
    assert datetime.fromtimestamp(e, TZ).isoformat() == "2026-11-04T00:00:00+01:00"      # til og med 3. november
    assert resolve_range("day", None, None, now)[1] == now
    assert resolve_range("day", None, "2026-11-30", now)[0] < datetime(2026, 12, 1, tzinfo=TZ).timestamp()
    assert resolve_range("day", "2026-11-01", None, now)[1] == now
    for args, msg in [(("aar", None, None), "opløsning"), (("day", "i går", None), "ÅÅÅÅ-MM-DD"),
                      (("day", "2026-11-05", "2026-11-01"), "før til-datoen"), (("day", "2024-01-01", "2026-11-01"), "400 dage")]:
        with pytest.raises(ServiceError, match=msg):
            resolve_range(*args, now)


class _Tags:
    def __init__(self, tags):
        self._t = tags

    def list(self):
        return self._t


class _Scope:
    def __init__(self, allowed=None):
        self.allowed = allowed

    def trend_tags(self, user):
        return self.allowed


class _Alarms:
    def __init__(self, rows):
        self.rows = rows
        self.asked = None

    def raise_times(self, tags, a, b, limit):
        self.asked = (list(tags), a, b, limit)
        return [r for r in self.rows if r[0] in tags and a <= r[1] <= b]


def _tag(name, source, **kw):
    return {"name": name, "source": source, "plc": "plc1", "description": kw.pop("description", name), "unit": kw.pop("unit", ""),
            "decimals": 1, "trend": True, **kw}


USER = CurrentUser("u", "viewer", False, "h")


def _service(tmp_path, allowed=None, alarms=None):
    tdb = TrendDatabase(tmp_path / "t.db")
    tags = [_tag("Pumpe", "plc1:coil:1"), _tag("Niveau", "plc1:hr:5", unit="%"), _tag("Hemmelig", "plc1:hr:6")]
    return ReportService(tdb, _Tags(tags), alarms or _Alarms([]), _Scope(allowed)), tdb


def _days_ago(n):
    d = datetime.now(TZ).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=n)
    return d.timestamp()


def test_service_runtime_report_end_to_end(tmp_path):
    svc, tdb = _service(tmp_path)
    d2 = _days_ago(2)
    tdb.insert_many([("Pumpe", t, v) for t, v in samples([(d2 + 8 * H, d2 + 10 * H)], d2, d2 + 2 * D)])
    day = datetime.fromtimestamp(d2, TZ).date().isoformat()
    r = svc.runtime(USER, ["Pumpe", "Niveau", "Findes ikke"], "day", day, day)
    assert list(r["tags"]) == ["Pumpe"] and len(r["buckets"]) == 1
    assert r["tags"]["Pumpe"]["buckets"][0]["on_s"] == pytest.approx(2 * H, abs=1)
    reasons = {s["name"]: s["reason"] for s in r["skipped"]}
    assert "ikke et til/fra-tag" in reasons["Niveau"] and "må ikke se" in reasons["Findes ikke"]
    assert svc.stats["runs"] == 1
    tdb.close()


def test_service_operation_report_counts_alarms_per_period_and_tag(tmp_path):
    d2 = _days_ago(2)
    alarms = _Alarms([("Niveau", d2 + 100), ("Niveau", d2 + 200), ("Niveau", d2 + D + 5), ("Pumpe", d2 + 50)])
    svc, tdb = _service(tmp_path, alarms=alarms)
    tdb.insert_many([("Niveau", d2 + 300 * k, 10.0 + k % 3) for k in range(0, 400)])
    a, b = (datetime.fromtimestamp(d2 + x, TZ).date().isoformat() for x in (0, D))
    r = svc.operation(USER, ["Niveau", "Pumpe"], "day", a, b)
    n = r["tags"]["Niveau"]
    assert n["alarms"][:2] == [2, 1] and n["alarm_total"] == 3 and n["totals"]["min"] == 10.0 and n["totals"]["max"] == 12.0
    assert "Pumpe" not in r["tags"] and r["skipped"][0]["name"] == "Pumpe"
    assert alarms.asked[0] == ["Niveau"]                                  # kun tags i rapporten spørges
    tdb.close()


def test_service_scope_hides_tags_the_user_may_not_see(tmp_path):
    svc, tdb = _service(tmp_path, allowed={"Niveau"})
    assert [t["name"] for t in svc.available_tags(USER)["tags"]] == ["Niveau"]
    with pytest.raises(ServiceError, match="må ikke se"):
        svc.operation(USER, ["Hemmelig"], "day", None, None)
    r = svc.operation(USER, ["Hemmelig", "Niveau"], "day", None, None)
    assert list(r["tags"]) == ["Niveau"] and r["skipped"][0]["name"] == "Hemmelig"
    tdb.close()


def test_service_limits_tags_period_and_busy(tmp_path, monkeypatch):
    svc, tdb = _service(tmp_path)
    with pytest.raises(ServiceError, match="mindst ét tag"):
        svc.runtime(USER, [], "day", None, None)
    with pytest.raises(ServiceError, match="Højst 20 tags"):
        svc.runtime(USER, [f"T{i}" for i in range(21)], "day", None, None)
    import app.services.reports as mod
    monkeypatch.setattr(mod, "MAX_TAG_DAYS", 100.0)
    with pytest.raises(ServiceError, match="for stor"):                    # 2 tags × 60 dage > 100 tag-dage
        svc.operation(USER, ["Niveau", "Hemmelig"], "day", _iso(_days_ago(60)), None)
    svc.operation(USER, ["Niveau"], "day", _iso(_days_ago(60)), None)      # 1 tag × 60 dage er inden for loftet
    # to rapporter regnes allerede: den tredje afvises straks (Pi'en lægges ikke ned)
    assert svc._slots.acquire(blocking=False) and svc._slots.acquire(blocking=False)
    with pytest.raises(ServiceError, match="beregnes lige nu") as exc:
        svc.operation(USER, ["Niveau"], "day", None, None)
    assert exc.value.status == 429 and svc.stats["busy"] == 1
    tdb.close()


def _iso(ts):
    return datetime.fromtimestamp(ts, TZ).date().isoformat()


def test_service_rejects_too_many_raw_rows(tmp_path, monkeypatch):
    import app.services.reports as mod
    svc, tdb = _service(tmp_path)
    monkeypatch.setattr(mod, "MAX_RAW_ROWS", 20)
    d1 = _days_ago(1)
    tdb.insert_many([("Niveau", d1 + 10 * k, 1.0) for k in range(100)])
    with pytest.raises(ServiceError, match="for mange målinger"):
        svc.operation(USER, ["Niveau"], "day", _iso(d1), _iso(d1))
    tdb.close()


# ------------------------------------------------------------------ API: roller, scope, CSV
@pytest.fixture
def api(tmp_path, mock_plc):
    s = Settings(data_dir=tmp_path, poll_fast_s=0.05, poll_slow_s=0.2, plc_rate=9, frontend_dir=tmp_path / "nope",
                 admin_password=ADMIN_PW, backup_hours=0, trend_flush_s=0.2)
    with TestClient(create_app(s)) as c:
        c.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PW})
        c.post("/api/plcs", json={"key": "plc1", "base_url": mock_plc.url, "username": "scada", "password": "scada123",
                                  "sse_enabled": False})
        assert c.post("/api/tags", json={"name": "Niveau", "source": "plc1:hr:5", "scale": 0.1, "unit": "%",
                                         "description": "=1+1", "trend": True}).status_code == 201
        assert c.post("/api/tags", json={"name": "Motor", "source": "plc1:coil:1", "trend": True}).status_code == 201
        yield c


def _seed_api(api):
    d3 = _days_ago(3)
    tdb = api.app.state.trend_db
    tdb.insert_many([("Motor", t, v) for t, v in samples([(d3 + 8 * H, d3 + 9 * H)], d3, d3 + D)]
                    + [("Niveau", d3 + 300 * k, 1.5 + (k % 4)) for k in range(0, 288)])
    return _iso(d3)


def test_api_runtime_and_operation_reports_and_tag_list(api):
    day = _seed_api(api)
    tags = api.get("/api/reports/tags").json()
    assert {t["name"]: t["is_bool"] for t in tags["tags"]} == {"Motor": True, "Niveau": False}
    assert tags["limits"]["max_tags"] == 20
    r = api.get(f"/api/reports/runtime?tags=Motor,Niveau&period=day&date_from={day}&date_to={day}").json()
    m = r["tags"]["Motor"]["buckets"][0]
    assert m["on_s"] == pytest.approx(3600, abs=1) and m["starts"] == 1 and [s["name"] for s in r["skipped"]] == ["Niveau"]
    o = api.get(f"/api/reports/operation?tags=Niveau&period=week&date_from={day}&date_to={day}").json()
    assert o["tags"]["Niveau"]["totals"]["min"] == 1.5 and o["tags"]["Niveau"]["totals"]["max"] == 4.5
    assert api.get("/api/reports/ukendt?tags=Motor").status_code == 404
    assert api.get("/api/reports/runtime?tags=Motor&period=aar").status_code == 400
    assert api.get("/api/reports/runtime?tags=").json()["error"].startswith("Vælg mindst")


def test_api_csv_export_is_formula_safe_and_danish(api):
    day = _seed_api(api)
    csv_text = api.get(f"/api/reports/operation/export?tags=Niveau&period=day&date_from={day}&date_to={day}")
    assert csv_text.status_code == 200 and "attachment" in csv_text.headers["content-disposition"]
    lines = csv_text.text.lstrip("﻿").splitlines()
    assert lines[0] == "periode;fra;tag;beskrivelse;enhed;min;max;gennemsnit;alarmer"
    assert lines[1].split(";")[3].startswith("'=1+1")               # formlen neutraliseret (SIK-9)
    assert "1,5;4,5" in lines[1] and lines[-1].startswith("I alt;")
    rt = api.get(f"/api/reports/runtime/export?tags=Motor&period=day&date_from={day}&date_to={day}").text.lstrip("﻿").splitlines()
    assert rt[0].startswith("periode;fra;tag;beskrivelse;driftstimer;starter;") and ";1,00;1;60,0;60,0;" in rt[1]


def test_api_scope_viewer_only_gets_configured_trend_tags(api):
    """Som Trends: en viewer ser kun tags i trends opsat i sine tegninger — også i rapporterne."""
    day = _seed_api(api)
    svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><g id="M1" data-hv-type="lampe"><circle id="M1_c" r="3"/></g></svg>'
    did = api.post("/api/drawings", json={"name": "M", "svg": svg}).json()["drawing"]["id"]
    cfg = {"op": "view", "anims": [{"part": "all", "type": "fill", "src": "Motor", "params": {}}]}
    assert api.put(f"/api/drawings/{did}/symbols/M1/config", json={"config": cfg}).status_code == 200
    api.post("/api/users", json={"username": "vagt", "role": "viewer", "password": "Hemmelig-123", "drawings": [did]})
    api.post("/api/auth/login", json={"username": "vagt", "password": "Hemmelig-123"})
    api.post("/api/auth/password", json={"old_password": "Hemmelig-123", "new_password": "Hemmelig-123-ny"})
    assert [t["name"] for t in api.get("/api/reports/tags").json()["tags"]] == ["Motor"]
    r = api.get(f"/api/reports/runtime?tags=Motor&period=day&date_from={day}&date_to={day}")
    assert r.status_code == 200 and "Motor" in r.json()["tags"]
    denied = api.get(f"/api/reports/operation?tags=Niveau&period=day&date_from={day}&date_to={day}")
    assert denied.status_code == 400 and "må ikke se" in denied.json()["error"]


def test_api_requires_login(api):
    api.post("/api/auth/logout")
    assert api.get("/api/reports/tags").status_code == 401
    assert api.get("/api/reports/runtime?tags=Motor").status_code == 401


# ------------------------------------------------------------------ reviewer: fejl lukket, dato-overflow, regnetid
def test_scope_trend_tags_fails_closed_without_symbol_service():
    """Uden symbolopsætning må en ikke-tekniker ingen tags få (før: alle synlige — fejl åbent)."""
    from app.services.scope import ScopeService

    class _Drawings:
        db = None

    scope = ScopeService(_Drawings(), None)           # type: ignore[arg-type]
    assert scope.trend_tags(CurrentUser("v", "viewer", False, "h")) == set()
    assert scope.trend_tags(CurrentUser("o", "operator", False, "h")) == set()
    assert scope.trend_tags(CurrentUser("e", "engineer", False, "h")) is None       # tekniker: ingen yderligere begrænsning


def test_resolve_range_rejects_dates_out_of_range_with_400_not_500():
    for args in (("day", None, "9999-12-31"), ("day", "0001-01-01", None), ("day", "9999-12-31", None)):
        with pytest.raises(ServiceError) as exc:
            resolve_range(*args, time.time())
        assert exc.value.status == 400


def test_api_out_of_range_date_is_400(api):
    r = api.get("/api/reports/operation?tags=Niveau&date_to=9999-12-31")
    assert r.status_code == 400 and r.json()["error"]


def test_guard_stops_a_heavy_tag_when_the_budget_is_spent():
    from app.services.reports import guard
    assert list(guard(range(5), time.monotonic() + 100)) == [0, 1, 2, 3, 4]
    with pytest.raises(ServiceError, match="for lang tid"):
        list(guard(range(5), time.monotonic() - 1))
    rows = [(BASE + 300.0 * k, 1.0) for k in range(10)]
    with pytest.raises(ServiceError, match="for lang tid"):
        analog_stats(hist(rows), grid2(), BASE + D, deadline=time.monotonic() - 1)
    with pytest.raises(ServiceError, match="for lang tid"):
        runtime_stats(hist(rows), grid2(), BASE + D, deadline=time.monotonic() - 1)


def test_report_counters_are_in_health_and_metrics(api):
    api.get("/api/reports/runtime?tags=Motor")
    snap = api.app.state.report_service.snapshot()
    assert snap["runs"] + snap["rejected"] >= 1
