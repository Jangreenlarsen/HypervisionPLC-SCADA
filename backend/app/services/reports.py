"""Drifts- og driftstidsrapporter ud fra trend-historikken og alarmhistorikken (NY-6, lag 3). Kun læsning.

**Driftstid** (til/fra-tag, fx "pumpe kører"): pr. dag/uge/måned i dansk tid (`energy.buckets`) driftstimer, antal starter og
længste/korteste kørsel.
- Rå punkter (de seneste `trend_days`): opsamleren gemmer ved ændring og hvert 5. minut uændret, så en værdi gælder til næste
  punkt, højst `MAX_HOLD_S`; derefter er tilstanden ukendt (hul — tæller hverken som kørende eller stoppet). En *start* er en
  overgang stop → kør, hvor stoppet er set (ikke efter et hul, ikke ved periodens start). En kørsel hører til den periode,
  den startede i, og måles til stoppet (en igangværende til sidste kendte tidspunkt).
- Rollup (ældre historik; 10-minuts- eller timerækker): driftstimer er stadig tidsvægtede og præcise (gennemsnit × dækket tid).
  Starter og kørselslængder udledes af hver rækkes min/max/sidste værdi og er derfor et MINIMUM med en usikkerhed på op til én
  rækkebredde (± 10 minutter, ± 1 time for timerækker) pr. start/stop: flere starter inden for samme række tælles som én
  (og en kort stop-start inden for rækken ses ikke). `precision_s` angiver rækkebredden for de kilder, der er brugt.
- Overgangen mellem rollup og rå punkter: en kørsel, der krydser grænsen, deles i to (den ene uden set start) — kun ét sted
  i en periode, og kun for tiden ældre end `trend_days`.

**Drift** (analogt tag): min, max og tidsvægtet gennemsnit pr. periode (rollup-rækkernes min/max/gennemsnit slås sammen uden
tab) og antal nye alarmer (`raise`) pr. tag fra alarmhistorikken.

Loft, så en Pi ikke lægges ned: højst `MAX_TAGS` tags, `MAX_BUCKETS` perioder, `MAX_SPAN_S` periode, `MAX_TAG_DAYS` tag-dage,
`MAX_RAW_ROWS` rå punkter pr. tag, `BUDGET_S` samlet regnetid og `MAX_CONCURRENT` samtidige rapporter. Beregningen kører i en
tråd (kalderen) på læseforbindelserne."""

from __future__ import annotations

import bisect
import logging
import threading
import time
from datetime import date, datetime, timedelta
from typing import Any, Iterator

from ..storage.trends_db import MAX_HOLD_S
from .auth import CurrentUser
from .energy import MAX_BUCKETS, PERIODS, TZ, buckets, default_range, label
from .errors import ServiceError
from .tagsource import TagSourceError, parse_source

log = logging.getLogger(__name__)

MAX_TAGS = 20
MAX_SPAN_S = 400 * 86400.0
MAX_TAG_DAYS = 3000.0
MAX_RAW_ROWS = 500_000
MAX_ALARM_ROWS = 100_000
BUDGET_S = 30.0
MAX_CONCURRENT = 2
ON_LEVEL = 0.5     # en bool-værdi på/over dette er "kører"


class Grid:
    """Sammenhængende kalenderperioder [start, slut) — opslag af periode for et tidspunkt og fordeling af et tidsrum."""

    def __init__(self, spans: list[tuple[float, float]]):
        self.spans = spans
        self.starts = [a for a, _ in spans]
        self.n = len(spans)
        self.end = spans[-1][1] if spans else 0.0

    def index(self, t: float) -> int | None:
        if not self.n or t >= self.end:
            return None
        i = bisect.bisect_right(self.starts, t) - 1
        return i if i >= 0 else None

    def spread(self, a: float, b: float) -> Iterator[tuple[int, float, float]]:
        """(periode, fra, til) for de dele af [a, b], der ligger i perioderne."""
        i = self.index(a) if a >= (self.starts[0] if self.n else 0.0) else 0
        if i is None:
            return
        while i < self.n and self.spans[i][0] < b:
            lo, hi = max(a, self.spans[i][0]), min(b, self.spans[i][1])
            if hi > lo:
                yield i, lo, hi
            i += 1


def hold_segments(before: tuple[float, float | None] | None, rows: list[tuple[float, float | None]], clip: float,
                  t_end: float, hold: float = MAX_HOLD_S) -> Iterator[tuple[float, float, float]]:
    """Kendte tidsrum (fra, til, værdi): en værdi gælder til næste punkt, højst `hold` sekunder (og ikke efter `t_end`). Et punkt uden
    værdi (hul) afslutter holdet. `before` (sidste punkt før rækkerne) gælder kun fra `clip` — som `TrendDatabase.series_ex`."""
    seq = ([before] if before is not None else []) + list(rows)
    for i, (ts, v) in enumerate(seq):
        if v is None:
            continue
        nxt = seq[i + 1][0] if i + 1 < len(seq) else float("inf")
        a = max(ts, clip)
        b = min(nxt, ts + hold, t_end)
        if b > a:
            yield a, b, float(v)


def guard(items: Any, deadline: float | None) -> Iterator[Any]:
    """Giv elementerne videre, men afbryd med en fejl, hvis regnetiden er brugt (tjekkes hvert 20.000. element) — så ét tungt tag
    ikke kan holde en tråd i minutter."""
    for k, item in enumerate(items):
        if deadline is not None and k % 20_000 == 0 and time.monotonic() > deadline:
            raise ServiceError(400, "Rapporten tog for lang tid — vælg færre tags eller en kortere periode")
        yield item


def _sources(hist: dict[str, Any], raw_used: bool) -> list[str]:
    out = [tier for tier, _w, _rows in hist["rollup"]]
    if raw_used:
        out.append("raw")
    return out


def _precision(sources: list[str]) -> int:
    return 3600 if "1h" in sources else 600 if "10m" in sources else 0


def runtime_stats(hist: dict[str, Any], grid: Grid, t_end: float, deadline: float | None = None) -> dict[str, Any]:
    """Driftstid for ét til/fra-tag (se modulets beskrivelse). `hist`: resultatet af `TrendDatabase.history`. `t_end`: ingen
    data efter dette tidspunkt tæller (nu)."""
    n = grid.n
    on_s = [0.0] * n
    known = [0.0] * n
    approx = [False] * n
    runs: list[tuple[float, float]] = []      # (starttidspunkt, varighed) for kørsler med set start

    # --- rollup-rækker: (ts, dur, vavg, vmin, vmax, vlast)
    cur: list[float] | None = None            # kørsel i gang: [start, varighed hidtil]
    prev_end: float | None = None
    prev_on: bool | None = None
    for _tier, width, rows in hist["rollup"]:
        for ts, dur, vavg, vmin, vmax, vlast in guard(rows, deadline):
            i = grid.index(ts + width / 2)
            adjacent = prev_end is not None and abs(prev_end - ts) < 1.0 and prev_on is not None
            if cur is not None and not adjacent:
                runs.append((cur[0], cur[1]))     # hul: kørslen afsluttes (en nedre grænse)
                cur = None
            if vmax is None or vmin is None or vlast is None:
                prev_end, prev_on = None, None    # række uden gyldig værdi
                continue
            on_row = max(0.0, min((vavg or 0.0) * dur, dur))
            if i is not None:
                known[i] += dur
                on_s[i] += on_row
                approx[i] = True
            has_on = vmax >= ON_LEVEL
            has_off = vmin < ON_LEVEL
            end_on = vlast >= ON_LEVEL
            # Sikker overgang stop → kør i rækken (højst én pr. række — et minimum): enten var den forrige række stoppet og der er
            # nu kørt, eller rækken har både stop og kørsel og slutter kørende (så kom kørslen efter et stop).
            rises = 1 if has_on and ((adjacent and prev_on is False) or (has_off and end_on)) else 0
            if rises:
                if cur is not None:
                    runs.append((cur[0], cur[1]))   # den forrige kørsel stoppede i denne række
                    cur = None
                if end_on:
                    cur = [float(ts), on_row]       # kørslen fortsætter i næste række
                else:
                    runs.append((float(ts), on_row))   # start og stop inden for samme række
            elif cur is not None:
                cur[1] += on_row
                if not end_on:
                    runs.append((cur[0], cur[1]))
                    cur = None
            prev_end, prev_on = ts + width, end_on
    if cur is not None:
        runs.append((cur[0], cur[1]))             # overgangen til rå punkter (se modulets beskrivelse)

    # --- rå punkter
    clip = max(hist["raw_from"], grid.starts[0] if n else 0.0)
    rcur: list[Any] | None = None                 # [start, slut, set start]
    pb: float | None = None
    pon: bool | None = None
    segs = 0

    def close() -> None:
        nonlocal rcur
        if rcur is not None and rcur[2]:
            runs.append((rcur[0], rcur[1] - rcur[0]))
        rcur = None

    for a, b, v in guard(hold_segments(hist["before"], hist["rows"], clip, t_end), deadline):
        segs += 1
        on = v >= ON_LEVEL
        for i, lo, hi in grid.spread(a, b):
            known[i] += hi - lo
            if on:
                on_s[i] += hi - lo
        touching = pb is not None and abs(a - pb) < 1e-6
        if on:
            if rcur is not None and touching and pon:
                rcur[1] = b
            else:
                close()
                rcur = [a, b, touching and pon is False]   # start kun, hvis stoppet er set lige før
        else:
            close()
        pb, pon = b, on
    close()

    per: list[list[float]] = [[] for _ in range(n)]
    for t, d in runs:
        j = grid.index(t)
        if j is not None:
            per[j].append(d)
    out = []
    for i, (a, b) in enumerate(grid.spans):
        if known[i] <= 0:
            out.append({"on_s": None, "starts": None, "longest_s": None, "shortest_s": None, "known_s": 0.0, "approx": False})
            continue
        out.append({"on_s": round(min(on_s[i], b - a), 1), "starts": len(per[i]),
                    "longest_s": round(max(per[i]), 1) if per[i] else None,
                    "shortest_s": round(min(per[i]), 1) if per[i] else None,
                    "known_s": round(known[i], 1), "approx": approx[i]})
    every = [d for t, d in runs if grid.index(t) is not None]
    span = sum(max(0.0, min(b, t_end) - a) for a, b in grid.spans)
    has_data = any(k > 0 for k in known)
    sources = _sources(hist, segs > 0)
    return {
        "buckets": out,
        "totals": {"on_s": round(sum(o["on_s"] or 0.0 for o in out), 1) if has_data else None,
                   "starts": len(every) if has_data else None,
                   "longest_s": round(max(every), 1) if every else None,
                   "shortest_s": round(min(every), 1) if every else None,
                   "known_s": round(sum(known), 1),
                   "coverage": round(min(1.0, sum(known) / span), 4) if span > 0 else None},
        "source": sources, "precision_s": _precision(sources),
    }


def analog_stats(hist: dict[str, Any], grid: Grid, t_end: float, deadline: float | None = None) -> dict[str, Any]:
    """Min, max og tidsvægtet gennemsnit pr. periode for ét analogt tag."""
    n = grid.n
    wsum = [0.0] * n
    dur = [0.0] * n
    lo: list[float | None] = [None] * n
    hi: list[float | None] = [None] * n
    approx = [False] * n

    def mark(i: int, vmin: float, vmax: float) -> None:
        if lo[i] is None or vmin < lo[i]:   # type: ignore[operator]
            lo[i] = vmin
        if hi[i] is None or vmax > hi[i]:   # type: ignore[operator]
            hi[i] = vmax

    for _tier, width, rows in hist["rollup"]:
        for ts, d, vavg, vmin, vmax, _vlast in guard(rows, deadline):
            i = grid.index(ts + width / 2)
            if i is None:
                continue
            approx[i] = True
            if vmin is not None and vmax is not None:
                mark(i, vmin, vmax)
            if d > 0 and vavg is not None:
                wsum[i] += vavg * d
                dur[i] += d
    clip = max(hist["raw_from"], grid.starts[0] if n else 0.0)
    for ts, v in guard(hist["rows"], deadline):
        i = grid.index(ts)
        if v is not None and i is not None and ts <= t_end:
            mark(i, v, v)
    segs = 0
    for a, b, v in guard(hold_segments(hist["before"], hist["rows"], clip, t_end), deadline):
        segs += 1
        for i, s0, s1 in grid.spread(a, b):
            wsum[i] += v * (s1 - s0)
            dur[i] += s1 - s0
            mark(i, v, v)
    out: list[dict[str, Any] | None] = []
    for i in range(n):
        if lo[i] is None or hi[i] is None:
            out.append(None)
            continue
        avg = wsum[i] / dur[i] if dur[i] > 0 else (lo[i] + hi[i]) / 2   # type: ignore[operator]
        out.append({"min": round(lo[i], 6), "max": round(hi[i], 6), "avg": round(avg, 6),   # type: ignore[arg-type]
                    "known_s": round(dur[i], 1), "approx": approx[i]})
    have = [o for o in out if o is not None]
    tot_d = sum(dur)
    totals: dict[str, Any] = {"min": None, "max": None, "avg": None}
    if have:
        totals = {"min": min(o["min"] for o in have), "max": max(o["max"] for o in have),
                  "avg": round(sum(wsum) / tot_d, 6) if tot_d > 0 else round(sum(o["avg"] for o in have) / len(have), 6)}
    sources = _sources(hist, bool(hist["rows"]) or segs > 0)
    return {"buckets": out, "totals": totals, "source": sources, "precision_s": _precision(sources)}


def is_bool_source(source: str) -> bool:
    try:
        return parse_source(source).datatype == "bool"
    except TagSourceError:
        return False


def parse_day(text: str | None, what: str) -> date | None:
    if text is None or not str(text).strip():
        return None
    try:
        return date.fromisoformat(str(text).strip())
    except ValueError:
        raise ServiceError(400, f"Ugyldig {what} '{text}' — brug ÅÅÅÅ-MM-DD") from None


def resolve_range(period: str, date_from: str | None, date_to: str | None, now: float) -> tuple[float, float]:
    """Perioden [start, slut) som tidspunkter. Datoerne er dage i dansk tid; `date_to` er med (til og med den dag). Uden datoer:
    de seneste hele perioder (som Energi)."""
    if period not in PERIODS:
        raise ServiceError(400, f"Ukendt opløsning '{period}' — brug dag (day), uge (week) eller måned (month)")
    d_from, d_to = parse_day(date_from, "fra-dato"), parse_day(date_to, "til-dato")
    if d_from is None and d_to is None:
        return default_range(period, now)

    def midnight(d: date) -> float:
        return datetime(d.year, d.month, d.day, tzinfo=TZ).timestamp()
    try:
        end = midnight(d_to + timedelta(days=1)) if d_to is not None else now
        start = midnight(d_from) if d_from is not None else default_range(period, end - 1.0)[0]
    except (OverflowError, ValueError, OSError):
        raise ServiceError(400, "Datoen ligger uden for det område, rapporterne kan beregnes for") from None
    if not start < end:
        raise ServiceError(400, "Fra-datoen skal ligge før til-datoen")
    if end - start > MAX_SPAN_S:
        raise ServiceError(400, "Perioden må højst være 400 dage")
    return start, end


class ReportService:
    def snapshot(self) -> dict[str, Any]:
        """Tællere til Status/metrics (kopi under låsen)."""
        with self._lock:
            return dict(self.stats)

    def __init__(self, trend_db: Any, tags: Any, alarms: Any, scope: Any):
        self.trend_db = trend_db
        self.tags = tags
        self.alarms = alarms
        self.scope = scope
        self._slots = threading.BoundedSemaphore(MAX_CONCURRENT)
        self._lock = threading.Lock()
        self.stats: dict[str, Any] = {"runs": 0, "rejected": 0, "busy": 0, "last_s": None}

    # ------------------------------------------------------------------ valg af tags
    def available_tags(self, user: CurrentUser) -> dict[str, Any]:
        """Tags brugeren må lave rapporter for (samme adgang som Trends) og som har historik eller optager den."""
        allowed = self.scope.trend_tags(user)
        stats = self.trend_db.stats()
        out = []
        for t in self.tags.list():
            if allowed is not None and t["name"] not in allowed:
                continue
            s = stats.get(t["name"], {})
            if not (t.get("trend") or s.get("samples")):
                continue
            out.append({"name": t["name"], "description": t["description"], "unit": t["unit"], "plc": t["plc"],
                        "decimals": t["decimals"], "is_bool": is_bool_source(t["source"]), "oldest": s.get("oldest")})
        return {"tags": out, "limits": {"max_tags": MAX_TAGS, "max_buckets": MAX_BUCKETS, "max_days": int(MAX_SPAN_S // 86400),
                                        "max_tag_days": int(MAX_TAG_DAYS)}}

    def _choose(self, user: CurrentUser, names: list[str], want_bool: bool) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
        names = list(dict.fromkeys(n.strip() for n in names if n and n.strip()))
        if not names:
            raise ServiceError(400, "Vælg mindst ét tag")
        if len(names) > MAX_TAGS:
            raise ServiceError(400, f"Højst {MAX_TAGS} tags ad gangen")
        allowed = self.scope.trend_tags(user)
        known = {t["name"]: t for t in self.tags.list()}
        chosen: list[dict[str, Any]] = []
        skipped: list[dict[str, str]] = []
        for n in names:
            t = known.get(n)
            if t is None or (allowed is not None and n not in allowed):
                skipped.append({"name": n, "reason": "Tagget findes ikke, eller du må ikke se det"})
            elif is_bool_source(t["source"]) != want_bool:
                skipped.append({"name": n, "reason": ("Tagget er ikke et til/fra-tag — brug driftsrapporten" if want_bool
                                                      else "Tagget er et til/fra-tag — brug driftstidsrapporten")})
            else:
                chosen.append(t)
        if not chosen:
            raise ServiceError(400, skipped[0]["reason"] if len(skipped) == 1 else "Ingen af de valgte tags kan bruges i denne rapport")
        return chosen, skipped

    # ------------------------------------------------------------------ rapporter
    def runtime(self, user: CurrentUser, names: list[str], period: str, date_from: str | None = None,
                date_to: str | None = None) -> dict[str, Any]:
        return self._run("runtime", user, names, period, date_from, date_to)

    def operation(self, user: CurrentUser, names: list[str], period: str, date_from: str | None = None,
                  date_to: str | None = None) -> dict[str, Any]:
        return self._run("operation", user, names, period, date_from, date_to)

    def _run(self, kind: str, user: CurrentUser, names: list[str], period: str, date_from: str | None,
             date_to: str | None) -> dict[str, Any]:
        if not self._slots.acquire(blocking=False):
            with self._lock:
                self.stats["busy"] += 1
            raise ServiceError(429, "En anden rapport beregnes lige nu — prøv igen om lidt")
        t0 = time.monotonic()
        try:
            return self._build(kind, user, names, period, date_from, date_to, t0)
        except ServiceError:
            with self._lock:
                self.stats["rejected"] += 1
            raise
        finally:
            self._slots.release()

    def _build(self, kind: str, user: CurrentUser, names: list[str], period: str, date_from: str | None, date_to: str | None,
               t0: float) -> dict[str, Any]:
        now = time.time()
        start, end = resolve_range(period, date_from, date_to, now)
        chosen, skipped = self._choose(user, names, want_bool=(kind == "runtime"))
        try:
            spans = buckets(period, start, end)
        except ValueError as exc:
            raise ServiceError(400, str(exc)) from None
        grid = Grid(spans)
        t_end = min(grid.end, now)
        days = max(0.0, t_end - spans[0][0]) / 86400.0
        if days * len(chosen) > MAX_TAG_DAYS:
            raise ServiceError(400, f"Rapporten er for stor: {len(chosen)} tags × {days:.0f} dage (højst {MAX_TAG_DAYS:.0f} tag-dage, "
                                    f"fx {MAX_TAGS} tags i {MAX_TAG_DAYS / MAX_TAGS:.0f} dage eller {MAX_TAG_DAYS / 400:.0f} tags i 400 dage). "
                                    "Vælg færre tags eller en kortere periode")
        out_tags: dict[str, Any] = {}
        rows_read = 0
        for t in chosen:
            if time.monotonic() - t0 > BUDGET_S:
                raise ServiceError(400, "Rapporten tog for lang tid — vælg færre tags eller en kortere periode")
            if t_end > spans[0][0]:
                hist = self.trend_db.history(t["name"], spans[0][0], t_end, fine=(kind == "runtime"), max_rows=MAX_RAW_ROWS)
            else:
                hist = {"raw_from": spans[0][0], "before": None, "rows": [], "rollup": [], "truncated": False}
            if hist["truncated"]:
                raise ServiceError(400, f"Tagget '{t['name']}' har for mange målinger i perioden (over {MAX_RAW_ROWS}) — vælg en "
                                        "kortere periode")
            rows_read += len(hist["rows"])
            dl = t0 + BUDGET_S
            stats = runtime_stats(hist, grid, t_end, dl) if kind == "runtime" else analog_stats(hist, grid, t_end, dl)
            out_tags[t["name"]] = {"description": t["description"] or "", "unit": t["unit"] or "", "decimals": t["decimals"], **stats}
        alarm_truncated = False
        if kind == "operation":
            alarm_truncated = self._count_alarms(out_tags, grid, spans[0][0], t_end, now)
        elapsed = time.monotonic() - t0
        with self._lock:
            self.stats["runs"] += 1
            self.stats["last_s"] = round(elapsed, 3)
        log.info("Rapport %s: bruger=%s tags=%d perioder=%d rå_rækker=%d %.2f s", kind, user.username, len(chosen), grid.n,
                 rows_read, elapsed)
        return {
            "kind": kind, "period": period, "start": spans[0][0], "end": grid.end, "now": now,
            "buckets": [{"start": a, "end": b, "label": label(datetime.fromtimestamp(a, TZ), period), "current": a <= now < b}
                        for a, b in spans],
            "tags": out_tags, "skipped": skipped, "alarm_truncated": alarm_truncated,
        }

    def _count_alarms(self, out_tags: dict[str, Any], grid: Grid, t0: float, t1: float, now: float) -> bool:
        """Antal nye alarmer (`raise`) pr. periode for hvert tag i rapporten (alarmhistorikken). → om listen blev afkortet."""
        names = list(out_tags)
        for v in out_tags.values():
            v["alarms"] = [0] * grid.n
            v["alarm_total"] = 0
        if t1 <= t0:
            return False
        rows = self.alarms.raise_times(names, t0, t1, MAX_ALARM_ROWS)
        truncated = len(rows) > MAX_ALARM_ROWS
        for tag, ts in rows[:MAX_ALARM_ROWS]:
            i = grid.index(ts)
            if i is not None and tag in out_tags:
                out_tags[tag]["alarms"][i] += 1
                out_tags[tag]["alarm_total"] += 1
        return truncated
