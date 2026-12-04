"""Bølge 3b: en skrivning meldes og auditeres efter, hvad der faktisk vides.

BET-5 (P-10): intet svar efter afsendelse er *ubekræftet* (504, audit `uncertain`), og tilbagelæsningen afgør, om den
blev udført; kunne forbindelsen slet ikke oprettes, er intet skrevet (503, `error`). BET-6 (P-14): audit skrives som et
forsøg FØR PLC-kaldet og får udfaldet bagefter — også når requesten afbrydes, og når serveren stopper midt i den.
"""

import asyncio

import pytest

from app.plc.errors import PlcApiError, PlcUnreachable
from app.services.audit import AuditService
from app.services.auth import CurrentUser
from app.services.errors import ServiceError
from app.services.live_cache import LiveCache
from app.services.operate import OperateService
from app.services.write_guard import WriteGuard
from app.storage.db import Database

ACTOR = CurrentUser("op", "operator", False, "")


class _Client:
    """Coil 3. `mode`: ok | lost (udført, svaret tabt) | ignored (ikke udført, intet svar) | refused | hang."""

    def __init__(self, mode="ok", readback_fails=False, off_fails=None, slow_on=False):
        self.mode, self.readback_fails, self.off_fails, self.slow_on = mode, readback_fails, off_fails, slow_on
        self.coil = False
        self.started = asyncio.Event() if mode == "hang" else None

    async def write_coil(self, addr, value, urgent=False):
        if not value and self.off_fails is not None:
            raise self.off_fails
        if self.mode == "refused":
            raise PlcUnreachable("Kan ikke forbinde (test)", connect=True)
        if self.mode == "hang":
            self.started.set()
            await asyncio.sleep(10)
        if self.mode in ("ok", "lost"):
            self.coil = bool(value)
        if self.mode in ("lost", "ignored"):
            raise PlcUnreachable("PLC'en svarede ikke inden for tidsgrænsen (test)")

    async def read_bulk(self, kind, start, count):
        if self.readback_fails:
            raise PlcApiError("læsning afvist (test)", 500)
        return {start: int(self.coil)}


class _Runtime:
    def __init__(self, client):
        self.client = client

    def poke(self):
        pass


class _Manager:
    def __init__(self, db, client):
        self.db = db
        self.runtimes = {"plc1": _Runtime(client)}
        self.cache = LiveCache()
        self.write_guard = WriteGuard(db, self.cache)   # NY-12: alle skrivestier går gennem vagten (ingen spærring sat her)

    def status(self, key):
        return {"message": ""}


def _svc(tmp_path, **kw):
    db = Database(tmp_path / "scada.db")
    db.insert_plc("plc1", {"name": "PLC 1", "base_url": "http://x", "username": "u", "enabled": True,
                           "sse_enabled": False, "verify_tls": False})
    db.insert_tag("Motor", {"source": "plc1:coil:3", "plc": "plc1", "description": "", "unit": "", "scale": 1.0,
                            "offset": 0.0, "writable": True, "confirm_write": False})
    client = _Client(**kw)
    audit = AuditService(db)
    return OperateService(_Manager(db, client), audit), client, db


def _rows(db):
    return [r for r in db.list_audit(50) if r["action"] == "write"]


def test_lost_answer_but_value_applied_is_a_warning_not_an_error(tmp_path):
    svc, client, db = _svc(tmp_path, mode="lost")
    r = asyncio.run(svc.write(ACTOR, "1.2.3.4", "Motor", True))
    assert r["readback"] is True and "svarede ikke" in r["warning"]
    (row,) = _rows(db)                                   # ét spor: forsøget har fået sit udfald
    assert row["result"] == "warning" and "intet svar" in row["detail"]["write_result"]


def test_lost_answer_and_value_not_applied_is_uncertain(tmp_path):
    svc, client, db = _svc(tmp_path, mode="ignored")
    with pytest.raises(ServiceError) as ei:
        asyncio.run(svc.write(ACTOR, "1.2.3.4", "Motor", True))
    assert ei.value.status == 504 and '"fra"' in ei.value.message and "ikke bekræftet" in ei.value.message
    (row,) = _rows(db)
    assert row["result"] == "uncertain" and row["detail"]["readback"] is False


def test_lost_answer_and_no_readback_is_uncertain(tmp_path):
    svc, client, db = _svc(tmp_path, mode="lost", readback_fails=True)
    with pytest.raises(ServiceError) as ei:
        asyncio.run(svc.write(ACTOR, "1.2.3.4", "Motor", True))
    assert ei.value.status == 504 and "kan være udført" in ei.value.message
    assert _rows(db)[0]["result"] == "uncertain"


def test_refused_connection_means_nothing_was_written(tmp_path):
    svc, client, db = _svc(tmp_path, mode="refused")
    with pytest.raises(ServiceError) as ei:
        asyncio.run(svc.write(ACTOR, "1.2.3.4", "Motor", True))
    assert ei.value.status == 503
    assert _rows(db)[0]["result"] == "error"


def test_failed_readback_after_confirmed_write_is_a_warning(tmp_path):
    svc, client, db = _svc(tmp_path, readback_fails=True)
    r = asyncio.run(svc.write(ACTOR, "1.2.3.4", "Motor", True))
    assert client.coil is True and r["readback"] is None and "kunne ikke læses tilbage" in r["warning"]
    row = _rows(db)[0]
    assert row["result"] == "warning" and row["detail"]["readback_error"] == "læsning afvist (test)"


def test_attempt_is_in_the_audit_before_the_plc_call_and_cancel_makes_it_uncertain(tmp_path):
    svc, client, db = _svc(tmp_path, mode="hang")

    async def go():
        task = asyncio.create_task(svc.write(ACTOR, "1.2.3.4", "Motor", True))
        await client.started.wait()
        (row,) = _rows(db)
        assert row["result"] == "attempt"                # sporet findes, mens PLC-kaldet er i gang
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(go())
    (row,) = _rows(db)
    assert row["result"] == "uncertain" and "Afbrudt" in row["message"]


def test_attempts_left_by_a_stopped_server_become_uncertain(tmp_path):
    db = Database(tmp_path / "scada.db")
    audit = AuditService(db)
    audit.begin("op", "1.2.3.4", "write", "Motor", {"requested": True})
    audit.record("op", "1.2.3.4", "write", "Pumpe", {}, "ok")
    assert AuditService(db).close_interrupted() == 1    # ny proces
    rows = {r["target"]: r for r in db.list_audit(10)}
    assert rows["Motor"]["result"] == "uncertain" and "serveren stoppede" in rows["Motor"]["message"]
    assert rows["Pumpe"]["result"] == "ok"


def test_finish_never_rewrites_a_completed_row(tmp_path):
    db = Database(tmp_path / "scada.db")
    audit = AuditService(db)
    aid = audit.begin("op", "", "write", "Motor", {})
    audit.finish(aid, "op", "", "write", "Motor", {"x": 1}, "ok")
    audit.finish(aid, "op", "", "write", "Motor", {"x": 2}, "error", "for sent")   # fx en dobbelt afslutning
    rows = db.list_audit(10)
    assert [r["result"] for r in rows] == ["error", "ok"]   # anden afslutning blev en ny post, den første er urørt
    assert rows[1]["detail"] == {"x": 1}


def test_pulse_with_lost_on_answer_is_uncertain(tmp_path, monkeypatch):
    import app.services.operate as op
    monkeypatch.setattr(op, "REST_RETRY_S", 0.0)
    svc, client, db = _svc(tmp_path, mode="lost")
    with pytest.raises(ServiceError) as ei:
        asyncio.run(svc.pulse(ACTOR, "", "Motor", 100))
    assert ei.value.status == 504
    (row,) = [r for r in db.list_audit(10) if r["action"] == "pulse"]
    assert row["result"] == "uncertain" and row["detail"]["on_result"] == "ukendt (timeout)"


@pytest.mark.parametrize("off_error", [PlcUnreachable("nede (test)", connect=True), PlcApiError("safe mode", 409)])
def test_pulse_whose_reset_fails_is_uncertain_whatever_the_reason(tmp_path, monkeypatch, off_error):
    """TÆND er udført; SLUK fejler — udgangen kan stå tændt. Aldrig "ikke udført" (reviewer bølge 3b)."""
    import app.services.operate as op
    monkeypatch.setattr(op, "REST_RETRY_S", 0.0)
    svc, client, db = _svc(tmp_path, off_fails=off_error)
    with pytest.raises(ServiceError) as ei:
        asyncio.run(svc.pulse(ACTOR, "", "Motor", 100))
    assert ei.value.status == 504 and "IKKE nulstillet" in ei.value.message
    (row,) = [r for r in db.list_audit(10) if r["action"] == "pulse"]
    assert row["result"] == "uncertain"


def test_pulse_value_whose_reset_fails_is_uncertain(tmp_path, monkeypatch):
    import app.services.operate as op
    monkeypatch.setattr(op, "REST_RETRY_S", 0.0)
    svc, client, db = _svc(tmp_path, off_fails=PlcApiError("afvist", 409))
    with pytest.raises(ServiceError) as ei:
        asyncio.run(svc.pulse_value("Motor", True, False, 100))
    assert ei.value.status == 504


def test_pulse_cancelled_during_the_pulse_resets_and_is_uncertain(tmp_path):
    svc, client, db = _svc(tmp_path)

    async def go():
        task = asyncio.create_task(svc.pulse(ACTOR, "", "Motor", 5000))
        for _ in range(100):
            await asyncio.sleep(0.01)
            if client.coil:
                break
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(go())
    assert client.coil is False                                   # udgangen er nulstillet
    (row,) = [r for r in db.list_audit(10) if r["action"] == "pulse"]
    assert row["result"] == "uncertain" and "Afbrudt" in row["message"]


def test_confirmed_by_readback_clears_a_pending_pulse_reset(tmp_path):
    import json
    import time
    svc, client, db = _svc(tmp_path, mode="lost")
    db.set_pulse_pending("Motor", "plc1", "plc1:coil:3", json.dumps(False), time.time(), "forrige")
    asyncio.run(svc.write(ACTOR, "", "Motor", True))
    assert db.list_pulse_pending() == []   # ellers kunne genopretningen senere skrive FRA oven i operatørens TIL


class _ExtClient:
    def __init__(self, result, readable=True, value=1):
        self.result, self.readable, self.value = result, readable, value

    async def write_ext(self, base, kind, addr, value, datatype="uint", wait_ms=1500, urgent=False):
        return self.result

    async def read_ext(self, base, kind, start, count, **kw):
        if not self.readable:
            raise PlcApiError("slaven svarer ikke", 502)
        return [(self.value, "ok")]


def _ext_svc(tmp_path, client):
    db = Database(tmp_path / "scada.db")
    db.insert_plc("plc1", {"name": "PLC 1", "base_url": "http://x", "username": "u", "enabled": True,
                           "sse_enabled": False, "verify_tls": False})
    db.insert_tag("Ventil", {"source": "plc1:rtu:90:hr:5", "plc": "plc1", "description": "", "unit": "", "scale": 1.0,
                             "offset": 0.0, "writable": True, "confirm_write": False})
    return OperateService(_Manager(db, client), AuditService(db)), db


@pytest.mark.parametrize("readable, value", [(False, 1), (True, 0)])
def test_unconfirmed_external_write_without_matching_readback_is_uncertain(tmp_path, readable, value):
    svc, db = _ext_svc(tmp_path, _ExtClient("timeout", readable, value))
    with pytest.raises(ServiceError) as ei:
        asyncio.run(svc.write(ACTOR, "", "Ventil", 1))
    assert ei.value.status == 504
    assert [r["result"] for r in db.list_audit(10)] == ["uncertain"]


def test_unconfirmed_external_write_value_is_not_reported_as_written(tmp_path):
    svc, db = _ext_svc(tmp_path, _ExtClient("queued"))
    with pytest.raises(ServiceError) as ei:
        asyncio.run(svc.write_value("Ventil", 1))
    assert ei.value.status == 504 and "bekræftede ikke" in ei.value.message


# ------------------------------------------------------------------------------------------------ fejl FØR noget er sendt
def test_unsent_error_means_nothing_was_written_and_is_503_error(tmp_path):
    """Login-timeout / ingen ledig forbindelse: kaldet nåede aldrig ud — 503 og audit `error`, ikke `uncertain`."""
    svc, client, db = _svc(tmp_path)

    async def boom(addr, value, urgent=False):
        raise PlcUnreachable("Login: svar udeblev (test)", unsent=True)
    client.write_coil = boom
    with pytest.raises(ServiceError) as ei:
        asyncio.run(svc.write(ACTOR, "1.2.3.4", "Motor", True))
    assert ei.value.status == 503 and "kan være udført" not in ei.value.message
    assert _rows(db)[0]["result"] == "error"
    assert client.coil is False


def test_client_login_timeout_and_pool_timeout_are_marked_unsent_but_a_write_read_timeout_is_not():
    import httpx
    from app.plc.client import PlcClient

    def run(handler, call):
        async def go():
            c = PlcClient("http://plc", "u", "p", transport=httpx.MockTransport(handler))
            try:
                await call(c)
            finally:
                await c.close()
        with pytest.raises(PlcUnreachable) as ei:
            asyncio.run(go())
        return ei.value

    def login_times_out(request):
        raise httpx.ReadTimeout("read timeout")
    exc = run(login_times_out, lambda c: c.write_coil(3, True))
    assert exc.unsent and exc.not_sent and not exc.connect          # login-kaldet fejlede: skrivningen er ikke sendt

    def pool_full(request):
        raise httpx.PoolTimeout("pool")
    exc = run(pool_full, lambda c: c.write_coil(3, True))
    assert exc.unsent and exc.not_sent

    def write_times_out(request):
        if request.url.path == "/api/login":
            return httpx.Response(200, json={"token": "t", "authenticated": True})
        raise httpx.ReadTimeout("read timeout")
    exc = run(write_times_out, lambda c: c.write_coil(3, True))
    assert not exc.not_sent                                         # sendt, svar udeblev: ukendt udfald (uncertain)


def test_bindings_timeout_before_the_write_is_unsent():
    from app.services.tagsource import parse_source

    class _C:
        async def bindings(self, urgent=False):
            raise PlcUnreachable("timeout (test)")

    class _R:
        client = _C()
    svc = OperateService(_Manager(None, _Client()), None)
    with pytest.raises(PlcUnreachable) as ei:
        asyncio.run(svc._write_via_input_binding(_R(), parse_source("plc1:logic:1:Stor"), 5))
    assert ei.value.unsent is True
