"""Ugeprogrammer — ren beregning (ingen I/O): hvilken værdi ønskes nu, og hvornår skifter den.

- Tider er lokal dansk vægur-tid (SCADA_TZ): 06:00 er 06:00 året rundt, også omkring sommertid.
- Sommertid (TID-2, efter RFC 5545 §3.3.5 som kalendere og cron): et klokkeslæt, der ikke findes natten til sommertid
  (02:00-03:00), flyttes frem med hullets længde — 02:15 gælder kl. 03:15, 02:30 kl. 03:30. Det gælder start og slut ens,
  så 02:15-02:45 udføres 03:15-03:45. Ved skift til vintertid findes 02:00-03:00 to gange; et klokkeslæt gælder første
  gang (så en periode ikke slår fra og til igen, og ingen værdi skrives to gange).
  Perioderne vurderes som tidsintervaller [start, slut) i virkeligheden, ikke på vægurtiden.
- En periode "22:00–06:00" går over midnat og hører til startdagen.
- Overlapper perioder, vinder den der står senest i listen.
- En undtagelse (fx ferie) gælder hele datoer [fra, til] og erstatter ugeplanen; value None = standardværdien.
- Uden for perioder gælder standardværdien; er den None, ønskes ingen bestemt værdi (programmet skriver ikke).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from .sysconfig import scada_timezone_name

TZ = ZoneInfo(scada_timezone_name())   # SCADA_TZ, ellers den gemte (System › Konfiguration › Tid), ellers Europe/Copenhagen
DAY_NAMES = ["man", "tir", "ons", "tor", "fre", "lør", "søn"]
_HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)\Z|^24:00\Z")


@dataclass(frozen=True)
class Entry:
    days: frozenset[int]  # 1 = mandag … 7 = søndag
    start: int            # minutter efter midnat
    end: int              # minutter efter midnat (1440 = 24:00); end < start = over midnat
    value: float


@dataclass(frozen=True)
class Exception_:
    date_from: date
    date_to: date
    value: float | None


@dataclass(frozen=True)
class Program:
    entries: tuple[Entry, ...]
    exceptions: tuple[Exception_, ...]
    default: float | None


def parse_hhmm(text: str) -> int:
    m = _HHMM.match(text or "")
    if not m:
        raise ValueError(f"Ugyldigt klokkeslæt '{text}' — brug TT:MM (00:00-24:00)")
    return 1440 if text == "24:00" else int(m.group(1)) * 60 + int(m.group(2))


def fmt_hhmm(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def program_from(data: dict[str, Any]) -> Program:
    """Fra validerede data (som gemt) til et Program."""
    return Program(
        entries=tuple(Entry(frozenset(e["days"]), parse_hhmm(e["start"]), parse_hhmm(e["end"]), float(e["value"]))
                      for e in data.get("entries", [])),
        exceptions=tuple(Exception_(date.fromisoformat(x["date_from"]), date.fromisoformat(x["date_to"]),
                                    None if x.get("value") is None else float(x["value"]))
                         for x in data.get("exceptions", [])),
        default=None if data.get("default_value") is None else float(data["default_value"]),
    )


def _at(d: date, minutes: int) -> float:
    """Tidsstemplet for vægurtiden `minutes` (0-1440) på dagen `d`. Et klokkeslæt, der ikke findes (sommertidshullet), flyttes
    frem med hullets længde (02:30 → 03:30); et gentaget (vintertid) gælder første gang. 1440 er midnat efter dagen."""
    if minutes >= 1440:
        d, minutes = d + timedelta(days=1), 0
    return datetime.combine(d, time(minutes // 60, minutes % 60), TZ).timestamp()   # fold=0: offset før skiftet


def _active(e: Entry, local: datetime) -> bool:
    """Ligger tidspunktet i perioden [start, slut)? Startdagen er i dag eller (over midnat) i går."""
    t = local.timestamp()
    today = local.date()
    for d in (today, today - timedelta(days=1)):
        if d.isoweekday() not in e.days:
            continue
        end_day = d if e.start < e.end else d + timedelta(days=1)    # slut ≤ start = over midnat
        if _at(d, e.start) <= t < _at(end_day, e.end):
            return True
    return False


def desired(p: Program, now: datetime) -> float | None:
    local = now.astimezone(TZ)
    d = local.date()
    for x in reversed(p.exceptions):
        if x.date_from <= d <= x.date_to:
            return p.default if x.value is None else x.value
    for e in reversed(p.entries):
        if _active(e, local):
            return e.value
    return p.default


def changes(p: Program, start: datetime, days: int = 7) -> list[tuple[datetime, float | None]]:
    """Skift i [start, start + days): (tidspunkt, ny værdi). Første element er værdien ved `start`."""
    local = start.astimezone(TZ)
    candidates: list[float] = []
    for i in range(days + 1):
        d = local.date() + timedelta(days=i)
        candidates.append(_at(d, 0))
        for e in p.entries:
            for m in (e.start, e.end):
                if m < 1440:
                    candidates.append(_at(d, m))
    end = local + timedelta(days=days)
    start_ts, end_ts = local.timestamp(), end.timestamp()   # (tidsstempler: datetimes med samme tzinfo sammenlignes på vægurtiden)
    out: list[tuple[datetime, float | None]] = [(local, desired(p, local))]
    for ts in sorted({t for t in candidates if start_ts < t < end_ts}):
        c = datetime.fromtimestamp(ts, TZ)
        v = desired(p, c)
        if v != out[-1][1]:
            out.append((c, v))
    return out


def week_segments(p: Program, monday: date) -> list[list[dict[str, Any]]]:
    """Ugeoversigt til visning: pr. dag (man–søn) en liste af {from, to, value} i minutter."""
    out = []
    for i in range(7):
        d = monday + timedelta(days=i)
        start = datetime.combine(d, time(0, 0), TZ)
        segs: list[dict[str, Any]] = []
        for t, v in changes(p, start, 1):
            m = t.astimezone(TZ).hour * 60 + t.astimezone(TZ).minute if t.astimezone(TZ).date() == d else 1440
            if segs:
                segs[-1]["to"] = m
            segs.append({"from": m, "to": 1440, "value": v})
        out.append([s for s in segs if s["to"] > s["from"]])
    return out
