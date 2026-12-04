"""NY-4: eskalering af notifikationer for ikke-kvitterede alarme — tidsplan, stop ved kvittering/væk/udsættelse, idempotens efter
genstart, flere trin, alarmflod (samlet besked og loft), rettigheder, audit og hemmeligheder."""

import asyncio
import json
import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from app.services.audit import AuditService
from app.services.errors import ServiceError
from app.services.escalation import EscalationService
from app.services.notifier import NotificationService
from app.storage.db import Database
from app.storage.secrets import SecretStore
from tests.test_notifier import ADMIN_PW, SMTP_PW, TOKEN, URL, Recorder, _wait, api  # noqa: F401

pytestmark = pytest.mark.anyio

T0 = 1_000_000.0
MIN = 60.0
STEP_WEB = {"delay_min": 5, "webhook": True, "recipients": []}
STEP_MAIL = {"delay_min": 10, "webhook": False, "recipients": ["vagt@laces.dk", "chef@laces.dk"]}


def alarm(key="tag:T:high", raised_at=T0, state="active_unack", priority="high", tag="T", kind="high", message="Kedel for høj"):
    return {"key": key, "tag": tag, "plc": "plc1", "kind": kind, "level": "H", "priority": priority, "state": state,
            "raised_at": raised_at, "value": 1.0, "message": message, "acked_by": None, "acked_at": None}


class Env:
    def __init__(self, tmp_path):
        self.tmp = tmp_path
        self.rec = Recorder()
        transport = httpx.MockTransport(self.rec.handler)
        self.db = Database(tmp_path / "scada.db")
        self.notifier = NotificationService(tmp_path, SecretStore(tmp_path / "secrets.json"), instance="testanlæg",
                                            client_factory=lambda: httpx.AsyncClient(transport=transport, timeout=5), smtp_send=self.rec.smtp)
        self.notifier.retry_delays = (0.0, 0.0, 0.0)
        self.alarms = SimpleNamespace(state={})
        self.audit = AuditService(self.db)
        self.esc = self.make()
        self.notifier.update({"enabled": True, "webhook": {"enabled": True, "url": URL, "token": TOKEN},
                              "email": {"enabled": True, "host": "smtp.laces.dk", "sender": "scada@laces.dk", "recipients": ["drift@laces.dk"],
                                        "password": SMTP_PW}})

    def make(self):
        return EscalationService(self.db, self.alarms, self.notifier, self.audit, clock=lambda: T0)

    def configure(self, **esc):
        body = {"enabled": True, "steps": [STEP_WEB], **esc}
        self.notifier.update({"escalation": body})

    def add(self, **kw):
        a = alarm(**kw)
        self.alarms.state[a["key"]] = a
        return a

    @property
    def hooks(self):
        return [json.loads(r.content) for r in self.rec.requests]


@pytest.fixture
def env(tmp_path):
    e = Env(tmp_path)
    yield e
    e.db.close()


# ------------------------------------------------------------------ tidsplan

async def test_escalates_after_the_delay_and_only_once(env):
    env.configure()
    env.add()
    await env.esc.tick(T0 + 4 * MIN)
    assert env.hooks == []                                     # for tidligt
    await env.esc.tick(T0 + 5 * MIN)
    assert len(env.hooks) == 1
    body = env.hooks[0]
    assert body["type"] == "alarm_escalation" and len(body["events"]) == 1
    ev = body["events"][0]
    assert ev["event"] == "escalate" and ev["step"] == 1 and ev["unacked_min"] == 5 and ev["key"] == "tag:T:high"
    await env.esc.tick(T0 + 6 * MIN)
    await env.esc.tick(T0 + 60 * MIN)
    assert len(env.hooks) == 1                                 # trinnet sendes aldrig igen
    assert env.esc.stats["alarms"] == 1 and env.esc.stats["messages"] == 1 and env.esc.stats["failed"] == 0


async def test_delay_defaults_to_tag_response_time_then_to_the_setting(env):
    env.configure(default_delay_min=20, steps=[{"delay_min": None, "webhook": True, "recipients": []}])
    esc = env.notifier.config()["escalation"]
    row = alarm()
    by_name = {"T": {"alarm_response_min": 3}}
    assert [(n, off) for n, off, _ in env.esc.schedule(row, esc, by_name)] == [(1, 3 * MIN)]
    assert env.esc.schedule(row, esc, {"T": {"alarm_response_min": None}})[0][1] == 20 * MIN
    assert env.esc.schedule(row, esc, {"T": {"alarm_response_min": 0}})[0][1] == 20 * MIN       # 0 = ikke sat
    assert env.esc.schedule(row, esc, {})[0][1] == 20 * MIN
    assert env.esc.schedule(alarm(kind="comm", tag=""), esc, by_name)[0][1] == 20 * MIN           # kun tag-alarmer har en svartid
    assert env.esc.schedule({**row, "kind": "state"}, esc, by_name)[0][1] == 3 * MIN


async def test_a_step_delay_overrides_the_response_time(env):
    env.configure(steps=[{"delay_min": 7, "webhook": True, "recipients": []}])
    esc = env.notifier.config()["escalation"]
    assert env.esc.schedule(alarm(), esc, {"T": {"alarm_response_min": 3}})[0][1] == 7 * MIN


async def test_multiple_steps_cumulative_delay(env):
    env.configure(steps=[STEP_WEB, STEP_MAIL])
    env.add()
    await env.esc.tick(T0 + 5 * MIN)
    assert len(env.hooks) == 1 and env.rec.mails == []
    await env.esc.tick(T0 + 14 * MIN)
    assert env.rec.mails == []                                 # 5 + 10 = 15 min
    await env.esc.tick(T0 + 15 * MIN)
    assert len(env.hooks) == 1                                 # trin 2 har ikke webhook
    conn, msg = env.rec.mails[0]
    assert conn["recipients"] == ["vagt@laces.dk", "chef@laces.dk"] and msg["To"] == "vagt@laces.dk, chef@laces.dk"
    assert "drift@laces.dk" not in msg["To"]                   # trinnets modtagere erstatter standardmodtagerne
    assert msg["Subject"].startswith("[SCADA testanlæg] ESKALERING")
    assert "trin 2" in msg.get_content()
    await env.esc.tick(T0 + 90 * MIN)
    assert len(env.rec.mails) == 1 and len(env.hooks) == 1


async def test_after_a_long_gap_only_the_highest_due_step_is_sent(env):
    env.configure(steps=[STEP_WEB, STEP_MAIL])
    env.add()
    await env.esc.tick(T0 + 120 * MIN)                         # fx efter en lang nedetid: begge trin er forfaldet
    assert env.hooks == [] and len(env.rec.mails) == 1         # kun det højeste trin
    rows = {r["step"]: r["status"] for r in env.db.list_escalations()}
    assert rows == {1: "skipped", 2: "sent"}                   # det lavere er reserveret uden afsendelse
    await env.esc.tick(T0 + 121 * MIN)
    assert env.hooks == [] and len(env.rec.mails) == 1
    assert env.db.count_escalation_sends(T0) == 1              # kun én besked i loftet


async def test_repeats_after_a_gap_give_one_message_not_one_per_repeat(env):
    env.configure(repeat_min=5, repeat_max=10)
    env.add()
    await env.esc.tick(T0 + 600 * MIN)                         # trin 1 + 10 gentagelser er alle forfaldet
    assert len(env.hooks) == 1 and env.hooks[0]["events"][0]["step"] == 11
    await env.esc.tick(T0 + 601 * MIN)
    assert len(env.hooks) == 1
    assert {r["status"] for r in env.db.list_escalations()} == {"skipped", "sent"}
    assert env.esc.stats["alarms"] == 1


async def test_a_shorter_delay_in_new_settings_does_not_resend_old_steps(env):
    env.configure(steps=[STEP_WEB, STEP_MAIL])
    env.add()
    await env.esc.tick(T0 + 5 * MIN)
    env.configure(steps=[{"delay_min": 1, "webhook": True, "recipients": []}, {"delay_min": 1, "webhook": True, "recipients": []}])
    await env.esc.tick(T0 + 20 * MIN)                          # trin 1 er sendt; trin 2 forfalder nu — kun det sendes
    assert [h["events"][0]["step"] for h in env.hooks] == [1, 2]


async def test_repeat_of_the_last_step_is_limited(env):
    env.configure(repeat_min=5, repeat_max=2)
    env.add()
    for minutes in (5, 9, 10, 14, 15, 20, 60):
        await env.esc.tick(T0 + minutes * MIN)
    steps = [h["events"][0]["step"] for h in env.hooks]
    assert steps == [1, 2, 3] and env.hooks[1]["events"][0]["repeat"] is True and env.hooks[0]["events"][0]["repeat"] is False


# ------------------------------------------------------------------ stop

@pytest.mark.parametrize("how", ["ack", "gone", "shelved"])
async def test_stops_when_acknowledged_gone_or_shelved(env, how):
    env.configure()
    a = env.add()
    await env.esc.tick(T0 + 2 * MIN)
    if how == "ack":
        a["state"] = "active_ack"
    elif how == "gone":
        a["state"] = "rtn_unack"
    else:
        env.alarms.state.pop(a["key"])                         # en udsat alarm forlader alarmtilstanden
    await env.esc.tick(T0 + 30 * MIN)
    assert env.hooks == []


async def test_a_worsened_alarm_starts_a_new_run_and_old_rows_are_cleaned(env):
    env.configure()
    env.add()
    await env.esc.tick(T0 + 5 * MIN)
    assert len(env.hooks) == 1 and len(env.db.list_escalations()) == 1
    env.add(raised_at=T0 + 100 * MIN)                          # H -> HH: raised_at nulstilles = ny forekomst
    await env.esc.tick(T0 + 101 * MIN)
    assert [r["raised_at"] for r in env.db.list_escalations()] == []      # den gamle forekomst er væk og ryddet
    await env.esc.tick(T0 + 105 * MIN)
    assert len(env.hooks) == 2


async def test_disabled_notifications_or_escalation_send_nothing(env):
    env.add()
    await env.esc.tick(T0 + 60 * MIN)                          # eskalering ikke slået til
    env.configure()
    env.notifier.update({"enabled": False})
    await env.esc.tick(T0 + 60 * MIN)
    assert env.hooks == [] and env.db.list_escalations() == []
    env.notifier.update({"enabled": True})
    await env.esc.tick(T0 + 61 * MIN)
    assert len(env.hooks) == 1


async def test_priority_filter_and_system_keys(env):
    env.configure()
    env.add(key="tag:Lav:high", priority="low")
    env.add(key="sys:notify", priority="high", kind="sys")
    await env.esc.tick(T0 + 60 * MIN)
    assert env.hooks == []
    env.notifier.update({"min_priority": "low"})
    await env.esc.tick(T0 + 61 * MIN)
    assert [e["key"] for h in env.hooks for e in h["events"]] == ["tag:Lav:high"]


# ------------------------------------------------------------------ genstart

async def test_no_duplicate_after_restart(env):
    env.configure(steps=[STEP_WEB, STEP_MAIL])
    env.add()
    await env.esc.tick(T0 + 5 * MIN)
    assert len(env.hooks) == 1
    db2 = Database(env.tmp / "scada.db")                       # "genstart": ny proces, samme database og samme alarmtilstand
    try:
        again = EscalationService(db2, env.alarms, env.notifier, env.audit)
        await again.tick(T0 + 6 * MIN)
        assert len(env.hooks) == 1                             # trin 1 sendes ikke igen
        await again.tick(T0 + 15 * MIN)
        assert len(env.hooks) == 1 and len(env.rec.mails) == 1  # trin 2 kommer, som planlagt
        await again.tick(T0 + 16 * MIN)
        assert len(env.rec.mails) == 1
    finally:
        db2.close()


async def test_concurrent_ticks_claim_a_step_only_once(env):
    env.configure()
    env.add()
    await asyncio.gather(env.esc.tick(T0 + 6 * MIN), env.make().tick(T0 + 6 * MIN))
    assert len(env.hooks) == 1


# ------------------------------------------------------------------ alarmflod

async def test_a_flood_gives_one_message_per_step(env):
    env.configure()
    for i in range(45):
        env.add(key=f"tag:T{i}:high", tag=f"T{i}", message=f"Alarm {i}")
    await env.esc.tick(T0 + 5 * MIN)
    assert len(env.hooks) == 1
    assert len(env.hooks[0]["events"]) == 20 and env.hooks[0]["more"] == 25      # højst 20 vist, resten "+N flere"
    assert env.esc.stats["alarms"] == 45 and env.esc.stats["messages"] == 1
    assert len(env.db.list_escalations()) == 45                                 # men alle er reserveret (ingen dubletter senere)


async def test_hourly_cap_defers_without_losing_and_sends_when_room(env):
    env.configure(max_per_hour=1)
    env.add(key="tag:A:high", tag="A", raised_at=T0)
    await env.esc.tick(T0 + 5 * MIN)
    assert len(env.hooks) == 1
    env.add(key="tag:B:high", tag="B", raised_at=T0 + 10 * MIN)
    await env.esc.tick(T0 + 16 * MIN)                           # B er forfalden, men loftet er nået
    await env.esc.tick(T0 + 20 * MIN)
    assert len(env.hooks) == 1 and env.esc.stats["deferred"] == 2
    assert env.db.list_escalations()[-1]["key"] == "tag:A:high"   # B er ikke reserveret
    await env.esc.tick(T0 + 66 * MIN)                           # en time efter første besked
    assert len(env.hooks) == 2 and env.hooks[1]["events"][0]["key"] == "tag:B:high"


async def test_cap_cannot_be_reset_by_ack_shelving_or_flapping_alarms(env):
    env.configure(max_per_hour=2)
    for i in range(2):
        env.add(key=f"tag:F{i}:high", tag=f"F{i}", raised_at=T0 + i * 10 * MIN)
        await env.esc.tick(T0 + i * 10 * MIN + 5 * MIN)
        env.alarms.state.pop(f"tag:F{i}:high")                  # kvitteret og væk / udsat: forekomstens rækker ryddes
        await env.esc.tick(T0 + i * 10 * MIN + 6 * MIN)
    assert len(env.hooks) == 2 and env.db.list_escalations() == []
    env.add(key="tag:HH:high", tag="HH", raised_at=T0 + 20 * MIN)       # en ny (flappende) forekomst
    await env.esc.tick(T0 + 26 * MIN)
    assert len(env.hooks) == 2 and env.esc.stats["deferred"] == 1       # loftet gælder stadig
    assert "holdes tilbage" in env.esc.problem(T0 + 26 * MIN)
    await env.esc.tick(T0 + 66 * MIN)                          # første besked er over en time gammel
    assert len(env.hooks) == 3


async def test_clear_messages_count_under_the_cap(env):
    env.configure(on_clear=True, max_per_hour=1)
    a = env.add()
    await env.esc.tick(T0 + 5 * MIN)                           # besked 1 (loftet nået)
    env.esc.on_alarm_event(a, "clear", T0 + 6 * MIN)
    a["state"] = "rtn_unack"
    await env.esc.tick(T0 + 7 * MIN)
    assert len(env.hooks) == 1 and env.esc.stats["clears"] == 0        # "ophørt" venter på plads under loftet
    await env.esc.tick(T0 + 66 * MIN)
    assert len(env.hooks) == 2 and env.hooks[1]["events"][0]["event"] == "clear"


# ------------------------------------------------------------------ fejl: nye forsøg, afbrydelse

async def test_failed_step_is_retried_but_limited(env):
    env.configure()
    env.add()
    env.rec.status = 500
    await env.esc.tick(T0 + 5 * MIN)
    assert env.esc.stats["failed"] == 1 and {r["status"] for r in env.db.list_escalations()} == {"failed"}
    n = len(env.rec.requests)
    await env.esc.tick(T0 + 7 * MIN)                           # for tæt på forrige forsøg
    assert len(env.rec.requests) == n
    for minutes in (10.5, 16, 22, 40):
        await env.esc.tick(T0 + minutes * MIN)
    assert env.esc.stats["messages"] == 3 and env.esc.stats["failed"] == 3      # højst 3 forsøg i alt
    assert "kan ikke sendes" in env.esc.problem(T0 + 40 * MIN)


async def test_a_retry_that_succeeds_ends_the_escalation_of_the_step(env):
    env.configure()
    env.add()
    env.rec.status = 500
    await env.esc.tick(T0 + 5 * MIN)
    env.rec.status = 200
    before = len(env.rec.requests)
    await env.esc.tick(T0 + 11 * MIN)
    assert len(env.rec.requests) == before + 1 and env.esc.fail_streak == 0
    await env.esc.tick(T0 + 40 * MIN)
    assert len(env.rec.requests) == before + 1
    assert {r["status"] for r in env.db.list_escalations()} == {"sent"}


async def test_cancelled_delivery_is_audited_and_marked_for_retry(env):
    env.configure()
    env.add()

    async def hang(*args, **kwargs):
        await asyncio.sleep(100)

    env.notifier.deliver = hang
    task = asyncio.create_task(env.esc.tick(T0 + 5 * MIN))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.05)
    assert env.esc.stats["cancelled"] == 1 and {r["status"] for r in env.db.list_escalations()} == {"failed"}
    row = env.db.list_audit(5, "alarm.escalation")[0]
    assert row["result"] == "error" and row["message"] == "afbrudt"


async def test_a_dead_channel_does_not_hold_back_other_steps(env):
    env.configure(steps=[STEP_WEB, STEP_MAIL])
    env.add(key="tag:A:high", tag="A", raised_at=T0)
    env.add(key="tag:B:high", tag="B", raised_at=T0 - 20 * MIN)          # B er allerede ved trin 2 (e-mail)
    gate = asyncio.Event()
    real = env.notifier.deliver

    async def slow_webhook(batch, **kw):
        if kw.get("channels") == ("webhook",):
            await gate.wait()
        return await real(batch, **kw)

    env.notifier.deliver = slow_webhook
    task = asyncio.create_task(env.esc.tick(T0 + 5 * MIN, wait=False))
    await task
    await asyncio.sleep(0.2)
    assert len(env.rec.mails) == 1 and env.hooks == []         # e-mailen kom frem, mens webhook stadig hænger
    gate.set()
    await asyncio.gather(*list(env.esc._inflight))
    assert len(env.hooks) == 1


async def test_partial_failure_retries_only_the_missing_channel(env):
    env.configure(steps=[{"delay_min": 5, "webhook": True, "recipients": ["vagt@laces.dk"]}])
    env.add()
    env.rec.mail_exc = RuntimeError("smtp nede")
    await env.esc.tick(T0 + 5 * MIN)
    assert len(env.hooks) == 1 and env.esc.stats["failed"] == 1
    row = env.db.list_escalations()[0]
    assert row["status"] == "failed" and json.loads(row["done"]) == ["webhook"]       # webhook er leveret
    mails = len(env.rec.mails)
    env.rec.mail_exc = None
    await env.esc.tick(T0 + 11 * MIN)
    assert len(env.hooks) == 1                                 # webhook får ikke trinnet igen
    assert len(env.rec.mails) == mails + 1                     # e-mailen kommer ved genforsøget
    row = env.db.list_escalations()[0]
    assert row["status"] == "sent" and json.loads(row["done"]) == ["email", "webhook"] and env.esc.fail_streak == 0
    await env.esc.tick(T0 + 40 * MIN)
    assert len(env.hooks) == 1 and len(env.rec.mails) == mails + 1


async def test_clear_goes_only_to_channels_that_received_the_escalation(env):
    env.configure(on_clear=True, steps=[{"delay_min": 5, "webhook": True, "recipients": ["vagt@laces.dk"]}])
    a = env.add()
    env.rec.mail_exc = RuntimeError("smtp nede")
    await env.esc.tick(T0 + 5 * MIN)                           # webhook ok, e-mail fejlede
    env.esc.on_alarm_event(a, "clear", T0 + 6 * MIN)
    a["state"] = "rtn_unack"
    env.rec.mail_exc = None
    mails = len(env.rec.mails)
    await env.esc.tick(T0 + 7 * MIN)
    assert [h["events"][0]["event"] for h in env.hooks] == ["escalate", "clear"]
    assert len(env.rec.mails) == mails                         # e-mailmodtageren fik aldrig eskaleringen og får heller ikke "ophørt"


async def test_ack_during_the_notifiers_own_retries_stops_the_message(env):
    env.configure()
    a = env.add()
    env.notifier.retry_delays = (0.3, 0.3, 0.3)
    env.rec.status = 500
    task = asyncio.create_task(env.esc.tick(T0 + 5 * MIN))
    await asyncio.sleep(0.1)
    a["state"] = "active_ack"                                  # kvitteret, mens forsøg igen venter
    await task
    assert len(env.rec.requests) == 1                          # ingen "ikke kvitteret" efter kvitteringen
    assert env.esc.stats["failed"] == 0 and env.esc.stats["stopped"] == 1 and env.esc.fail_streak == 0
    assert env.db.list_escalations()[0]["status"] == "skipped"
    row = env.db.list_audit(5, "alarm.escalation")[0]
    assert row["result"] == "ok" and "stoppet" in row["message"]
    await env.esc.tick(T0 + 40 * MIN)
    assert len(env.rec.requests) == 1


async def test_keep_filters_only_the_acked_alarms_in_a_batch(env):
    env.configure()
    a = env.add(key="tag:A:high", tag="A")
    env.add(key="tag:B:high", tag="B")
    env.notifier.retry_delays = (0.3, 0.3, 0.3)
    env.rec.fail_first = 1
    task = asyncio.create_task(env.esc.tick(T0 + 5 * MIN))
    await asyncio.sleep(0.1)
    a["state"] = "active_ack"
    await task
    assert [e["key"] for e in env.hooks[-1]["events"]] == ["tag:B:high"]       # kun den stadig ukvitterede sendes ved genforsøget


async def test_cancel_mid_delivery_keeps_the_channel_that_already_got_it(env):
    env.configure(steps=[{"delay_min": 5, "webhook": True, "recipients": ["vagt@laces.dk"]}])
    env.add()
    env.rec.mail_exc = RuntimeError("smtp nede")
    env.notifier.retry_delays = (30.0, 30.0, 30.0)             # e-mailen venter på næste forsøg, mens webhook allerede er igennem
    task = asyncio.create_task(env.esc.tick(T0 + 5 * MIN))
    await asyncio.sleep(0.3)
    assert len(env.hooks) == 1
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.05)
    row = env.db.list_escalations()[0]
    assert row["status"] == "failed" and json.loads(row["done"]) == ["webhook"] and env.esc.stats["cancelled"] == 1
    env.rec.mail_exc = None                                    # "genstart": genforsøget sender kun e-mailen
    env.notifier.retry_delays = (0.0, 0.0, 0.0)
    mails = len(env.rec.mails)
    await env.esc.tick(T0 + 11 * MIN)
    assert len(env.hooks) == 1 and len(env.rec.mails) == mails + 1
    assert env.db.list_escalations()[0]["status"] == "sent"


async def test_alarms_filtered_by_keep_get_skipped_and_no_clear(env):
    env.configure(on_clear=True)
    a = env.add(key="tag:A:high", tag="A")
    env.add(key="tag:B:high", tag="B")
    env.notifier.retry_delays = (0.3, 0.3, 0.3)
    env.rec.fail_first = 1
    task = asyncio.create_task(env.esc.tick(T0 + 5 * MIN))
    await asyncio.sleep(0.1)
    a["state"] = "active_ack"                                  # A kvitteres, før genforsøget; kun B sendes
    await task
    rows = {r["key"]: (r["status"], json.loads(r["done"] or "[]")) for r in env.db.list_escalations()}
    assert rows == {"tag:A:high": ("skipped", []), "tag:B:high": ("sent", ["webhook"])}
    env.esc.on_alarm_event(a, "clear", T0 + 7 * MIN)           # A ophører: den fik aldrig trinnet, så ingen "ophørt"
    a["state"] = "rtn_unack"
    await env.esc.tick(T0 + 8 * MIN)
    assert "clear" not in [e["event"] for h in env.hooks for e in h["events"]]


def test_old_escalation_table_is_migrated_additively(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.executescript("CREATE TABLE alarm_escalations (key TEXT NOT NULL, raised_at REAL NOT NULL, step INTEGER NOT NULL, sent_at REAL NOT NULL, "
                      "batch TEXT NOT NULL DEFAULT '', cleared INTEGER NOT NULL DEFAULT 0, info TEXT NOT NULL DEFAULT '', "
                      "PRIMARY KEY (key, raised_at, step));"
                      "INSERT INTO alarm_escalations(key, raised_at, step, sent_at, batch) VALUES ('tag:T:high', 5.0, 1, 6.0, 'b');")
    con.close()
    db = Database(path)
    try:
        r = db.list_escalations()[0]
        assert (r["status"], r["attempts"], r["targets"], r["done"], r["cleared"]) == ("sent", 1, "", "", 0)
        assert db.claim_escalation("tag:T:high", 5.0, 2, 7.0, "b2", "{}") and db.escalation_done("tag:T:high", 5.0, 2) == []
    finally:
        db.close()
    Database(path).close()                                     # en gang til: ingen fejl (kolonnerne findes)


# ------------------------------------------------------------------ ophørt

async def test_clear_message_goes_to_those_escalated_and_survives_restart(env):
    env.configure(on_clear=True, steps=[STEP_WEB, STEP_MAIL])
    a = env.add()
    await env.esc.tick(T0 + 5 * MIN)
    env.esc.on_alarm_event(a, "clear", T0 + 7 * MIN)           # alarmen går væk
    a["state"] = "rtn_unack"
    db2 = Database(env.tmp / "scada.db")
    try:
        again = EscalationService(db2, env.alarms, env.notifier, env.audit)
        await again.tick(T0 + 8 * MIN)
        assert len(env.hooks) == 2 and env.hooks[1]["events"][0]["event"] == "clear" and env.hooks[1]["events"][0]["step"] == 1
        assert env.rec.mails == []                              # kun trin 1 blev sendt (webhook)
        await again.tick(T0 + 9 * MIN)
        assert len(env.hooks) == 2 and again.stats["clears"] == 1
    finally:
        db2.close()


async def test_no_clear_message_without_the_option_or_without_escalation(env):
    env.configure(on_clear=False)
    a = env.add()
    await env.esc.tick(T0 + 5 * MIN)
    env.esc.on_alarm_event(a, "clear", T0 + 7 * MIN)
    b = env.add(key="tag:B:high", tag="B")                      # aldrig eskaleret
    env.notifier.update({"escalation": {"on_clear": True}})
    env.esc.on_alarm_event(b, "clear", T0 + 7 * MIN)
    a["state"] = b["state"] = "rtn_unack"
    await env.esc.tick(T0 + 8 * MIN)
    assert len(env.hooks) == 1


# ------------------------------------------------------------------ fejl, audit og hemmeligheder

async def test_failed_delivery_is_counted_audited_and_not_repeated(env):
    env.configure()
    env.add()
    env.rec.status = 500
    await env.esc.tick(T0 + 5 * MIN)
    assert env.esc.stats["failed"] == 1 and env.esc.recent[-1]["ok"] is False and "HTTP 500" in env.esc.recent[-1]["error"]
    row = env.db.list_audit(5, "alarm.escalation")[0]
    assert row["result"] == "error" and "HTTP 500" in row["message"]


async def test_audit_records_step_and_recipients_but_no_secrets(env, caplog):
    caplog.set_level("DEBUG")
    env.configure(steps=[STEP_WEB, STEP_MAIL])
    env.add()
    await env.esc.tick(T0 + 5 * MIN)
    await env.esc.tick(T0 + 20 * MIN)
    rows = env.db.list_audit(10, "alarm.escalation")
    details = [json.loads(r["detail"]) if isinstance(r["detail"], str) else r["detail"] for r in rows]
    assert sorted(d["step"] for d in details) == [1, 2]
    mail = next(d for d in details if d["step"] == 2)
    assert mail["recipient_count"] == 2 and mail["recipient_domains"] == ["laces.dk"]          # antal og domæne, aldrig adresser
    text = json.dumps(rows, default=str)
    assert "vagt@" not in text and "chef@" not in text and all(r["username"] == "system" and r["result"] == "ok" for r in rows)
    assert "vagt@" not in caplog.text and "chef@" not in caplog.text
    for secret in (URL, "SECRET-WEBHOOK-ID-123", TOKEN, SMTP_PW):
        assert secret not in text and secret not in caplog.text


async def test_secrets_never_reach_status_or_error_text(env):
    env.configure()
    env.add()
    env.rec.raise_exc = httpx.ConnectError(f"boom {URL} {TOKEN}")
    await env.esc.tick(T0 + 5 * MIN)
    shown = json.dumps(env.esc.status()) + json.dumps(env.notifier.public())
    for secret in (URL, "SECRET-WEBHOOK-ID-123", TOKEN, SMTP_PW):
        assert secret not in shown


async def test_step_with_a_channel_that_was_switched_off_fails_visibly(env):
    env.configure()
    env.add()
    env.notifier._cache = None
    env.notifier.secrets.delete_secret("notifications", "webhook_url")          # (ligner en kanal der ikke længere kan bruges)
    await env.esc.tick(T0 + 5 * MIN)
    assert env.esc.stats["failed"] == 1 and "Webhook-adressen er ikke sat" in env.esc.recent[-1]["error"]


# ------------------------------------------------------------------ validering

@pytest.mark.parametrize("body, message", [
    ({"enabled": True, "steps": []}, "mindst ét trin"),
    ({"enabled": True, "steps": [STEP_WEB] * 4}, "højst 3 trin"),
    ({"steps": [{"delay_min": 0, "webhook": True}]}, "Ventetiden"),
    ({"steps": [{"delay_min": 1441, "webhook": True}]}, "Ventetiden"),
    ({"steps": [{"delay_min": 5.5, "webhook": True}]}, "Ventetiden"),
    ({"steps": [{"delay_min": True, "webhook": True}]}, "Ventetiden"),
    ({"steps": [{"webhook": True, "recipients": ["ikke-en-mail"]}]}, "gyldige e-mailadresser"),
    ({"steps": [{"webhook": True, "recipients": ["a@b.dk"] * 11}]}, "gyldige e-mailadresser"),
    ({"steps": [{"webhook": "ja"}]}, "sand eller falsk"),
    ({"steps": [{"webhook": True, "uventet": 1}]}, "Trin 1 er ugyldigt"),
    ({"steps": ["x"]}, "Trin 1 er ugyldigt"),
    ({"enabled": True, "steps": [{"delay_min": 5}]}, "ingen modtager"),
    ({"default_delay_min": 0}, "Standardventetiden"),
    ({"repeat_min": -1}, "Gentagelsen"),
    ({"repeat_max": 0}, "Antal gentagelser"),
    ({"max_per_hour": 0}, "Loftet"),
    ({"max_per_hour": 201}, "Loftet"),
    ({"enabled": "ja"}, "sand eller falsk"),
    ({"uventet": 1}, "Ukendt felt"),
])
def test_escalation_validation(env, body, message):
    with pytest.raises(ServiceError, match=message) as exc:
        env.notifier.update({"escalation": body})
    assert exc.value.status == 400
    assert env.notifier.config()["escalation"]["steps"] == [] and env.notifier.config()["escalation"]["enabled"] is False   # intet gemt


def test_escalation_requires_the_channels_it_uses(env):
    env.notifier.update({"email": {"enabled": False}})
    with pytest.raises(ServiceError, match="e-mail er ikke slået til"):
        env.notifier.update({"escalation": {"enabled": True, "steps": [STEP_MAIL]}})
    env.notifier.update({"webhook": {"enabled": False}})
    with pytest.raises(ServiceError, match="webhook er ikke slået til"):
        env.notifier.update({"escalation": {"enabled": True, "steps": [STEP_WEB]}})
    env.notifier.update({"webhook": {"enabled": True}, "escalation": {"enabled": True, "steps": [STEP_WEB]}})
    with pytest.raises(ServiceError, match="webhook er ikke slået til"):      # en kanal kan ikke slås fra, mens et trin bruger den
        env.notifier.update({"webhook": {"enabled": False}})


def test_config_roundtrip_dedupes_recipients_and_ignores_a_broken_saved_section(env):
    env.notifier.update({"escalation": {"steps": [{"webhook": False, "recipients": ["A@b.dk", "a@B.dk", "c@d.dk"]}], "default_delay_min": 30}})
    esc = env.notifier.public()["config"]["escalation"]
    assert esc["steps"] == [{"delay_min": None, "webhook": False, "recipients": ["A@b.dk", "c@d.dk"]}] and esc["default_delay_min"] == 30
    from app.services import sysconfig
    sysconfig.save_section(env.tmp, "notifications", {"enabled": True, "escalation": {"enabled": True, "steps": "ødelagt"}})
    env.notifier._cache = None
    assert env.notifier.config()["enabled"] is True and env.notifier.config()["escalation"]["enabled"] is False


# ------------------------------------------------------------------ API og hele vejen

def test_api_edit_is_admin_only_and_audited(api):
    api.post("/api/users", json={"username": "tek", "role": "engineer", "password": "Hemmelig-kode-12345"})
    eng = TestClient(api.app)
    eng.post("/api/auth/login", json={"username": "tek", "password": "Hemmelig-kode-12345"})
    eng.post("/api/auth/password", json={"old_password": "Hemmelig-kode-12345", "new_password": "Nyt-hemmeligt-kode-9876"})
    body = {"escalation": {"enabled": True, "steps": [{"webhook": True}]}}
    assert eng.put("/api/system/notifications", json=body).status_code == 403
    assert TestClient(api.app).put("/api/system/notifications", json=body).status_code == 401
    assert api.get("/api/system/notifications").json()["config"]["escalation"]["enabled"] is False
    bad = api.put("/api/system/notifications", json=body)                 # webhook er ikke slået til
    assert bad.status_code == 400 and "webhook" in bad.json()["error"]
    ok = api.put("/api/system/notifications", json={"enabled": True, "webhook": {"enabled": True, "url": URL, "token": TOKEN},
                                                    "escalation": {"enabled": True, "default_delay_min": 20,
                                                                   "steps": [{"delay_min": 5, "webhook": True},
                                                                             {"recipients": ["vagt@laces.dk"]}]}})
    assert ok.status_code == 400 and "e-mail er ikke slået til" in ok.json()["error"]
    ok = api.put("/api/system/notifications", json={"enabled": True, "webhook": {"enabled": True, "url": URL, "token": TOKEN},
                                                    "escalation": {"enabled": True, "default_delay_min": 20, "steps": [
                                                        {"delay_min": 5, "webhook": True}, {"webhook": True}]}})
    assert ok.status_code == 200, ok.text
    data = ok.json()
    assert data["config"]["escalation"]["steps"][1]["delay_min"] is None and data["escalation_status"]["waiting"] == 0
    audit = api.get("/api/audit?limit=50").json()
    entry = next(a for a in audit if a["action"] == "system.notifications.config")
    assert "escalation.steps" in entry["detail"]["changed"] and entry["detail"]["escalation_steps"][0]["delay_min"] == 5
    assert entry["detail"]["escalation_steps"][1]["recipients"] == 0 and isinstance(entry["detail"]["escalation_steps"][0]["recipients"], int)
    for text in (ok.text, api.get("/api/system/notifications").text, json.dumps(audit)):
        for secret in (URL, "SECRET-WEBHOOK-ID-123", TOKEN):
            assert secret not in text


def test_end_to_end_ack_and_shelving_stop_the_escalation(api, mock_plc):
    rec = Recorder()
    transport = httpx.MockTransport(rec.handler)
    n = api.app.state.notifier
    n._client_factory = lambda: httpx.AsyncClient(transport=transport, timeout=5)
    n.retry_delays = (0.0, 0.0, 0.0)
    r = api.put("/api/system/notifications", json={"enabled": True, "webhook": {"enabled": True, "url": URL},
                                                   "escalation": {"enabled": True, "steps": [{"delay_min": 5, "webhook": True}]}})
    assert r.status_code == 200, r.text
    for name, reg in (("Fejl", "plc1:coil:4"), ("Ekstra", "plc1:coil:5")):
        assert api.post("/api/tags", json={"name": name, "source": reg, "description": name, "alarm_on": "true"}).status_code == 201
    mock_plc.state.coils[4] = True
    mock_plc.state.coils[5] = True
    keys = {"tag:Fejl:state", "tag:Ekstra:state"}
    _wait(lambda: keys <= {a["key"] for a in api.get("/api/alarms").json()["active"]})
    esc = api.app.state.escalation
    esc.clock = lambda: time.time() + 6 * MIN
    assert api.post("/api/alarms/ack", json={"keys": ["tag:Fejl:state"]}).status_code == 200
    assert api.post("/api/alarms/shelve", json={"key": "tag:Ekstra:state", "minutes": 60, "reason": "Sensor mistænkes defekt"}).status_code == 200
    asyncio.run(esc.tick())
    assert rec.requests == [] and esc.status()["messages"] == 0       # kvitteret og udsat: ingen eskalering
    api.post("/api/alarms/unshelve", json={"key": "tag:Ekstra:state"})
    _wait(lambda: "tag:Ekstra:state" in {a["key"] for a in api.get("/api/alarms").json()["active"]})
    esc.clock = time.time
    asyncio.run(esc.tick())                                            # genindsat = ny forekomst, endnu ikke forfalden
    assert rec.requests == []
    esc.clock = lambda: time.time() + 6 * MIN
    asyncio.run(esc.tick())
    assert [e["key"] for r in rec.requests for e in json.loads(r.content)["events"]] == ["tag:Ekstra:state"]
    st = api.get("/api/system/notifications").json()["escalation_status"]
    assert st["alarms"] == 1 and st["messages"] == 1 and st["recent"][0]["step"] == 1
    metrics = api.get("/metrics")
    if metrics.status_code == 200:
        assert "scada_escalation_messages_total 1" in metrics.text


def test_status_shows_an_escalation_problem_without_looping_into_notifications():
    from app.services.health import assess
    probs = assess({"uptime_s": 1000, "plcs": [], "alarms": {}, "escalation": {"problem": "Eskaleringer kan ikke sendes (3 i træk): x"}})["problems"]
    p = next(p for p in probs if "Eskaleringer" in p["message"])
    assert p["level"] == "warn" and p["code"].startswith("notify")           # sys:notify* giver aldrig selv en notifikation
