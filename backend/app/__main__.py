"""Start SCADA-serveren: `python -m app` (miljøvariabler: se app/config.py)."""

import faulthandler
import os
import sqlite3
import sys

faulthandler.enable()   # systemd's watchdog dræber med SIGABRT: stakken havner i journalen

# Miljøfilen kontrolleres FØR noget andet importeres (DRI-9): en tastefejl skal stå i klar tekst i loggen, ikke som en traceback i
# en genstartsløkke. Exit 78 (EX_CONFIG) — enheden har RestartPreventExitStatus=78, så systemd ikke prøver igen og igen.
from . import envcheck  # noqa: E402

_env_errors, _env_warnings = envcheck.check_environ(os.environ)
if _env_errors:
    for _e in _env_errors:
        print(f"FEJL i miljøfilen (/etc/hypervisionplc-scada.env): {_e}", file=sys.stderr)
    print("SCADA starter ikke, før miljøfilen er rettet. Ret den og start igen: sudo systemctl restart hypervisionplc-scada "
          "(diagnose: scada-tool check)", file=sys.stderr, flush=True)
    sys.exit(envcheck.EXIT_CONFIG)

import uvicorn  # noqa: E402

from .config import Settings  # noqa: E402
from .main import configure_logging, create_app  # noqa: E402
from .storage.db import SchemaTooNew, check_schema_not_newer  # noqa: E402

settings = Settings()
configure_logging(settings.log_level)
# Nedgraderingsværn (DRI-9): en database fra en NYERE version rør vi ikke — stop med en tydelig fejl, før noget skrives
try:
    check_schema_not_newer(settings.db_path)
except SchemaTooNew as _exc:
    print(f"FEJL: {_exc}", file=sys.stderr, flush=True)
    sys.exit(envcheck.EXIT_CONFIG)
except sqlite3.Error as _exc:     # fx en låst database: ingen traceback, og tjenesten prøver igen om lidt (ikke exit 78)
    print(f"FEJL: databasen {settings.db_path} kunne ikke kontrolleres ved opstart: {_exc}", file=sys.stderr, flush=True)
    sys.exit(1)
# proxy_headers=False: uvicorn må IKKE selv omskrive klientens adresse ud fra X-Forwarded-For (en klient kan sætte den, og nginx
# viderefører den). Klientens adresse afgøres i app/clientip.py ud fra listen over betroede proxyer (SIK-3).
uvicorn.run(create_app(settings), host=settings.host, port=settings.port, log_level=settings.log_level.lower(), proxy_headers=False,
            timeout_graceful_shutdown=10)
