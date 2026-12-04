"""HTTP-klient mod én HypervisionPLC.

Det ENESTE sted i SCADA-serveren der taler REST med en PLC (ARCHITECTURE.md, lag 4a).

Designvalg fra docs/HYPERVISIONPLC_ANALYSE.md:
- Én vedvarende keep-alive-forbindelse og serielle kald (HTTPS-serveren har kun 2
  sockets og er heap-følsom ved bursts).
- Ét Bearer-token genbruges; re-login kun ved 401 (PLC'en har 8 session-pladser delt
  med alle brugere — gentagne logins ville smide andre ud).
- Uversioneret `/api/...` (PLC BUG-485: `/api/v1` mangler bl.a. `/api/login`).
- Rate-budget pr. PLC + backoff ved 429.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from dataclasses import dataclass
from typing import Any

import httpx

from .errors import (
    PlcApiError,
    PlcAuthError,
    PlcError,
    PlcForbidden,
    PlcRateLimited,
    PlcUnreachable,
    extract_error_message,
)
from .ratelimit import TokenBucket

log = logging.getLogger(__name__)

def _age(value: Any) -> int | None:
    """`age_ms` fra /api/ext: et endeligt, ikke-negativt tal, ellers None (ukendt — ældre firmware eller ugyldigt svar)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        return None
    return int(value)


def coerce_register(value: Any, where: str = "register") -> int:
    """PLC-værdi → heltal. Bool → 0/1; heltal-flydende (5.0) accepteres. `None`, tekst og decimaltal afvises
    med PlcApiError i stedet for TypeError eller stille afkortning (log: kilden til den ugyldige værdi)."""
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    log.warning("Ugyldig registerværdi fra PLC: %s = %r", where, value)
    raise PlcApiError(f"Ugyldig værdi fra PLC i {where}: {value!r}")


# Bulk-grænser fra PLC'ens api_handlers.cpp
BULK_MAX = {"hr": 200, "ir": 200, "coil": 256, "di": 256}
_BULK_PATH = {"hr": "hr", "ir": "ir", "coil": "coils", "di": "di"}
_BULK_KEY = {"hr": "registers", "ir": "registers", "coil": "coils", "di": "inputs"}

BACKOFF_START_S = 1.0
BACKOFF_MAX_S = 30.0


class PlcClient:
    def __init__(
        self,
        base_url: str,
        username: str,
        password: str,
        *,
        rate: float = 5.0,
        burst: int = 5,
        timeout: float = 5.0,
        verify_tls: bool = True,
        name: str = "plc",
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.name = name
        self._username = username
        self._password = password
        self._http = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=timeout,
            verify=verify_tls,
            limits=httpx.Limits(max_connections=1, max_keepalive_connections=1),
            transport=transport,
        )
        self._bucket = TokenBucket(rate, burst)
        self._lock = asyncio.Lock()
        self._token: str | None = None
        self._backoff_s = 0.0
        self._backoff_until = 0.0
        self.request_count = 0

    # ------------------------------------------------------------------ basis

    async def close(self) -> None:
        await self._http.aclose()

    async def logout(self) -> None:
        """Frigiv session-pladsen på PLC'en. Fejl ignoreres bevidst: logout er
        best-effort ved nedlukning, og PLC'en lader alligevel tokenet udløbe efter 30 min."""
        async with self._lock:
            if self._token is None:
                return
            try:
                await self._send("POST", "/api/logout")
            except PlcError as exc:
                log.debug("logout mod %s fejlede: %s", self.name, exc.message)
            self._token = None

    @property
    def has_session(self) -> bool:
        return self._token is not None

    async def request(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: dict[str, Any] | None = None,
        accept: tuple[int, ...] = (),
        urgent: bool = False,
        timing: dict[str, float] | None = None,
    ) -> Any:
        """Udfør et autentificeret kald og returnér den parsede JSON-body. Statuskoder i `accept`
        returnerer også body'en (fx /api/ext-skrivning, hvor 502/504 bærer slavens resultat).
        `urgent`: sendes selv om PLC'en for nylig bad os vente (429) — kun til sikkerhedsskrivninger som at nulstille en
        puls; rate-budgettet overholdes stadig."""
        async with self._lock:
            if self._token is None:
                await self._login_locked()
            resp = await self._send(method, path, json=json, params=params, urgent=urgent, timing=timing)
            if resp.status_code == 401:
                # Token udløbet/revokeret (fx efter en ACL-ændring på PLC'en): ét nyt login.
                log.info("PLC %s afviste token (401) — logger ind igen", self.name)
                self._token = None
                await self._login_locked()
                resp = await self._send(method, path, json=json, params=params, urgent=urgent, timing=timing)
            if resp.status_code in accept:
                body, _ = _parse(resp)
                if isinstance(body, dict):
                    return body
            return self._handle(resp)

    async def _login_locked(self) -> None:
        try:
            resp = await self._send("POST", "/api/login", auth=(self._username, self._password), use_token=False)
        except PlcUnreachable as exc:
            # Login er ikke selve kaldet: intet af det, kaldet skulle gøre (fx en skrivning), er sendt — også en read-timeout her
            exc.unsent = True
            raise
        if resp.status_code == 401:
            body, text = _parse(resp)
            raise PlcAuthError(
                "Login afvist af PLC: " + extract_error_message(401, body, text)
                + f" — PLC'en godkender ikke brugeren '{self._username}' med den gemte adgangskode. Tjek brugeren på PLC'en "
                  "(er den slettet, eller er adgangskoden ændret, fx efter en flash med sletning?), eller sæt adgangskoden igen under PLC'er",
                status=401,
            )
        body = self._handle(resp)
        token = body.get("token") if isinstance(body, dict) else None
        if not isinstance(token, str) or not token.strip():
            raise PlcAuthError(
                "PLC'en returnerede intet session-token ved login (kræver firmware med POST /api/login)"
            )
        self._token = token.strip()
        log.info("Logget ind på PLC %s som %s", self.name, self._username)

    async def _send(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: dict[str, Any] | None = None,
        auth: tuple[str, str] | None = None,
        use_token: bool = True,
        urgent: bool = False,
        timing: dict[str, float] | None = None,
    ) -> httpx.Response:
        wait = self._backoff_until - time.monotonic()
        if wait > 0 and not urgent:
            raise PlcRateLimited(f"PLC'en har bedt os vente (429) — prøver igen om {wait:.0f} s", status=429)
        await self._bucket.acquire()
        headers = {}
        if use_token and self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        try:
            self.request_count += 1
            if timing is not None:
                timing["sent"] = time.time()       # vægur lige før selve kaldet (efter rate-budget og evt. login)
            resp = await self._http.request(method, path, json=json, params=params, auth=auth, headers=headers)
            if timing is not None:
                timing["received"] = time.time()
            return resp
        except httpx.PoolTimeout as exc:
            # ingen ledig forbindelse i puljen: kaldet blev aldrig sendt
            raise PlcUnreachable(f"Ingen ledig forbindelse til PLC'en ({self.base_url})", unsent=True) from exc
        except httpx.ConnectTimeout as exc:
            raise PlcUnreachable(f"PLC'en svarede ikke inden for tidsgrænsen ({self.base_url})", connect=True) from exc
        except httpx.ConnectError as exc:
            raise PlcUnreachable(f"Kan ikke forbinde til PLC ({self.base_url}): {exc}", connect=True) from exc
        except httpx.TimeoutException as exc:
            raise PlcUnreachable(f"PLC'en svarede ikke inden for tidsgrænsen ({self.base_url})") from exc
        except httpx.HTTPError as exc:
            raise PlcUnreachable(f"Kan ikke forbinde til PLC ({self.base_url}): {exc}") from exc

    def _handle(self, resp: httpx.Response) -> Any:
        body, text = _parse(resp)
        status = resp.status_code
        if 200 <= status < 300:
            self._backoff_s = 0.0
            if body is None:
                raise PlcApiError(f"Ugyldigt JSON-svar fra PLC (HTTP {status})", status=status)
            return body
        message = extract_error_message(status, body, text)
        if status == 429:
            self._backoff_s = BACKOFF_START_S if self._backoff_s == 0 else min(self._backoff_s * 2, BACKOFF_MAX_S)
            self._backoff_until = time.monotonic() + self._backoff_s
            raise PlcRateLimited(f"PLC'en afviste kaldet (rate-limit): {message}", status=429)
        if status == 401:
            raise PlcAuthError(f"PLC'en afviste login: {message}", status=401)
        if status == 403:
            raise PlcForbidden(f"PLC-brugeren mangler rettighed: {message}", status=403)
        raise PlcApiError(message, status=status)

    # ---------------------------------------------------------- PLC-endpoints

    async def read_bulk(self, kind: str, start: int, count: int) -> dict[int, int]:
        """Bulk-læs et sammenhængende område. Returnerer {adresse: værdi} (bool som 0/1)."""
        if kind not in BULK_MAX:
            raise ValueError(f"ukendt registertype: {kind}")
        if not 1 <= count <= BULK_MAX[kind]:
            raise ValueError(f"count for {kind} skal være 1-{BULK_MAX[kind]}")
        body = await self.request(
            "GET", f"/api/registers/{_BULK_PATH[kind]}", params={"start": start, "count": count}
        )
        items = body.get(_BULK_KEY[kind]) if isinstance(body, dict) else None
        if not isinstance(items, list):
            raise PlcApiError(f"Uventet svar fra PLC på bulk-læsning af {kind}: mangler '{_BULK_KEY[kind]}'")
        result: dict[int, int] = {}
        for item in items:
            if not isinstance(item, dict) or "addr" not in item or "value" not in item:
                continue
            result[int(item["addr"])] = coerce_register(item["value"], f"{kind} {item['addr']}")
        return result

    async def read_ext(self, base: str, kind: str, start: int, count: int, *, max_age_ms: int | None = None,
                       wait_ms: int | None = None, prio: str | None = None, ages: bool = False) -> list[Any]:
        """Læs `count` (1-16) værdier fra en ekstern slave via /api/ext → [(værdi, status), ...].
        status: ok | pending (ingen værdi endnu) | error. Værdien er None når der ikke er en gyldig værdi.
        `ages=True`: [(værdi, status, alder_ms), ...] — alderen af PLC'ens cache-værdi (None hvis PLC'en ikke sender den)."""
        if not 1 <= count <= EXT_MAX:
            raise ValueError(f"count skal være 1-{EXT_MAX}")
        params: dict[str, Any] = {"count": count}
        if max_age_ms is not None:
            params["max_age"] = max(0, int(max_age_ms))
        if wait_ms is not None:
            params["wait"] = max(0, min(2000, int(wait_ms)))
        if prio == "high":
            # PLC-firmware med FEAT-515 køer læsningen som sine egne; ældre firmware ignorerer parameteren
            params["prio"] = "high"
        body = await self.request("GET", f"{base}/{_EXT_TYPE[kind]}/{start}", params=params)
        if not isinstance(body, dict):
            raise PlcApiError("Uventet svar fra PLC på /api/ext")
        values: list[Any]
        states: list[Any]
        age_list: list[Any]
        if count > 1 and isinstance(body.get("values"), list):
            values = body["values"]
            raw_states = body.get("states")
            states = raw_states if isinstance(raw_states, list) else ["ok"] * len(values)
            raw_ages = body.get("ages_ms")
            age_list = raw_ages if isinstance(raw_ages, list) else []
        else:
            values, states, age_list = [body.get("value")], [body.get("status", "ok")], [body.get("age_ms")]
        if len(values) < count or len(states) < len(values):
            raise PlcApiError(f"Uventet svar fra PLC på /api/ext: {len(values)} værdier, forventede {count}")
        if not ages:
            return [(values[i], str(states[i])) for i in range(count)]
        return [(values[i], str(states[i]), _age(age_list[i] if i < len(age_list) else None)) for i in range(count)]

    async def write_ext(self, base: str, kind: str, addr: int, value: Any, datatype: str = "uint",
                        wait_ms: int = 1500, urgent: bool = False) -> str:
        """Skriv én værdi (hr) eller coil til en ekstern slave og vent på slavens svar.
        → "ok" (bekræftet), "timeout" (ikke bekræftet i tide — skrivningen KAN være udført, læs tilbage)
        eller "queued" (kan ikke bekræftes). Slavens "error" kastes som PlcApiError."""
        payload: dict[str, Any] = {"value": bool(value)} if kind == "coil" else {"value": value, "type": datatype}
        body = await self.request("POST", f"{base}/{_EXT_TYPE[kind]}/{addr}", params={"wait": wait_ms}, json=payload,
                                  accept=(502, 504), urgent=urgent)
        result = body.get("result") if isinstance(body, dict) else None
        if result in ("ok", "queued", "timeout"):
            return str(result)
        if result == "error":
            raise PlcApiError("Slaven svarede med en fejl på skrivningen (fx ugyldig adresse eller skrivebeskyttet)", status=502)
        raise PlcApiError(f"Uventet svar fra PLC på skrivning til ekstern slave: {body}", status=502)

    async def logic_program(self, program_id: int) -> dict[str, Any]:
        body = await self.request("GET", f"/api/logic/{program_id}")
        if not isinstance(body, dict):
            raise PlcApiError(f"Uventet svar fra PLC for ST-program {program_id}")
        return body

    async def logic_programs(self) -> list[dict[str, Any]]:
        body = await self.request("GET", "/api/logic")
        programs = body.get("programs") if isinstance(body, dict) else None
        return programs if isinstance(programs, list) else []

    async def logic_globals(self) -> list[dict[str, Any]]:
        body = await self.request("GET", "/api/logic/globals")
        items = body.get("globals") if isinstance(body, dict) else None
        return items if isinstance(items, list) else []

    async def bindings(self, urgent: bool = False) -> list[dict[str, Any]]:
        """ST-variabel↔register-bindinger (program, name, type, direction, register_type HR/DI/Coil, register_addr)."""
        body = await self.request("GET", "/api/bindings", urgent=urgent)
        items = body.get("bindings") if isinstance(body, dict) else None
        return [b for b in items if isinstance(b, dict)] if isinstance(items, list) else []

    async def write_logic_var(self, program: int, name: str, value: Any, urgent: bool = False) -> Any:
        """Skriv en ST-variabel på navn (PLC-firmware v7.9.68.141+, FEAT-503)."""
        return await self._write_var(f"/api/logic/{program}/var", name, value, urgent)

    async def write_global(self, name: str, value: Any, urgent: bool = False) -> Any:
        """Skriv en GLOBAL_VAR på navn (PLC-firmware v7.9.68.141+, FEAT-503)."""
        return await self._write_var("/api/logic/globals/var", name, value, urgent)

    async def _write_var(self, path: str, name: str, value: Any, urgent: bool = False) -> Any:
        try:
            return await self.request("POST", path, json={"name": name, "value": value}, urgent=urgent)
        except PlcApiError as exc:
            # Ældre firmware kender ikke endpointet: 404/405 uden firmwarens egen "not found"-tekst for variablen
            text = exc.message.lower()
            if exc.status in (404, 405) and "not found." not in text and "global_var" not in text:
                raise PlcApiError("PLC-firmwaren kan ikke skrive ST-variabler — opdatér PLC'en til v7.9.68.141 eller nyere "
                                  "(eller bind variablen til et register og skriv registret)", status=exc.status) from exc
            raise

    async def write_hr(self, addr: int, value: int | float, datatype: str = "uint", urgent: bool = False) -> Any:
        return await self.request("POST", f"/api/registers/hr/{addr}", json={"value": value, "type": datatype},
                                  urgent=urgent)

    async def write_coil(self, addr: int, value: bool, urgent: bool = False) -> Any:
        return await self.request("POST", f"/api/registers/coils/{addr}", json={"value": bool(value)}, urgent=urgent)

    async def uptime_ms(self) -> int | None:
        """PLC'ens driftstid i ms (GET /api/status, B.2) — falder kun, når PLC'en er genstartet. None, hvis svaret ikke har
        et gyldigt `uptime_ms`."""
        body = await self.request("GET", "/api/status")
        value = body.get("uptime_ms") if isinstance(body, dict) else None
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
            return None
        return int(value)

    async def sse_status(self) -> dict[str, Any]:
        body = await self.request("GET", "/api/events/status")
        if not isinstance(body, dict):
            raise PlcApiError("Uventet svar fra PLC på /api/events/status")
        return body

    async def get_ntp(self) -> NtpStatus:
        """PLC'ens tidskilde og -status (GET /api/ntp, B.12)."""
        timing: dict[str, float] = {}      # tiden omkring selve HTTP-kaldet: ikke ventetiden på låsen, rate-budgettet eller et login
        body = await self.request("GET", "/api/ntp", timing=timing)
        now = time.time()
        return parse_ntp(body, timing.get("sent", now), timing.get("received", now))

    async def set_ntp(self, *, enabled: bool, server: str, timezone: str, sync_interval_min: int) -> Any:
        """Sæt PLC'ens tidskilde (POST /api/ntp, CHECK_AUTH_WRITE). Anvendes straks på PLC'en, men gemmes først varigt ved `save_config`.
        Alle fire felter sendes altid (PLC'en tolker et manglende tekstfelt som en tom pointer). Længder og interval kontrolleres her,
        fordi PLC'en afkorter stille ved for lange tekster."""
        for label, text in (("NTP-server", server), ("Tidszone", timezone)):
            if not isinstance(text, str) or not text.strip() or len(text) > NTP_TEXT_MAX or any(ord(c) < 32 for c in text):
                raise ValueError(f"{label}: skal være 1-{NTP_TEXT_MAX} tegn")
        if isinstance(sync_interval_min, bool) or not isinstance(sync_interval_min, int) or not 1 <= sync_interval_min <= 1440:
            raise ValueError("Synkroniseringsinterval: 1-1440 minutter")
        return await self.request("POST", "/api/ntp", json={"enabled": bool(enabled), "server": server, "timezone": timezone,
                                                             "sync_interval_min": sync_interval_min})

    async def save_config(self) -> Any:
        """Gem PLC'ens hele konfiguration varigt (POST /api/system/save) — også andre ændringer, der kun ligger i PLC'ens RAM."""
        return await self.request("POST", "/api/system/save", json={})


NTP_TEXT_MAX = 47   # PLC'ens NTP-server og tidszone er 48 tegn inkl. afslutning (NTP_SERVER_MAX_LEN / NTP_TZ_MAX_LEN)


@dataclass(frozen=True)
class NtpStatus:
    """PLC'ens tidsopsætning og -status (GET /api/ntp). `epoch` er Unix-tid (UTC, hele sekunder), kun når PLC'en er synkroniseret.
    `sent_at`/`received_at`: SCADA's vægur lige før og efter kaldet — afvigelsen regnes ud fra midtpunktet (svartiden trækkes fra)."""
    enabled: bool
    server: str
    timezone: str
    sync_interval_min: int | None
    synced: bool
    sync_count: int | None
    error_count: int | None
    epoch: int | None
    last_sync_age_ms: int | None
    local_time: str
    sent_at: float
    received_at: float

    def config(self) -> dict[str, Any]:
        return {"enabled": self.enabled, "server": self.server, "timezone": self.timezone,
                "sync_interval_min": self.sync_interval_min}


def _int_or_none(value: Any) -> int | None:
    """Et endeligt heltal (også 0), ellers None — aldrig ren truthiness (0 er en lovlig værdi)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return int(value)


def parse_ntp(body: Any, sent_at: float, received_at: float) -> NtpStatus:
    """GET /api/ntp-svaret → NtpStatus. Et svar uden de to grundfelter afvises (PlcApiError) i stedet for at give gæt."""
    if not isinstance(body, dict) or not isinstance(body.get("enabled"), bool) or not isinstance(body.get("synced"), bool):
        raise PlcApiError("Uventet svar fra PLC på /api/ntp: mangler 'enabled' og 'synced'")
    synced = body["synced"]
    epoch = _int_or_none(body.get("epoch")) if synced else None
    if epoch is not None and epoch <= 0:
        epoch = None      # 0 = ikke synkroniseret (PLC'ens egen konvention)
    return NtpStatus(
        enabled=body["enabled"], server=str(body.get("server") or ""), timezone=str(body.get("timezone") or ""),
        sync_interval_min=_int_or_none(body.get("sync_interval_min")), synced=synced,
        sync_count=_int_or_none(body.get("sync_count")), error_count=_int_or_none(body.get("error_count")),
        epoch=epoch, last_sync_age_ms=_int_or_none(body.get("last_sync_age_ms")) if synced else None,
        local_time=str(body.get("local_time") or ""), sent_at=sent_at, received_at=received_at)


EXT_MAX = 16  # højst 16 registre pr. /api/ext-kald
_EXT_TYPE = {"hr": "hr", "ir": "ir", "coil": "coils", "di": "di"}


def ext_base(source: Any) -> str:
    """URL-præfiks for en ekstern kilde (uden type og adresse)."""
    if source.bus == "rtu":
        return f"/api/ext/rtu/{source.slave}"
    if source.bus == "mbx":
        return f"/api/ext/mbx/{source.board}/{source.channel}/{source.slave}"
    raise ValueError("ikke en ekstern kilde")


def _parse(resp: httpx.Response) -> tuple[Any, str]:
    text = resp.text
    try:
        return resp.json(), text
    except ValueError:
        return None, text
