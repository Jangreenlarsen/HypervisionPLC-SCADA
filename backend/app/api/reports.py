"""Rapporter (lag 2, NY-6): driftstid (til/fra-tags) og drift (analoge tags + alarmer) pr. dag, uge eller måned — kun læsning.
Adgang som Trends: tekniker/admin ser alle synlige tags, øvrige kun tags i trends opsat i deres tegninger."""

from __future__ import annotations

import asyncio
import csv
import io
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response

from ..csvsafe import cell
from ..services.auth import CurrentUser
from ..services.energy import TZ
from ..services.errors import ServiceError
from .auth import require

router = APIRouter(prefix="/api/reports")
KINDS = ("runtime", "operation")


def _num(v: float | None, digits: int | None = None) -> str:
    """Tal til dansk Excel: decimalkomma; tom celle for 'ingen data'."""
    if v is None:
        return ""
    return (f"{v:.{digits}f}" if digits is not None else f"{v:.10g}").replace(".", ",")


def _minutes(seconds: float | None) -> str:
    return _num(None if seconds is None else seconds / 60.0, 1)


def _hours(seconds: float | None) -> str:
    return _num(None if seconds is None else seconds / 3600.0, 2)


def _split(tags: str) -> list[str]:
    return [t.strip() for t in tags.split(",") if t.strip()]


def _accuracy(precision_s: int) -> str:
    return "præcis" if not precision_s else f"± {precision_s // 60} min pr. start/stop"


async def _report(request: Request, kind: str, tags: str, period: str, date_from: str | None, date_to: str | None,
                  user: CurrentUser) -> dict[str, Any]:
    if kind not in KINDS:
        raise ServiceError(404, f"Ukendt rapport '{kind}' — brug runtime eller operation")
    svc = request.app.state.report_service
    fn = svc.runtime if kind == "runtime" else svc.operation
    # I en tråd (PERF-2): beregningen læser mange rækker og må ikke stoppe polling, alarmer og live-værdier
    result: dict[str, Any] = await asyncio.to_thread(fn, user, _split(tags), period, date_from, date_to)
    return result


@router.get("/tags")
async def report_tags(request: Request, user: CurrentUser = Depends(require("viewer"))) -> dict[str, Any]:
    result: dict[str, Any] = await asyncio.to_thread(request.app.state.report_service.available_tags, user)
    return result


@router.get("/{kind}")
async def report(kind: str, request: Request, tags: str = "", period: str = "day", date_from: str | None = None,
                 date_to: str | None = None, user: CurrentUser = Depends(require("viewer"))) -> dict[str, Any]:
    return await _report(request, kind, tags, period, date_from, date_to, user)


@router.get("/{kind}/export")
async def export(kind: str, request: Request, tags: str = "", period: str = "day", date_from: str | None = None,
                 date_to: str | None = None, user: CurrentUser = Depends(require("viewer"))) -> Response:
    """CSV (semikolon, decimalkomma, BOM, formel-neutraliseret tekst) — én række pr. tag og periode plus 'I alt'."""
    r = await _report(request, kind, tags, period, date_from, date_to, user)
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    if kind == "runtime":
        w.writerow(["periode", "fra", "tag", "beskrivelse", "driftstimer", "starter", "laengste_koersel_min", "korteste_koersel_min",
                    "datadaekning_pct", "noejagtighed"])
    else:
        w.writerow(["periode", "fra", "tag", "beskrivelse", "enhed", "min", "max", "gennemsnit", "alarmer"])
    for name, t in r["tags"].items():
        for i, b in enumerate(r["buckets"]):
            fra = datetime.fromtimestamp(b["start"], TZ).strftime("%Y-%m-%d %H:%M")
            head = [cell(b["label"]), fra, cell(name), cell(t["description"])]
            v = t["buckets"][i]
            if kind == "runtime":
                acc = "" if v["on_s"] is None else _accuracy(t["precision_s"]) if v["approx"] else "præcis"
                w.writerow([*head, _hours(v["on_s"]), "" if v["starts"] is None else v["starts"], _minutes(v["longest_s"]),
                            _minutes(v["shortest_s"]), "", acc])
            else:
                w.writerow([*head, cell(t["unit"]), *(["", "", ""] if v is None else [_num(v["min"]), _num(v["max"]), _num(v["avg"])]),
                            t["alarms"][i]])
        tot = t["totals"]
        head = [cell("I alt"), "", cell(name), cell(t["description"])]
        if kind == "runtime":
            cov = None if tot["coverage"] is None else tot["coverage"] * 100.0
            w.writerow([*head, _hours(tot["on_s"]), "" if tot["starts"] is None else tot["starts"], _minutes(tot["longest_s"]),
                        _minutes(tot["shortest_s"]), _num(cov, 0), _accuracy(t["precision_s"])])
        else:
            w.writerow([*head, cell(t["unit"]), _num(tot["min"]), _num(tot["max"]), _num(tot["avg"]), t["alarm_total"]])
    stamp = datetime.now(TZ).strftime("%Y%m%d-%H%M%S")
    name = "driftstid" if kind == "runtime" else "drift"
    return Response("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="rapport-{name}-{r["period"]}-{stamp}.csv"'})
