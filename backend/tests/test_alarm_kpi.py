"""Alarm-KPI (NY-1, EEMUA 191): rate pr. 10 min, travleste 10 minutter, stående alarmer og top-N."""

import time

from app.services.metrics import render
from tests.test_alarm_history import _add  # noqa: F401
from tests.test_alarms import ADMIN_PW, api  # noqa: F401
from tests.test_metrics import _details

NOW = 1_800_000_000.0   # et fast "nu"; hændelser lægges relativt dertil


def _raise(api, ago_s, key="tag:Temp:high", tag="Temp", level="H", event="raise", msg="Kedeltemperatur for høj"):
    api.app.state.alarm_service.db.insert_alarm_event(
        {"ts": NOW - ago_s, "key": key, "tag": tag, "plc": "plc1", "level": level, "priority": "medium", "event": event,
         "value": None, "username": "", "message": msg}, 50_000)


def _kpi(api):
    return api.app.state.alarm_service.kpi(now=NOW)


def test_empty_history_gives_zeros(api):
    k = _kpi(api)
    assert k["raises_1h"] == 0 and k["raises_24h"] == 0 and k["peak_10min_24h"] == 0 and k["top"] == []
    assert k["rate_1h"] == 0 and k["rate_24h"] == 0


def test_rates_count_only_raise_events_in_the_window(api):
    for i in range(12):                                   # 12 nye alarmer den seneste time → 2 pr. 10 min
        _raise(api, 60 + i * 200)
    _raise(api, 30, event="ack")                          # kvittering er ingen ny alarm
    _raise(api, 30, event="clear")
    _raise(api, 5 * 3600)                                 # uden for timen, inden for døgnet
    _raise(api, 30 * 3600)                                # uden for døgnet
    k = _kpi(api)
    assert k["raises_1h"] == 12 and k["rate_1h"] == 2.0
    assert k["raises_24h"] == 13 and k["rate_24h"] == round(13 / 144, 2)


def test_peak_is_the_busiest_ten_minute_bucket_in_the_last_day(api):
    base = NOW - NOW % 600          # start på et 10-minutters interval
    for i in range(7):
        api.app.state.alarm_service.db.insert_alarm_event(
            {"ts": base - 6000 + i, "key": f"k{i}", "tag": "", "plc": "plc1", "level": "H", "priority": "low", "event": "raise",
             "value": None, "username": "", "message": "x"}, 50_000)
    for i in range(3):
        _raise(api, 30 + i)
    assert _kpi(api)["peak_10min_24h"] == 7


def test_top_is_most_frequent_alarms_over_seven_days_with_latest_text(api):
    for i in range(5):
        _raise(api, 3600 * (i + 1), key="tag:Temp:high", msg=f"Temp {i}")
    for i in range(2):
        _raise(api, 3600 * (i + 1), key="tag:Fejl:state", tag="Fejl", level="ON", msg="Motorfejl")
    _raise(api, 8 * 86400, key="tag:Gammel:high", tag="Gammel")              # ældre end 7 dage
    top = _kpi(api)["top"]
    assert [t["key"] for t in top] == ["tag:Temp:high", "tag:Fejl:state"]
    assert top[0]["count"] == 5 and top[0]["message"] == "Temp 0"             # seneste hændelses tekst
    assert top[1]["count"] == 2 and top[1]["tag"] == "Fejl"


def test_top_is_limited_to_five(api):
    for i in range(8):
        _raise(api, 100 + i, key=f"tag:T{i}:high", tag=f"T{i}")
    assert len(_kpi(api)["top"]) == 5


def test_standing_counts_active_alarms_older_than_24h_only(api):
    svc = api.app.state.alarm_service
    now = time.time()
    svc.state = {
        "a": {"state": "active_ack", "raised_at": now - 30 * 3600},
        "b": {"state": "active_unack", "raised_at": now - 25 * 3600},
        "c": {"state": "rtn_unack", "raised_at": now - 40 * 3600},       # ophørt: ikke stående
        "d": {"state": "active_unack", "raised_at": now - 3600},          # ny
        "e": {"state": "active_ack", "raised_at": now - 24 * 3600 + 5},   # lige under grænsen
    }
    assert svc.standing(now) == 2


def test_health_details_carry_the_kpi_including_standing(api):
    r = api.get("/api/health/details")
    assert r.status_code == 200, r.text
    k = r.json()["alarm_kpi"]
    assert {"rate_1h", "rate_24h", "peak_10min_24h", "top", "standing", "standing_h", "overload_per_10min"} <= set(k)
    assert k["standing"] == 0 and "alarm_standing" not in r.json()


def test_kpi_is_cached_for_a_moment(api):
    svc = api.app.state.alarm_service
    first = svc.kpi()
    _raise(api, 1)       # (ts i fortiden af den faste NOW — påvirker ikke, men databasen kaldes ikke igen)
    calls = []
    orig = svc.db.alarm_kpi
    svc.db.alarm_kpi = lambda *a, **kw: calls.append(1) or orig(*a, **kw)
    svc.kpi()
    assert calls == [] and svc.kpi() == first


def test_metrics_expose_the_kpi_and_omit_it_when_missing():
    text = render(_details(alarm_kpi={"rate_1h": 1.5, "rate_24h": 0.4, "peak_10min_24h": 12, "standing": 2}), auth_failures=0)
    assert "scada_alarm_rate_10min 1.5" in text and "scada_alarm_peak_10min_24h 12" in text
    assert "scada_alarms_standing 2" in text
    assert "scada_alarm_rate_10min" not in render(_details(), auth_failures=0)
