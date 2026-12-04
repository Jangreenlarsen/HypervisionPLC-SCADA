"""PLC-genstart uden kommunikationsfejl (BUGS: ugeprogrammet) og ugeprogrammets tilstand efter en gendannet backup.

Runtimen aflæser PLC'ens `uptime_ms` (GET /api/status); falder den under det forventede, er PLC'en genstartet, og
ugeprogrammet genskriver sit mål, hvis værdien er ændret (i stedet for at tolke den som en manuel overstyring).
"""

import asyncio
import time

from app.services.live_cache import LiveValue
from app.services.plc_runtime import PlcRuntime
from tests.test_restart_safety import _good, _Manager, _Operate, _sched_db, at, LiveCache, ScheduleService


class _RestartManager(_Manager):
    """Som manageren: tæller PLC-genstarter set via driftstiden."""
    def __init__(self, db):
        super().__init__(db)
        self.n = 0
        self.at = 0.0
        self.boot = 0.0

    def plc_restarts(self, key):
        return self.n, self.at, self.boot


def _svc(tmp_path):
    db, sid = _sched_db(tmp_path)
    cache = LiveCache()
    mgr = _RestartManager(db)
    mgr.cache = cache
    op = _Operate(cache)
    return db, sid, cache, mgr, op, ScheduleService(db, op, mgr)


def test_plc_restart_without_comm_loss_rewrites_the_target(tmp_path):
    db, sid, cache, mgr, op, svc = _svc(tmp_path)
    _good(cache, 17.0)
    asyncio.run(svc.tick(at(2026, 10, 5, 8)))
    assert op.writes == [21.0]
    # PLC'en genstarter kort og står med standardværdien — aldrig en kvalitet ≠ good i SCADA's cache
    mgr.n, mgr.at, mgr.boot = 1, 0.0, at(2026, 10, 5, 8, 0) + 30      # startet 30 s efter første gennemløb
    cache.update({"Setpunkt": LiveValue(value=0.0, quality="good", ts=5.0)})
    asyncio.run(svc.tick(at(2026, 10, 5, 8, 1)))
    assert op.writes == [21.0, 21.0]


def test_scheduler_run_between_restart_and_detection_does_not_hide_the_loss(tmp_path):
    """Reviewer: genstart opdages først hvert 10. s, ugeprogrammet kører hvert 15. s — et gennemløb MELLEM genstarten og
    opdagelsen gemte standardværdien som 'overstyring', så opdagelsen sammenlignede D med D og intet blev genskrevet."""
    db, sid, cache, mgr, op, svc = _svc(tmp_path)
    _good(cache, 17.0)
    asyncio.run(svc.tick(at(2026, 10, 5, 8)))
    assert op.writes == [21.0]
    cache.update({"Setpunkt": LiveValue(value=0.0, quality="good", ts=5.0)})      # PLC'en er startet (kl. 8:00:30) med D = 0
    asyncio.run(svc.tick(at(2026, 10, 5, 8, 1)))                                  # gennemløb FØR opdagelsen: 0 husket som overstyring
    assert op.writes == [21.0]
    mgr.n, mgr.at, mgr.boot = 1, at(2026, 10, 5, 8, 1) + 5, at(2026, 10, 5, 8, 0) + 30     # nu opdages genstarten
    cache.update({"Setpunkt": LiveValue(value=0.0, quality="good", ts=at(2026, 10, 5, 8, 1) + 6)})
    asyncio.run(svc.tick(at(2026, 10, 5, 8, 2)))
    assert op.writes == [21.0, 21.0]


def test_manual_override_without_restart_is_still_an_override(tmp_path):
    db, sid, cache, mgr, op, svc = _svc(tmp_path)
    _good(cache, 17.0)
    asyncio.run(svc.tick(at(2026, 10, 5, 8)))
    cache.update({"Setpunkt": LiveValue(value=19.5, quality="good", ts=5.0)})      # operatøren overstyrer; ingen genstart
    asyncio.run(svc.tick(at(2026, 10, 5, 8, 1)))
    assert op.writes == [21.0]


def test_plc_restart_with_unchanged_value_keeps_the_override(tmp_path):
    db, sid, cache, mgr, op, svc = _svc(tmp_path)
    _good(cache, 17.0)
    asyncio.run(svc.tick(at(2026, 10, 5, 8)))
    cache.update({"Setpunkt": LiveValue(value=19.5, quality="good", ts=5.0)})
    asyncio.run(svc.tick(at(2026, 10, 5, 8, 1)))                                    # overstyring set og husket
    mgr.n, mgr.at, mgr.boot = 1, 0.0, at(2026, 10, 5, 8, 1) + 30                    # PLC'en genstarter, men beholder 19,5 (persistens)
    asyncio.run(svc.tick(at(2026, 10, 5, 8, 2)))
    assert op.writes == [21.0]


def test_after_a_restart_the_value_is_compared_only_once_read_after_it(tmp_path):
    db, sid, cache, mgr, op, svc = _svc(tmp_path)
    cache.update({"Setpunkt": LiveValue(value=17.0, quality="good", ts=1.0)})
    asyncio.run(svc.tick(at(2026, 10, 5, 8)))
    mgr.n, mgr.at, mgr.boot = 1, 1000.0, at(2026, 10, 5, 8, 0) + 30                 # genstart opdaget kl. 1000
    cache.update({"Setpunkt": LiveValue(value=21.0, quality="good", ts=900.0)})   # cachen har endnu kun en læsning fra før
    asyncio.run(svc.tick(at(2026, 10, 5, 8, 1)))
    assert op.writes == [21.0]                                                      # ventet: ingen sammenligning med gammel værdi
    cache.update({"Setpunkt": LiveValue(value=0.0, quality="good", ts=1001.0)})   # første læsning efter genstarten: nulstillet
    asyncio.run(svc.tick(at(2026, 10, 5, 8, 2)))
    assert op.writes == [21.0, 21.0]


def test_state_of_vanished_programs_is_cleared_after_a_restore(tmp_path):
    db, sid, cache, mgr, op, svc = _svc(tmp_path)
    _good(cache, 17.0)
    asyncio.run(svc.tick(at(2026, 10, 5, 8)))
    assert sid in svc._state
    # gendannelse: ugeprogrammerne erstattes (nye id'er)
    db.replace_project({"plcs": [{"key": "plc1", "name": "PLC 1", "base_url": "http://x", "username": "u", "enabled": True,
                                  "sse_enabled": False, "verify_tls": False}],
                        "tags": [], "drawings": [], "versions": [], "bindings": [], "schedules": []})
    asyncio.run(svc.tick(at(2026, 10, 5, 8, 1)))
    assert sid not in svc._state and svc._state == {}


# ------------------------------------------------------------------------------------------------ runtime


class _UptimeClient:
    def __init__(self):
        self.uptime = 100_000
        self.calls = 0
        self.fail = None

    async def uptime_ms(self):
        self.calls += 1
        if self.fail is not None:
            raise self.fail
        return self.uptime


def _rt(**kw):
    seen = []
    rt = PlcRuntime("plc1", _UptimeClient(), LiveCache(), sse_enabled=False, status_interval_s=10.0,
                    on_restart=lambda boot: seen.append(1), **kw)
    return rt, seen


def test_uptime_growing_like_the_clock_is_not_a_restart_but_a_drop_is():
    rt, seen = _rt()
    assert rt.note_uptime(100_000, 1000.0) is False                    # første aflæsning: kun udgangspunkt
    assert rt.note_uptime(110_400, 1010.0) is False                    # +10 s, 0,4 s svartidsudsving: ingen genstart
    assert rt.note_uptime(7_000, 1020.0) is True                       # genstart + 7 s: forventet 120 s, set 7 s
    assert rt.restarts == 1 and seen == [1]
    assert rt.note_uptime(17_000, 1030.0) is False                     # vokser igen
    # kort genstart: uptime er mindre end før + forløbet tid, selv om den i sig selv er højere end forrige aflæsning
    assert rt.note_uptime(24_000, 1050.0) is True                      # forventet 37 s, set 24 s... genstart for 24 s siden
    assert rt.restarts == 2


def test_slow_response_does_not_look_like_a_restart():
    """Reviewer: `at` blev taget efter svaret — en svartid på flere sekunder gav en falsk genstart. Det mindst forløbne er
    forrige svar → dette kalds afsendelse."""
    rt, seen = _rt()
    rt.note_uptime(100_000, 1000.0, 1000.1)
    # 10 s senere afsendt, men svaret kom først efter 6 s (PLC'en aflæste uret midt i): 110 s forventet af svartidspunktet
    assert rt.note_uptime(110_100, 1010.0, 1016.0) is False
    assert rt.note_uptime(105_000, 1020.0, 1020.1) is True            # et faktisk fald er stadig en genstart


def test_32bit_uptime_wraparound_is_not_a_restart():
    rt, seen = _rt()
    near = 2**32 - 4_000
    rt.note_uptime(near, 1000.0)
    assert rt.note_uptime(6_000, 1010.0) is False                      # 4 s til omløb + 6 s efter = 10 s
    assert seen == []


def test_uptime_polling_is_throttled_and_failures_are_harmless():
    from app.plc.errors import PlcApiError, PlcUnreachable
    rt, seen = _rt()

    async def run():
        await rt._poll_uptime()
        await rt._poll_uptime()                                         # inden for intervallet: intet nyt kald
        assert rt.client.calls == 1 and rt.uptime_ms == 100_000
        rt._status_next = 0.0
        rt.client.fail = PlcUnreachable("nede")
        await rt._poll_uptime()                                         # fejl: ingen undtagelse, ingen genstart
        rt._status_next = 0.0
        rt.client.fail = PlcApiError("Not found", status=404)
        await rt._poll_uptime()
        assert rt._status_api is False                                  # ældre firmware: spørg ikke igen
        rt._status_next = 0.0
        await rt._poll_uptime()
        assert rt.client.calls == 3
    asyncio.run(run())
    assert seen == [] and rt.restarts == 0


def test_mock_plc_restart_is_seen_through_api_status(mock_plc):
    """Hele vejen: klienten henter /api/status, runtimen opdager faldet i driftstiden, og manageren-kaldet kommer."""
    from app.plc.client import PlcClient
    seen = []
    client = PlcClient(mock_plc.url, "scada", "scada123", rate=50, burst=50)
    rt = PlcRuntime("plc1", client, LiveCache(), sse_enabled=False, status_interval_s=0.0, on_restart=lambda boot: seen.append(1))

    async def run():
        try:
            mock_plc.state.uptime_ms = 600_000
            await rt._poll_uptime()
            assert rt.uptime_ms == 600_000 and seen == []
            mock_plc.state.uptime_ms = 3_000                           # genstartet for 3 s siden
            await rt._poll_uptime()
            assert seen == [1] and rt.restarts == 1
            mock_plc.state.status_api = False                          # ældre firmware
            await rt._poll_uptime()
            assert rt._status_api is False
        finally:
            await client.close()
    asyncio.run(run())


def test_wall_clock_jump_between_override_and_restart_does_not_rewrite_over_the_override(tmp_path):
    """Reviewer A: historikken og opstartstidspunktet måles på det monotone ur. Et ur, der springer tilbage mellem
    overstyringen og genstarten, må ikke få programmet til at vælge målet frem for operatørens (bevarede) værdi."""
    db, sid, cache, mgr, op, svc = _svc(tmp_path)
    _good(cache, 17.0)
    asyncio.run(svc.tick(at(2026, 10, 5, 8), 1000.0))
    assert op.writes == [21.0]
    cache.update({"Setpunkt": LiveValue(value=19.5, quality="good", ts=5.0)})            # operatøren overstyrer (mono 1015)
    asyncio.run(svc.tick(at(2026, 10, 5, 8) + 15, 1015.0))
    mgr.n, mgr.at, mgr.boot = 1, 0.0, 1020.0                                           # PLC'en genstarter (mono 1020) og beholder 19,5
    asyncio.run(svc.tick(at(2026, 10, 5, 7, 1), 1030.0))                                # uret er sprunget en time tilbage
    assert op.writes == [21.0]                                                         # ingen genskrivning over overstyringen


def test_restart_detected_in_the_same_poll_does_not_let_a_new_stale_area_in_before_the_grace():
    """Reviewer D: genstarten opdages efter publiceringen i samme cyklus; nådefristen må alligevel gælde for denne cyklus."""
    from app.services.tagsource import parse_source
    from app.services.plc_runtime import RuntimeTag

    class _C:
        def __init__(self):
            self.up = 600_000

        async def read_ext(self, base, kind, start, count, **kw):
            return [(7, "ok", 45_000 if self.up < 100_000 else 100)]

        async def uptime_ms(self):
            return self.up

    rt = PlcRuntime("plc1", _C(), LiveCache(), sse_enabled=False, status_interval_s=0.0)
    rt.set_tags([RuntimeTag("X", parse_source("plc1:rtu:90:hr:0"), 1.0, 0.0)])

    async def run():
        rt._ext_last = 0.0
        await rt.poll_once()
        assert rt.status.partial == []
        rt.client.up = 5_000            # PLC'en er genstartet; slaven ser forældet ud
        rt._uptime_seen = (600_000, time.monotonic() - 10.0)
        rt._ext_last = 0.0
        await rt.poll_once()
        assert rt.restarts == 1 and rt.cache.get("X").quality == "comm_error"
        assert rt.status.partial == []
    asyncio.run(run())
