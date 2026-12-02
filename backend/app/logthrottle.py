"""Begrænsning af gentagne fejl i loggen (DRI-3).

En løkke, der fejler ved hver runde (fx trend-skrivning på en fuld disk), må ikke fylde journalen.
- Første fejl pr. (nøgle, fejltype, første argument) logges med stak; derefter højst hvert `interval_s` (600 s) med "(gentaget N gange)".
  En ANDEN meddelelse eller undtagelsestype under samme nøgle logges straks (den er en ny fejl).
- `ok(nøgle)` kaldes ved succes. "i orden igen" logges kun, hvis en fejl faktisk er logget/undertrykt siden sidste "i orden", og højst
  hvert `interval_s` (flapping fejl → ok → fejl giver ikke ny stak og ny "i orden" hver gang; tilstanden bevares i vinduet).
- Tilstanden udløber af sig selv, når der ikke er kommet fejl i `interval_s` (så nøgler uden ok() ikke hænger). `failing` tæller kun
  nøgler med fejl inden for vinduet og uden en succes siden.
Trådsikker; tællerne vises på /metrics.
"""

from __future__ import annotations

import logging
import sys
import threading
import time
from collections.abc import Callable
from typing import Any

INTERVAL_S = 600.0


class _State:
    __slots__ = ("last_log", "last_err", "suppressed", "total", "failing", "owes_ok", "last_ok_log")

    def __init__(self, now: float):
        self.last_log = now
        self.last_err = now
        self.suppressed = 0            # fejl siden sidste logning
        self.total = 1                 # fejl i alt i denne række
        self.failing = True            # ingen succes siden sidste fejl
        self.owes_ok = True            # en fejl er logget/undertrykt siden sidste "i orden igen"
        self.last_ok_log: float | None = None


class LogThrottle:
    def __init__(self, interval_s: float = INTERVAL_S, clock: Callable[[], float] = time.monotonic):
        self.interval_s = interval_s
        self._clock = clock
        self._lock = threading.Lock()
        self._state: dict[tuple[str, str], _State] = {}
        self.suppressed_total = 0       # fejl der IKKE kom i loggen (tæller på /metrics)
        self.errors_total = 0

    def _expire(self, now: float) -> None:
        # gamle tilstande fjernes; en der skylder en "i orden igen" bevares længere, så en sen ok() kan melde det (men ikke for evigt)
        for k in [k for k, st in self._state.items()
                  if now - st.last_err >= (10 * self.interval_s if st.owes_ok else self.interval_s)]:
            del self._state[k]
        for st in self._state.values():           # uden ok() i et helt vindue: hverken "failing" eller skyldig en "i orden"
            if now - st.last_err >= self.interval_s:
                st.failing = False

    @staticmethod
    def _signature(msg: str, args: tuple[Any, ...]) -> str:
        exc = sys.exc_info()[0]       # den undtagelse der håndteres lige nu (kald fra en `except`)
        return f"{exc.__name__ if exc else ''}|{msg}|{args[0] if args else ''}"

    def error(self, key: str, msg: str, *args: Any, exc_info: bool = False, logger: logging.Logger | None = None) -> bool:
        """Log en gentagelig fejl. → om den blev skrevet til loggen (ellers talt og undertrykt). Kald fra en `except`, hvis exc_info."""
        lg = logger or logging.getLogger("scada.throttle")
        now = self._clock()
        sig = (key, self._signature(msg, args))
        with self._lock:
            self.errors_total += 1
            self._expire(now)
            st = self._state.get(sig)
            if st is None:
                self._state[sig] = _State(now)
                note = ""
            else:
                st.total += 1
                st.last_err = now
                st.failing = True
                st.owes_ok = True
                if now - st.last_log >= self.interval_s:
                    note = f" (gentaget {st.suppressed + 1} gange)"
                    st.suppressed = 0
                    st.last_log = now
                else:
                    st.suppressed += 1
                    self.suppressed_total += 1
                    return False
        lg.error(msg + note, *args, exc_info=exc_info)
        return True

    def ok(self, key: str, logger: logging.Logger | None = None, what: str = "") -> bool:
        """Nøglen lykkedes. → om "i orden igen" blev logget (kun hvis en fejl er set siden sidst, og højst hvert vindue)."""
        now = self._clock()
        total = 0
        with self._lock:
            for (k, _), st in self._state.items():
                if k != key:
                    continue
                st.failing = False
                if st.owes_ok and (st.last_ok_log is None or now - st.last_ok_log >= self.interval_s):
                    st.owes_ok = False
                    st.last_ok_log = now
                    total += st.total
        if not total:
            return False
        (logger or logging.getLogger("scada.throttle")).warning("%s: i orden igen (efter %d fejl)", what or key, total)
        return True

    def failing(self) -> int:
        now = self._clock()
        with self._lock:
            self._expire(now)
            return len({k for (k, _), st in self._state.items() if st.failing})

    def stats(self) -> dict[str, int]:
        return {"errors": self.errors_total, "suppressed": self.suppressed_total, "failing": self.failing()}

    def reset(self) -> None:
        with self._lock:
            self._state.clear()
            self.suppressed_total = self.errors_total = 0


log_throttle = LogThrottle()
