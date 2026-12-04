"""HypervisionPLC SCADA — FastAPI-app.

Kør (udvikling):  .venv/Scripts/python.exe -m app
"""

from __future__ import annotations

import asyncio
import logging
import os
import socket
import sqlite3
import threading
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from . import envcheck, sdnotify
from .api.errors import install_error_handlers
from .api.origin import origin_matches_host
from .api.alarms import router as alarms_router
from .api.auth import router as auth_router
from .api.backup import router as backup_router
from .api.tls import router as tls_router
from .api.energy import router as energy_router
from .api.reports import router as reports_router
from .api.health import router as health_router
from .api.integration import admin_router as integration_admin_router, router as integration_router
from .api.notifications import router as notifications_router
from .api.metrics import admin_router as metrics_admin_router, router as metrics_router
from .api.schedules import router as schedules_router
from .api.trends import router as trends_router
from .api.drawings import router as drawings_router
from .api.live_ws import router as live_router
from .api.operate import router as operate_router
from .api.symbol_groups import router as symbol_groups_router
from .services.assist_setup import SignalHelper, TagDescriber
from .services.llm_catalog import LlmCatalog
from .api.symbol_flow import router as symbol_flow_router
from .api.connection_groups import router as connection_groups_router
from .api.flow import router as flow_router
from .api.simulator import router as simulator_router
from .services.simulator import SimulatorService
from .services.trend_query import TrendQuery
from .services.connection_groups import ConnectionGroupService
from .api.symbol_ports import router as symbol_ports_router
from .api.library import router as library_router
from .api.symbols import report_router as symbol_migration_router
from .api.symbols import router as symbols_router
from .api.system import router as system_router
from .api.system_config import router as system_config_router
from .api.system_power import router as system_power_router
from .api.system_time import router as system_time_router
from .api.remote_lock import router as remote_lock_router
from .api.assist import router as assist_router
from .api.routes import router
from .config import Settings, read_version
from .services.alarms import AlarmService
from .services import sysconfig
from .services.netconfig import NetworkService, plc_probe_endpoints, plc_unchecked
from .services.power import PowerService
from .services.timesync import TimeService
from .services.hwprofile import HwProfileService
from .services.assistant import AssistantService
from .services.assist_knowledge import ManualIndex
from .services.assist_tools import AssistTools
from .llm.client import LlmClient
from .services.trend_views import TrendViewService
from .services.audit import AuditService
from .services.auth import AuthService
from .services.backup import BackupService
from .services.backup_targets import BackupScheduler
from .services.tls_admin import TlsAdmin
from .services.operate import OperateService
from .services.drawings import KEEP_VERSIONS, DrawingService
from .services.scope import ScopeService
from .services.drawing_activity import suspended_tags
from .services.symbol_groups import SymbolGroupService
from .services.symbol_flow import SymbolFlowService
from .services.symbol_ports import SymbolPortService
from .services.library import LibraryService
from .services.symbols import SymbolService
from .services.migrations import remove_paths, v51_symbols
from .services.symbol_runtime import SymbolRuntime
from .services.symbol_operate import SymbolOperateService
from .aio import wait_for
from .services.schedules import ScheduleService
from .services.reports import ReportService
from .services.trends import TrendRecorder
from .services.live_cache import LiveCache
from .services.health import HealthService, check_db_integrity
from .services.integration import IntegrationService
from .services.escalation import EscalationService
from .services.notifier import NotificationService
from .services.health_alarms import HealthAlarms
from .services.manager import PlcManager, TransportFactory
from .services.plcs import PlcService
from .services.plc_removal import PlcRemovalService
from .services.tags import TagService
from .services.updates import UpdateService
from .services.github_releases import GitHubReleases
from .storage.db import Database, SchemaTooNew
from .storage.files import DrawingFiles
from .storage.trends_db import TrendDatabase
from .storage.secrets import SecretStore

log = logging.getLogger("scada")


def create_app(settings: Settings | None = None, transport_factory: TransportFactory | None = None) -> FastAPI:
    settings = settings or Settings()
    sysconfig.apply_overrides(settings)   # gemte trend-indstillinger (System › Konfiguration) overstyrer miljøvariablerne

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        for warning in settings.warn_insecure():
            log.warning("SIKKERHED: %s", warning)
        # Miljøfilen (DRI-9): `python -m app` har allerede stoppet ved fejl; advarsler (ukendte navne, uklare til/fra-værdier) vises på Status
        app.state.env_warnings = envcheck.check_environ(os.environ)[1]
        for warning in app.state.env_warnings:
            log.warning("MILJØ: %s", warning)
        try:
            db = Database(settings.db_path)
        except SchemaTooNew as exc:
            log.critical("%s", exc)             # nedgraderingsværn (DRI-9): intet er skrevet; `python -m app` fanger det før opstart (exit 78)
            raise
        except sqlite3.DatabaseError as exc:
            # Så skadet, at den ikke kan åbnes: tjenesten kan ikke køre uden — en tydelig besked i loggen i stedet for kun en traceback
            log.critical("DATABASEN %s KAN IKKE ÅBNES (beskadiget?): %s — SCADA kan ikke starte. Gendan en backup: "
                         "'scada-tool backup list' og 'scada-tool backup restore <fil>'", settings.db_path, exc)
            raise
        # Databasens integritet (DRI-1) tjekkes i en tråd, når serveren er oppe (forsinker ikke /api/health), med sin egen
        # læseforbindelse. En skade meldes kritisk og vises på System › Status — tjenesten kører videre (en automatisk gendannelse er
        # farligere end at melde det; gendan selv en backup). None = endnu ikke tjekket.
        app.state.db_integrity = None
        secrets = SecretStore(settings.secrets_path)
        auth = AuthService(db, settings.data_dir, session_ttl_s=settings.session_hours * 3600, secrets_store=secrets,
                           session_max_s_privileged=settings.session_max_hours_privileged * 3600,
                           session_max_s=settings.session_max_hours * 3600)
        auth.bootstrap(settings.admin_password)
        app.state.auth_service = auth
        app.state.secrets = secrets
        app.state.metrics_auth_failures = 0
        app.state.metrics_last_log = {}
        manager = PlcManager(db, secrets, LiveCache(), settings, transport_factory)
        app.state.cache = manager.cache
        app.state.settings = settings
        app.state.health_service = HealthService()
        app.state.manager = manager
        app.state.plc_service = PlcService(manager)
        app.state.tag_service = TagService(manager)
        app.state.audit_service = AuditService(db)
        app.state.audit_service.close_interrupted()   # skriveforsøg uden udfald fra før genstarten (BET-6)
        app.state.operate_service = OperateService(manager, app.state.audit_service)
        drawing_files = DrawingFiles(settings.data_dir / "drawings")
        app.state.drawing_service = DrawingService(db, drawing_files, manager.cache)
        app.state.symbol_service = SymbolService(db, app.state.drawing_service)
        app.state.symbol_group_service = SymbolGroupService(db, app.state.symbol_service)
        app.state.symbol_port_service = SymbolPortService(db)
        app.state.symbol_flow_service = SymbolFlowService(db)   # ind/ud og veje på symboler (v4.13.0)
        app.state.connection_group_service = ConnectionGroupService(db, app.state.drawing_service)
        # simulatoren (v6.5.0): tegningens variabler og beregning med indskudte værdier — skriver aldrig til PLC'en
        app.state.simulator_service = SimulatorService(db, app.state.drawing_service, manager.cache,
                                                       lambda: getattr(app.state, "symbol_runtime", None))   # forbindelsesgrupper (v6.1.0)
        app.state.library_service = LibraryService(db, app.state.drawing_service, app.state.symbol_service)
        # Tags kun deaktiverede tegninger bruger pollas ikke (v1.6.0)
        manager.suspended_tags = lambda: suspended_tags(db, app.state.drawing_service, app.state.symbol_service)
        app.state.tag_service.symbol_usage = app.state.symbol_service.usage
        app.state.tag_service.auto_usage = lambda name: [   # B6: hvor tagget vises via automatisk binding
            f"{d['name']}: {b['element']}" for d in db.list_drawings()
            for b in app.state.drawing_service.effective_bindings(d["id"]) if b.get("source") == "auto" and b.get("tag") == name]
        app.state.scope_service = ScopeService(app.state.drawing_service, app.state.symbol_service)
        app.state.backup_service = BackupService(manager, drawing_files, settings.data_dir / "backups",
                                                 keep=max(1, settings.backup_keep),
                                                 trend_keep=max(0, settings.trend_backup_keep))
        app.state.drawing_service.backups = app.state.backup_service   # backup før første beskæring af tegningsversioner (DRI-3)
        app.state.update_service = UpdateService(settings.data_dir, app.state.backup_service, state_dir=settings.update_state_dir,
                                                 keys_dir=settings.keys_dir)
        app.state.github_releases = GitHubReleases(settings.update_repo)
        # kontrollen før bekræftelse (DRI-10) kender PLC'ernes adresser; navnene vises i resultatet
        app.state.network_service = NetworkService(settings.data_dir, settings.net_state_dir,
                                                   lambda: plc_probe_endpoints(manager.db.list_plcs()),
                                                   lambda: plc_unchecked(manager.db.list_plcs()))
        app.state.power_service = PowerService(settings.data_dir, settings.net_state_dir)
        app.state.hw_profile = HwProfileService(settings.data_dir)
        app.state.assistant = AssistantService(settings.data_dir, app.state.hw_profile,
                                               LlmClient(f"http://127.0.0.1:{settings.llm_port}"), settings.net_state_dir,
                                               keys_dir=settings.keys_dir)
        app.state.trend_view_service = TrendViewService(db)
        await manager.start_all()
        app.state.alarm_service = AlarmService(manager, db, tick_s=settings.alarm_tick_s,
                                               comm_delay_s=settings.alarm_comm_delay_s)
        # Symbolstandard: position/tilstand som pseudo-tags + afvigelsesalarmer
        # Opgradering v5.1.0: den gamle symbolmodel fjernes (én gang; backup først). Fejler den, prøves den igen ved næste opstart.
        try:
            rep = v51_symbols.migrate(db, app.state.symbol_service, app.state.backup_service)
            if rep:
                app.state.audit_service.record(v51_symbols.ACTOR.username, "", "symbol.migration", "", {
                    "converted": len(rep["converted"]), "manual": len(rep["manual"]), "removed_bindings": rep["removed_bindings"]})
        except Exception:
            log.exception("Opgradering v5.1.0 (symboler) fejlede — prøves igen ved næste opstart")
        # Signalvejene er fjernet (v6.0.0-b0395): gemte veje og deres symbol-opsætning slettes (én gang; backup først)
        try:
            rep = remove_paths.migrate(db, app.state.backup_service)
            if rep:
                app.state.audit_service.record(remove_paths.ACTOR, "", "signal_path.removed", "", {
                    "paths": rep["paths"], "setups": rep["setups"], "readers": len(rep["readers"])})
        except Exception:
            log.exception("Fjernelse af signalvejene fejlede — prøves igen ved næste opstart")
        app.state.symbol_runtime = SymbolRuntime(db, manager.cache, app.state.drawing_service,
                                                 tick_s=settings.symbol_tick_s)
        app.state.symbol_runtime.reload()
        app.state.alarm_service.providers.append(app.state.symbol_runtime.alarm_conditions)
        app.state.alarm_service.providers.append(app.state.operate_service.alarm_conditions)  # udgange der ikke kunne nulstilles
        app.state.symbol_operate_service = SymbolOperateService(app.state.operate_service, app.state.symbol_runtime,
                                                                app.state.audit_service)
        symbol_task = asyncio.create_task(app.state.symbol_runtime.run(), name="symbols")
        alarm_task = asyncio.create_task(app.state.alarm_service.run(), name="alarms")
        lag_task = asyncio.create_task(app.state.health_service.run_lag_probe(), name="loop-lag")
        # Alarmnotifikation (webhook/e-mail): lytter på alarmmotorens hændelser
        app.state.notifier = NotificationService(settings.data_dir, secrets)
        app.state.alarm_service.listeners.append(app.state.notifier.on_alarm_event)
        notifier_task = asyncio.create_task(app.state.notifier.run(), name="notifier")
        # Eskalering af ikke-kvitterede alarme (NY-4): samme kanaler som notifikationerne; tilstanden ligger i databasen (overlever genstart)
        app.state.escalation = EscalationService(db, app.state.alarm_service, app.state.notifier, app.state.audit_service)
        app.state.alarm_service.listeners.append(app.state.escalation.on_alarm_event)
        escalation_task = asyncio.create_task(app.state.escalation.run(), name="escalation")
        # Interne alarmer om SCADA selv (system-helbredet → almindelige alarmer med kvittering og historik)
        app.state.health_alarms = HealthAlarms(app.state.health_service, app.state,
                                               sample_s=settings.health_alarm_sample_s, warmup_s=settings.health_alarm_warmup_s,
                                               stored=lambda: app.state.alarm_service.state)
        health_alarm_task = None
        if settings.health_alarms and settings.start_runtimes:
            app.state.alarm_service.providers.append(app.state.health_alarms.alarm_conditions)
            health_alarm_task = asyncio.create_task(app.state.health_alarms.run(), name="health-alarms")
        # Tid som kernefunktion (TID-3): tidsserver (chrony via root-hjælper), PLC'ernes ur, alarmer om dem
        app.state.time_service = TimeService(settings.data_dir, settings.net_state_dir, manager, app.state.audit_service,
                                             poll_s=settings.time_plc_poll_s, stored=lambda: app.state.alarm_service.state)
        time_task = None
        if settings.start_runtimes:
            app.state.alarm_service.providers.append(app.state.time_service.alarm_conditions)
            time_task = asyncio.create_task(app.state.time_service.run(), name="time")
        trend_path, trend_warning = sysconfig.resolve_trend_db_path(settings.data_dir)
        app.state.trend_storage_warning = trend_warning
        trend_db = TrendDatabase(trend_path)
        app.state.trend_db = trend_db
        app.state.trend_query = TrendQuery(trend_db)     # API-lagets adgang til trend-databasen (QA-6)
        # Integrationer: API-nøgler og læse-API (kun fra live-cache, trend-DB og alarmmotor — aldrig direkte fra PLC'er)
        app.state.integration_service = IntegrationService(db, app.state.tag_service, manager.cache, app.state.alarm_service, trend_db,
                                                           instance=socket.gethostname())
        app.state.alarm_service.listeners.append(app.state.integration_service.on_alarm_event)   # SSE: alarmhændelser
        app.state.backup_service.trend_db = trend_db
        # Drifts- og driftstidsrapporter (NY-6): kun læsning fra trend-historikken og alarmhistorikken
        app.state.report_service = ReportService(trend_db, app.state.tag_service, app.state.alarm_service, app.state.scope_service)
        # Hjælperens læse-værktøjer (kun læsning, med brugerens rettigheder) og manual-søgning
        app.state.assistant.tools = AssistTools(
            alarms=app.state.alarm_service, tags=app.state.tag_service, cache=manager.cache, trend_db=trend_db,
            scope=app.state.scope_service, symbols=app.state.symbol_service, drawings=app.state.drawing_service,
            manual=ManualIndex(settings.manual_dir))
        # Hjælperens model varmes op, når LLM-tjenesten er klar, så det første spørgsmål ikke venter på disken (v4.10.0)
        warm_task = (asyncio.create_task(app.state.assistant.keep_warm(), name="assist-warm")
                     if settings.start_runtimes else None)
        # Fase 3 (v4.10.0): beskrivelser til nye tags og forslag til symbolguidens signaler
        app.state.tag_describer = TagDescriber(app.state.assistant)
        app.state.signal_helper = SignalHelper(app.state.assistant, db, app.state.symbol_service.drawings,
                                               app.state.symbol_service)
        app.state.llm_catalog = LlmCatalog(settings.llm_catalog, settings.update_repo)   # varianter fra GitHub (v4.4.0)
        app.state.assistant.catalog = app.state.llm_catalog      # passer en model til profilens hukommelsesloft (DRI-4)
        # En hentning/upload, der blev afbrudt af en genstart, efterlader en halv pakke (op til 16 GB): ryd op
        (settings.data_dir / "llm" / "receiving.tar").unlink(missing_ok=True)
        app.state.trend_recorder = TrendRecorder(manager, trend_db, flush_s=settings.trend_flush_s,
                                                 retention_days=settings.trend_days,
                                                 energy_days=settings.energy_days,
                                                 rollup_10m_days=settings.trend_rollup_10m_days,
                                                 rollup_hour_days=settings.trend_rollup_hour_days)
        # NY-5: sletning af nedsamplet historik (kortere opbevaring) auditeres med antal rækker
        app.state.trend_recorder.on_purge = lambda action, detail: app.state.audit_service.record("system", "", action, "", detail)
        # Slettet tag → historikken slettes, også værdier der endnu ligger i opsamlerens buffer
        app.state.tag_service.on_delete = app.state.trend_recorder.forget
        # Historik slået til/fra → opsamleren følger med straks (ikke først ved næste skrivning)
        app.state.tag_service.on_change = app.state.trend_recorder._refresh_config
        trend_task = asyncio.create_task(app.state.trend_recorder.run(), name="trends")
        app.state.schedule_service = ScheduleService(db, app.state.operate_service, manager)
        app.state.tag_service.schedule_usage = app.state.schedule_service.usage
        # Fjern PLC: flyt tags eller fjern alt (v3.34.0)
        app.state.plc_removal = PlcRemovalService(db, manager, app.state.tag_service, app.state.backup_service,
                                                  alarms=app.state.alarm_service,
                                                  forget_history=app.state.trend_recorder.forget,
                                                  on_changed=app.state.symbol_runtime.reload)
        schedule_task = (asyncio.create_task(app.state.schedule_service.run(), name="schedules")
                         if settings.start_runtimes else None)
        # Pulser, der var i gang, da SCADA stoppede: hvileværdien skrives, så snart PLC'en kan nås (GEN-1)
        pulse_task = (asyncio.create_task(app.state.operate_service.recover_pending(), name="pulse-recover")
                      if settings.start_runtimes else None)
        # Backup: én tidsplan (lokal backup + eksterne destinationer: SFTP/SCP/FTP(S)/HTTPS/SMB/NFS)
        app.state.backup_scheduler = BackupScheduler(settings.data_dir, secrets, app.state.backup_service,
                                                     default_hours=settings.backup_hours, state_dir=settings.net_state_dir)
        app.state.tls_admin = TlsAdmin(settings.data_dir, settings.net_state_dir)   # System › Certifikater (root-hjælper installerer)
        backup_task = (asyncio.create_task(app.state.backup_scheduler.run(), name="backup")
                       if settings.start_runtimes else None)
        log.info("HypervisionPLC SCADA %s klar (data: %s)", read_version()["version"], settings.data_dir)

        # quick_check i en daemon-tråd (ikke asyncio.to_thread): nedlukningen venter ikke på den — asyncio.run lukker standard-executoren
        # og ville vente på et langt tjek af en stor database. Resultatet sættes som ét attribut-skift (læses af HealthService).
        def integrity_check() -> None:
            app.state.db_integrity = check_db_integrity(settings.db_path)
        # Oprydning ved opstart (DRI-3), også i en tråd: halvfærdige filer efter nedbrud/strømsvigt og gamle tegningsversioner
        def housekeeping() -> None:
            try:
                app.state.backup_service.cleanup_stale(settings.data_dir, trend_path, trend_fallback=bool(trend_warning))
            except Exception:
                log.exception("Oprydning af halvfærdige filer fejlede")
            try:
                for did, versions in app.state.drawing_service.prune_all().items():
                    app.state.audit_service.record("system", "", "drawing.prune", did, {"versions": versions, "kept": KEEP_VERSIONS})
            except Exception:
                log.exception("Beskæring af tegningsversioner ved opstart fejlede")
        if settings.start_runtimes:              # (ikke i tests, der ikke starter baggrundsopgaverne)
            threading.Thread(target=integrity_check, name="db-quick-check", daemon=True).start()
            threading.Thread(target=housekeeping, name="housekeeping", daemon=True).start()
        # Kritiske opgaver til /api/health?deep=1 (DRI-5): en død opgave = tjenesten er ikke sund. Kun opgaver, der altid startes.
        app.state.critical_tasks = {"trends": trend_task, "alarms": alarm_task, "loop": lag_task}
        sdnotify.notify("READY=1")       # (harmløst under Type=simple)
        # Watchdog'en slås til her, efter opstarten (ikke i unit-filen): se sdnotify.enable_watchdog
        app.state.health_service.watchdog_s = float(sdnotify.WATCHDOG_S) if sdnotify.enable_watchdog() else None
        try:
            yield
        finally:
            sdnotify.notify("STOPPING=1")
            # En LLM-hentning i gang stoppes, så nedlukningen ikke venter på flere GB (tråden ser afbrydelsen pr. 4 MB)
            if app.state.llm_catalog.cancel():
                task = getattr(app.state, "llm_download_task", None)
                if task is not None:
                    try:
                        await wait_for(task, timeout=20)
                    except (asyncio.TimeoutError, Exception):   # noqa: BLE001
                        pass
            if warm_task is not None:
                warm_task.cancel()
            alarm_task.cancel()
            lag_task.cancel()
            notifier_task.cancel()
            escalation_task.cancel()
            if health_alarm_task is not None:
                health_alarm_task.cancel()
            if time_task is not None:
                time_task.cancel()
            symbol_task.cancel()
            if schedule_task is not None:
                schedule_task.cancel()
            if pulse_task is not None:
                pulse_task.cancel()
            trend_task.cancel()
            try:
                await trend_task  # så de sidste samples bliver gemt
            except (asyncio.CancelledError, Exception):
                pass
            trend_db.close()
            if backup_task is not None:
                backup_task.cancel()
            await manager.stop_all()
            try:     # eskaleringens annullerede afsendelser skal nå at skrive "mislykket" og audit, før databasen lukkes (NY-4)
                await wait_for(escalation_task, timeout=10)
            except (asyncio.CancelledError, asyncio.TimeoutError, Exception):    # noqa: BLE001
                pass
            db.close()

    docs_kw: dict[str, Any] = {} if settings.api_docs else {"docs_url": None, "redoc_url": None, "openapi_url": None}
    app = FastAPI(title="HypervisionPLC SCADA", version=read_version()["version"], lifespan=lifespan, **docs_kw)
    install_error_handlers(app)

    @app.middleware("http")
    async def same_origin_writes(request: Request, call_next):  # type: ignore[no-untyped-def]
        # Forsvar mod CSRF ud over SameSite=Strict: ændrende kald fra en browser skal komme fra samme origin.
        if request.method in ("POST", "PUT", "PATCH", "DELETE") and request.url.path.startswith("/api/"):
            origin = request.headers.get("origin")
            if origin and not origin_matches_host(origin, request.headers.get("host", "")):
                return JSONResponse({"error": "Afvist: forespørgslen kommer fra en anden side (origin)"}, status_code=403)
        return await call_next(request)

    app.include_router(auth_router)
    app.include_router(backup_router)
    app.include_router(tls_router)
    app.include_router(system_router)
    app.include_router(system_config_router)
    app.include_router(system_power_router)
    app.include_router(system_time_router)
    app.include_router(remote_lock_router)
    app.include_router(assist_router)
    app.include_router(alarms_router)
    app.include_router(trends_router)
    app.include_router(energy_router)
    app.include_router(reports_router)
    app.include_router(schedules_router)
    app.include_router(health_router)
    app.include_router(integration_router)
    app.include_router(integration_admin_router)
    app.include_router(notifications_router)
    app.include_router(metrics_router)
    app.include_router(metrics_admin_router)
    app.include_router(router)
    app.include_router(drawings_router)
    app.include_router(symbols_router)
    app.include_router(symbol_migration_router)
    app.include_router(symbol_groups_router)
    app.include_router(symbol_ports_router)
    app.include_router(symbol_flow_router)
    app.include_router(connection_groups_router)
    app.include_router(flow_router)
    app.include_router(simulator_router)
    app.include_router(library_router)
    app.include_router(live_router)
    app.include_router(operate_router)
    if settings.frontend_dir.is_dir():
        app.mount("/", FrontendFiles(directory=settings.frontend_dir, html=True), name="frontend")
    return app



class FrontendFiles(StaticFiles):
    """Frontend med cache-regler (BUGS.md v0.63.0): Vites filer under assets/ har hash i navnet og må gemmes længe; alt
    andet (index.html, tegne-editorens markør under draw/, manualbilleder) skal genvalideres, så en opdatering slår igennem
    ved næste indlæsning i stedet for at browseren genbruger en gammel kopi."""

    async def get_response(self, path: str, scope: Any) -> Any:
        response = await super().get_response(path, scope)
        immutable = path.replace("\\", "/").startswith("assets/")
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable" if immutable else "no-cache"
        return response


def configure_logging(level: str) -> None:
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
