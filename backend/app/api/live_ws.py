"""WebSocket /ws/live — live-værdier til browseren.

Protokol:
  klient → {"type": "subscribe", "tags": ["A", "B"]}
  server → {"type": "snapshot", "values": {...}}          (straks efter subscribe)
  server → {"type": "delta", "values": {...}}             (kun ændrede, kun abonnerede tags)
  server → {"type": "plcs", "plcs": {key: {state, message, sse, remote}}}   (ved ændring, tjekkes hvert 2. s; remote = lokal/fjern-spærring, NY-12)
  server → {"type": "alarms", "summary": {...}, "active": [...]}   (ved abonnement og ved ændring)
  server → {"type": "error", "error": "..."}              (ugyldig besked; ved udløbet session lukkes med 4401)
  server → {"type": "ping", "ts": <unix-tid>}             (livstegn hvert HEARTBEAT_S s — UI-1: klientens vagt erklærer
                                                           forbindelsen tabt, hvis intet er kommet i 15 s, fx en halvåben
                                                           TCP-forbindelse bag en proxy, der aldrig lukkes pænt)

Sessionen gentjekkes hvert `ws_revalidate_s` og ved hver subscribe (BUGS v0.27.0 #4): er den væk (logout, udløbet,
deaktiveret, rolle/adgangskode ændret), sendes en fejl og forbindelsen lukkes med 4401; er tegningsadgangen ændret,
genberegnes hvad brugeren må se, og et nyt snapshot og alarmer sendes.

Sikkerhed (SIK-7): fremmed Origin afvises uden data (fejlbesked og 4403); højst MAX_WS_PER_USER åbne forbindelser pr. session
(over det: fejlbesked og 4429); højst SUBSCRIBE_MAX subscribe pr. SUBSCRIBE_WINDOW_S behandles (en byge samles til den seneste), over FLOOD_MAX beskeder pr. vindue lukkes (1008). `plcs`-
beskeden har kun en fejltekst (`message`) for engineer/admin, og begrænsede brugere får kun de PLC'er, deres tegninger bruger.
En åben forbindelse fornyer ikke sessionen (SIK-6), undtagen for rollen panel.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections import deque
from types import SimpleNamespace
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from ..logthrottle import log_throttle
from ..services.auth import CurrentUser, role_at_least
from .auth import client_ip, websocket_user
from .origin import origin_matches_host

router = APIRouter()
log = logging.getLogger(__name__)
MAX_TAGS = 2000
HEARTBEAT_S = 5.0
MAX_WS_PER_USER = 10          # åbne live-forbindelser pr. bruger (SIK-7); en fane bruger 1-2 (topbaren + siden)
SUBSCRIBE_MAX = 10            # højst så mange subscribe pr. SUBSCRIBE_WINDOW_S behandles pr. forbindelse; flere samles (den seneste vinder)
SUBSCRIBE_WINDOW_S = 10.0
FLOOD_MAX = 60                # flere beskeder end dette pr. vindue er en oversvømmelse: forbindelsen lukkes (1008)


STATUS_TTL_S = 0.5            # PLC-status beregnes højst så ofte for hele serveren — ikke pr. forbindelse og pr. gennemløb (PERF-3)


def _catalog(manager: Any) -> Any:
    """PLC'er og tags som det delte, gemte billede (PERF-1) — ingen SQL pr. kald. Kun en database uden `catalog()` (testdobbelt) læses direkte."""
    db = manager.db
    if hasattr(db, "catalog"):
        return db.catalog()
    return SimpleNamespace(plcs=db.list_plcs(), tags=db.list_tags())


def _allowed_plcs(manager: Any, visible: set[str] | None) -> set[str] | None:
    """PLC'er en begrænset bruger må se status for: dem, der har tags i brugerens synlige tags. None = alle (ingen begrænsning)."""
    if visible is None:
        return None
    return {t["plc"] for t in _catalog(manager).tags if t["name"] in visible}


def _shared_status(manager: Any) -> dict[str, dict[str, Any]]:
    """Status for ALLE PLC'er inkl. fejltekst — beregnet én gang pr. `STATUS_TTL_S` og delt mellem alle forbindelser. Må aldrig sendes
    uden om `_plc_summary` (som fjerner fejlteksten og de PLC'er, brugeren ikke må se, SIK-7)."""
    now = time.monotonic()
    gen = getattr(manager.db, "catalog_gen", None)     # slettet/omdøbt PLC slår igennem straks, ikke først efter TTL
    cached = getattr(manager, "_ws_status", None)
    if cached is not None and now - cached[0] < STATUS_TTL_S and cached[2] == gen:
        return cached[1]            # type: ignore[no-any-return]
    full: dict[str, dict[str, Any]] = {}
    plcs = _catalog(manager).plcs
    guard = getattr(manager, "write_guard", None)
    remote = guard.snapshot([p["key"] for p in plcs]) if guard is not None else {}   # NY-12: lokal/fjern-spærring pr. PLC
    for plc in plcs:
        st = manager.status(plc["key"])
        full[plc["key"]] = {"name": plc["name"], "state": st["state"], "message": st["message"], "sse": st.get("sse", {}).get("state")}
        if plc["key"] in remote:
            full[plc["key"]]["remote"] = remote[plc["key"]]
    try:
        manager._ws_status = (now, full, gen)
    except AttributeError:          # (en manager uden plads til attributten: ingen deling, men stadig korrekt)
        pass
    return full


def _plc_summary(manager: Any, user: CurrentUser, allowed: set[str] | None = None) -> dict[str, Any]:
    """PLC-status til brugeren. Fejlteksten (kan indeholde interne adresser) sendes kun til teknikere og admin (SIK-7);
    begrænsede brugere får kun de PLC'er, deres tegninger bruger. Det delte billede (`_shared_status`) filtreres HER, pr. bruger."""
    detailed = role_at_least(user.role, "engineer")
    return {key: {**st, "message": st["message"] if detailed else ""} for key, st in _shared_status(manager).items()
            if allowed is None or key in allowed}


async def _next_event(queue: asyncio.Queue, alarm_queue: asyncio.Queue,
                      timeout: float) -> tuple[dict[str, Any] | None, bool]:
    """Vent på næste live-delta og/eller alarmændring (højst `timeout` s) → (delta, alarm_changed).

    Begge get-tasks annulleres altid — også når vi selv annulleres midt i ventningen (WebSocket lukket);
    ellers hænger de og logges som "Task was destroyed but it is pending".
    """
    get_delta = asyncio.ensure_future(queue.get())
    get_alarm = asyncio.ensure_future(alarm_queue.get())
    try:
        done, _ = await asyncio.wait({get_delta, get_alarm}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in (get_delta, get_alarm):
            if not task.done():
                task.cancel()
    return (get_delta.result() if get_delta in done else None), get_alarm in done


@router.websocket("/ws/live")
async def live_ws(ws: WebSocket) -> None:
    health = ws.app.state.health_service
    # Samme origin-regel som HTTP-middlewaren (CSRF-forsvar, SIK-7), tjekket før der sendes noget data: en fremmed side kan ikke
    # få live-værdier med den besøgendes cookie. Uden Origin (ikke-browser) tillades som ved HTTP. Forbindelsen accepteres kun for at
    # kunne sende en fejlbesked og lukkekoden 4403 (afvist før accept ser en browser kun 1006), og lukkes uden at have sendt data.
    origin = ws.headers.get("origin")
    if origin and not origin_matches_host(origin, ws.headers.get("host", "")):
        health.ws_rejected["origin"] += 1
        log_throttle.error("ws.origin", "Live-forbindelse afvist fra %s: fremmed origin %r (host %r)", client_ip(ws), origin[:200],
                           ws.headers.get("host", "")[:200], logger=log)
        await ws.accept()
        with contextlib.suppress(Exception):
            await ws.send_json({"type": "error", "error": "Forbindelsen blev afvist: siden hører ikke til denne server (origin)"})
            await ws.close(code=4403)
        return
    await ws.accept()
    user = websocket_user(ws)
    if user is None:
        await ws.send_json({"type": "error", "error": "Du er ikke logget ind"})
        await ws.close(code=4401)
        return
    username = user.username
    session = user.token_hash       # loftet gælder pr. session (en fælles konto på flere skærme har én session pr. skærm)
    if health.ws_per_user.get(session, 0) >= MAX_WS_PER_USER:
        health.ws_rejected["limit"] += 1
        log_throttle.error("ws.limit", "Live-forbindelse afvist fra %s for '%s': allerede %d åbne forbindelser i sessionen",
                           client_ip(ws), user.username, MAX_WS_PER_USER, logger=log)
        await ws.send_json({"type": "error", "error": f"For mange åbne live-forbindelser for din bruger (højst {MAX_WS_PER_USER}) — luk nogle faner"})
        await ws.close(code=4429)
        return
    cache = ws.app.state.cache
    manager = ws.app.state.manager
    alarms = ws.app.state.alarm_service
    scope = ws.app.state.scope_service
    settings = ws.app.state.settings
    requested: set[str] = set()   # hvad klienten bad om
    wanted: set[str] = set()      # … begrænset til det brugeren må se
    visible: set[str] | None = None
    allowed_plcs: set[str] | None = None
    access = (user.role, user.drawings)
    received: deque[float] = deque()    # alle klientens beskeder inden for vinduet (flood-grænse)
    handled: deque[float] = deque()     # behandlede subscribe-beskeder inden for vinduet (almindelig grænse)
    pending: dict[str, Any] | None = None   # seneste subscribe, der ventede på plads i vinduet (de mellemliggende er overflødige)

    async def send_alarms(resend: bool = False) -> None:
        """`resend`: listen sendes igen, fordi brugerens synlighed er ændret (ikke fordi alarmerne er nye). Klienten markerer
        den så som et nyt udgangspunkt, og allerede ukvitterede alarmer, der nu bliver synlige, giver ikke lyd (NY-2)."""
        msg: dict[str, Any] = {"type": "alarms", "summary": alarms.summary(visible), "active": alarms.active(visible)}
        if resend:
            msg["resend"] = True
        await ws.send_json(msg)

    async def revalidate() -> bool:
        """→ False når sessionen er væk (forbindelsen er da lukket). Genberegner adgang hvis den er ændret."""
        nonlocal user, visible, wanted, access, allowed_plcs
        current = websocket_user(ws)
        if current is None:
            log.info("Live-forbindelse for '%s' lukket: sessionen er ikke længere gyldig", username)
            with contextlib.suppress(Exception):
                await ws.send_json({"type": "error", "error": "Din session er udløbet eller ændret — log ind igen"})
                await ws.close(code=4401)
            return False
        user = current
        # Genberegn også synligheden for en uændret bruger (kodeanalyse 2, G4): fjernes et tag fra en tegning, må en
        # begrænset bruger ikke blive ved med at få dets værdier, til siden genindlæses. Kun begrænsede brugere har en liste.
        new_visible = scope.visible_tags(current)
        allowed_plcs = _allowed_plcs(manager, new_visible)     # hvilke PLC'er der vises for begrænsede brugere (nye tags kan være kommet til)
        if (current.role, current.drawings) != access or new_visible != visible:
            access = (current.role, current.drawings)
            visible = new_visible
            wanted = requested if visible is None else requested & visible
            await ws.send_json({"type": "snapshot", "values": cache.snapshot(sorted(wanted))})
            await send_alarms(resend=True)
        return True

    def window_free() -> bool:
        now = time.monotonic()
        while handled and now - handled[0] > SUBSCRIBE_WINDOW_S:
            handled.popleft()
        return len(handled) < SUBSCRIBE_MAX

    async def apply_subscribe(tags: list[str]) -> bool:
        """Behandl en subscribe → False når forbindelsen er lukket (sessionen væk)."""
        nonlocal requested, wanted
        handled.append(time.monotonic())
        requested = set(tags)
        if not await revalidate():
            return False
        wanted = requested if visible is None else requested & visible
        await ws.send_json({"type": "snapshot", "values": cache.snapshot(sorted(wanted))})
        return True

    async def sender() -> None:
        nonlocal pending
        assert queue is not None and alarm_queue is not None     # (oprettet, før sender startes)
        last_status: dict[str, Any] | None = None
        last_check = last_ping = time.monotonic()
        await send_alarms()
        while True:
            delta, alarm_changed = await _next_event(queue, alarm_queue,
                                                     min(2.0, settings.ws_revalidate_s, HEARTBEAT_S))
            if time.monotonic() - last_ping >= HEARTBEAT_S:
                last_ping = time.monotonic()
                await ws.send_json({"type": "ping", "ts": time.time()})
            if pending is not None and window_free():       # en samlet subscribe, der ventede på plads i vinduet
                tags, pending = pending["tags"], None
                if not await apply_subscribe(tags):
                    return
            if time.monotonic() - last_check >= settings.ws_revalidate_s:
                last_check = time.monotonic()
                if not await revalidate():
                    return
            if alarm_changed:
                await send_alarms()
            if delta and wanted:
                filtered = {k: v for k, v in delta.items() if k in wanted}
                if filtered:
                    await ws.send_json({"type": "delta", "values": filtered})
            status = _plc_summary(manager, user, allowed_plcs)
            if status != last_status:
                await ws.send_json({"type": "plcs", "plcs": status})
                last_status = status

    # Alt der tælles eller abonneres på ligger inden for try/finally: en undtagelse (fx i visible_tags) må ikke lække pladser
    counted = False
    queue = alarm_queue = None
    send_task: asyncio.Task[None] | None = None
    try:
        health.ws_clients += 1
        health.ws_per_user[session] = health.ws_per_user.get(session, 0) + 1
        counted = True
        queue = cache.subscribe()
        alarm_queue = alarms.subscribe()
        visible = scope.visible_tags(user)
        allowed_plcs = _allowed_plcs(manager, visible)
        send_task = asyncio.create_task(sender())
        while True:
            msg = await ws.receive_json()
            now = time.monotonic()
            while received and now - received[0] > SUBSCRIBE_WINDOW_S:
                received.popleft()
            if len(received) >= FLOOD_MAX:       # en egentlig oversvømmelse (en normal byge samles nedenfor)
                health.ws_rejected["rate"] += 1
                log_throttle.error("ws.rate", "Live-forbindelse fra %s for '%s' lukket: over %d beskeder pr. %g s", client_ip(ws),
                                   user.username, FLOOD_MAX, SUBSCRIBE_WINDOW_S, logger=log)
                with contextlib.suppress(Exception):
                    await ws.send_json({"type": "error", "error": f"For mange beskeder (over {FLOOD_MAX} pr. {SUBSCRIBE_WINDOW_S:g} s) — forbindelsen lukkes"})
                    await ws.close(code=1008)
                return
            received.append(now)
            tags = msg.get("tags") if isinstance(msg, dict) and msg.get("type") == "subscribe" else None
            if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags) or len(tags) > MAX_TAGS:
                await ws.send_json({"type": "error",
                                    "error": f"Forventet {{'type':'subscribe','tags':[...]}} med max {MAX_TAGS} navne"})
                continue
            if not window_free():
                pending = {"tags": tags}       # behold kun den seneste; sendes, når vinduet tillader det
                continue
            pending = None
            if not await apply_subscribe(tags):
                return
    except WebSocketDisconnect:
        pass
    except ValueError:
        # Ikke-JSON fra klienten: luk pænt i stedet for at efterlade en hængende forbindelse.
        await ws.close(code=1003)
    finally:
        if send_task is not None:
            send_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await send_task
        if counted:
            health.ws_clients -= 1
            left = health.ws_per_user.get(session, 1) - 1
            if left > 0:
                health.ws_per_user[session] = left
            else:
                health.ws_per_user.pop(session, None)
        if queue is not None:
            cache.unsubscribe(queue)
        if alarm_queue is not None:
            alarms.unsubscribe(alarm_queue)
