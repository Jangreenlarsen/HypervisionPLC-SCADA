"""Backup/restore (lag 2) — kun admin."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse, Response
from starlette.background import BackgroundTask

from ..services.auth import CurrentUser
from ..services.backup import MAX_RESTORE_BYTES, BackupService, read_backup_json
from ..services.errors import ServiceError
from .auth import ADMIN, audit, client_ip, require

log = logging.getLogger("scada.backup")
router = APIRouter(prefix="/api/backup")


def _svc(request: Request) -> BackupService:
    return request.app.state.backup_service


@router.get("")
async def download(request: Request, user: CurrentUser = Depends(require("admin"))) -> Response:
    # export (database + alle tegningsfiler) og serialisering er blokerende arbejde: i en tråd, ikke på event-loopet (DRI-9)
    data = await asyncio.to_thread(_svc(request).export, user.username)
    body = await asyncio.to_thread(json.dumps, data, ensure_ascii=False, indent=1)
    audit(request, "backup.download", "", {"plcs": len(data["plcs"]), "tags": len(data["tags"]),
                                            "drawings": len(data["drawings"])})
    name = f"scada-backup-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
    return Response(body, media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.post("/restore")
async def restore(request: Request, user: CurrentUser = Depends(require("admin"))) -> dict[str, Any]:
    length = request.headers.get("content-length")
    if length is not None and length.isdigit() and int(length) > MAX_RESTORE_BYTES:
        raise ServiceError(413, f"Backup-filen er for stor (max {MAX_RESTORE_BYTES // 1024 // 1024} MB)")
    raw = await request.body()
    if len(raw) > MAX_RESTORE_BYTES:
        raise ServiceError(413, f"Backup-filen er for stor (max {MAX_RESTORE_BYTES // 1024 // 1024} MB)")
    # .json eller .json.gz (kendes på de to første bytes); gzip udpakkes i bidder med loft mod komprimeringsbomber
    backup = await asyncio.to_thread(read_backup_json, raw)
    del raw
    try:
        result = await _svc(request).restore(backup, user.username)
    except ServiceError as exc:
        request.app.state.audit_service.record(user.username, client_ip(request),
                                               "backup.restore", "", {}, "error", exc.message[:500])
        raise
    # En ældre backup kan have den gamle symbolmodel (før v5.1.0): konvertér den gendannede tegningsopsætning med det samme
    from ..services.migrations import v51_symbols
    try:
        report = await asyncio.to_thread(v51_symbols.migrate, request.app.state.symbol_service.db, request.app.state.symbol_service,
                                         request.app.state.backup_service, True)
        if report:
            result = {**result, "symbol_migration": {"converted": len(report["converted"]), "manual": len(report["manual"])}}
    except Exception as exc:     # gendannelsen ER gennemført — opgraderingen af symbolerne prøves igen ved næste opstart
        log.exception("Opgradering v5.1.0 efter gendannelse fejlede")
        request.app.state.symbol_service.db.set_meta(v51_symbols.DONE_KEY, None)
        result = {**result, "symbol_migration": {"error": str(exc)[:200]}}
    try:     # signalvejene er fjernet (v6.0.0-b0395): symboler i backuppen, der læste en vejs eller et symbols signal, står i rapporten
        from ..services.migrations import remove_paths
        rep = await asyncio.to_thread(remove_paths.migrate, request.app.state.symbol_service.db, None, True)
        if rep:
            result = {**result, "signal_path_removal": {"setups": rep["setups"], "readers": len(rep["readers"])}}
    except Exception as exc:     # gendannelsen ER gennemført: fejlen vises
        log.exception("Oprydning efter signalvejene ved gendannelse fejlede")
        result = {**result, "signal_path_removal": {"error": str(exc)[:200]}}
    audit(request, "backup.restore", "", result)
    return result


@router.get("/files", dependencies=[ADMIN])
async def list_files(request: Request) -> list[dict[str, Any]]:
    return await asyncio.to_thread(_svc(request).list_server_backups)


@router.get("/files/{name}", dependencies=[ADMIN])
async def download_file(name: str, request: Request) -> FileResponse:
    path = _svc(request).server_backup_path(name)
    media = "application/gzip" if name.endswith(".gz") else "application/json"
    # Hentning af en backup er følsom (katastrofekopien har brugernes adgangskode-hash og hele auditloggen): altid i auditloggen
    audit(request, "backup.download", name, {"kind": "dr" if name.startswith("scada-db-") else "project" if name.startswith("scada-") else "trends",
                                              "size": path.stat().st_size})
    return FileResponse(path, media_type=media, filename=name)


# ------------------------------------------------------------------ trend-historik

MAX_TREND_UPLOAD_BYTES = 1024 * 1024 * 1024


def _tmp_path(request: Request, suffix: str) -> Path:
    tmp_dir = request.app.state.settings.data_dir / "tmp"
    tmp_dir.mkdir(exist_ok=True)
    return tmp_dir / f"{uuid.uuid4().hex}{suffix}"


@router.get("/trends")
async def download_trends(request: Request, user: CurrentUser = Depends(require("admin"))) -> FileResponse:
    """Øjebliksbillede af hele trend-historikken (.db.gz) — tages uden at stoppe opsamlingen."""
    path = _tmp_path(request, ".db.gz")
    try:
        await asyncio.to_thread(_svc(request).write_trend_snapshot, path)
    except Exception:
        path.unlink(missing_ok=True)
        raise
    audit(request, "backup.trends.download", "", {"size": path.stat().st_size})
    name = f"scada-historik-{datetime.now().strftime('%Y%m%d-%H%M%S')}.db.gz"
    return FileResponse(path, media_type="application/gzip", filename=name,
                        background=BackgroundTask(path.unlink, missing_ok=True))


@router.post("/trends/merge")
async def merge_trends(request: Request, user: CurrentUser = Depends(require("admin"))) -> dict[str, Any]:
    """Indlæs en historik-fil og flet den ind (eksisterende værdier bevares). Streames til disk."""
    path = _tmp_path(request, ".upload")
    size = 0
    try:
        with path.open("wb") as f:
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_TREND_UPLOAD_BYTES:
                    raise ServiceError(413, f"Filen er for stor (max {MAX_TREND_UPLOAD_BYTES // 1024 // 1024} MB)")
                f.write(chunk)
        if size == 0:
            raise ServiceError(400, "Ingen fil modtaget")
        try:
            result = await asyncio.to_thread(_svc(request).merge_trends, path)
        except ServiceError as exc:
            request.app.state.audit_service.record(user.username, client_ip(request),
                                                   "backup.trends.merge", "", {"size": size}, "error", exc.message[:500])
            raise
        audit(request, "backup.trends.merge", "", {"size": size, **result})
        return result
    finally:
        path.unlink(missing_ok=True)


# ------------------------------------------------------------------ tidsplan og destinationer (v3.23.0)

def _sched(request: Request) -> Any:
    return request.app.state.backup_scheduler


async def _json(request: Request) -> Any:
    try:
        return await request.json()
    except ValueError:
        raise ServiceError(400, "Ugyldig JSON") from None


@router.get("/schedule", dependencies=[ADMIN])
async def get_schedule(request: Request) -> dict[str, Any]:
    return await asyncio.to_thread(_sched(request).schedule_public)


@router.put("/schedule", dependencies=[ADMIN])
async def put_schedule(request: Request) -> dict[str, Any]:
    result = await asyncio.to_thread(_sched(request).set_schedule, await _json(request))
    audit(request, "backup.schedule", "", {k: result[k] for k in ("mode", "every_h", "time", "days")})
    return result


@router.post("/run", dependencies=[ADMIN], status_code=202)
async def run_now(request: Request) -> dict[str, Any]:
    _sched(request).run_now()
    audit(request, "backup.run", "", {})
    return {"started": True}


@router.get("/targets", dependencies=[ADMIN])
async def list_targets(request: Request) -> list[dict[str, Any]]:
    return await asyncio.to_thread(_sched(request).list_public)


def _audit_target(t: dict[str, Any]) -> dict[str, Any]:
    """Til auditloggen: aldrig adgangskoder/nøgler (de findes heller ikke i `t`)."""
    return {k: t.get(k) for k in ("name", "method", "host", "port", "path", "share", "export", "url", "username", "enabled", "keep")}


@router.post("/targets", dependencies=[ADMIN], status_code=201)
async def create_target(request: Request) -> dict[str, Any]:
    t = await asyncio.to_thread(_sched(request).create, await _json(request))
    audit(request, "backup.target.create", t["id"], _audit_target(t))
    return t


@router.patch("/targets/{target_id}", dependencies=[ADMIN])
async def update_target(target_id: str, request: Request) -> dict[str, Any]:
    body = await _json(request)
    t = await asyncio.to_thread(_sched(request).update, target_id, body)
    detail = _audit_target(t)
    if isinstance(body, dict) and (body.get("password") or body.get("clear_password")):
        detail["password"] = "ændret"
    if t.get("password_cleared"):
        detail["password_cleared"] = True
    audit(request, "backup.target.update", target_id, detail)
    return t


@router.delete("/targets/{target_id}", dependencies=[ADMIN], status_code=204)
async def delete_target(target_id: str, request: Request) -> Response:
    await asyncio.to_thread(_sched(request).delete, target_id)
    audit(request, "backup.target.delete", target_id, {})
    return Response(status_code=204)


@router.post("/targets/{target_id}/ssh-key", dependencies=[ADMIN])
async def make_ssh_key(target_id: str, request: Request) -> dict[str, Any]:
    result = await asyncio.to_thread(_sched(request).make_ssh_key, target_id)
    audit(request, "backup.target.ssh_key", target_id, {})
    return result


@router.post("/targets/{target_id}/test", dependencies=[ADMIN])
async def test_target(target_id: str, request: Request) -> dict[str, Any]:
    body = await _json(request) if await request.body() else {}
    fp = body.get("trust_fingerprint") if isinstance(body, dict) else None
    fp = fp if isinstance(fp, str) and 0 < len(fp) <= 200 else None
    result = await _sched(request).test(target_id, trust_fingerprint=fp)
    audit(request, "backup.target.test", target_id, {"ok": result["ok"], "trust_fingerprint": fp})
    return result
