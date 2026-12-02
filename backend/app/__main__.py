"""Start SCADA-serveren: `python -m app` (miljøvariabler: se app/config.py)."""

import faulthandler

import uvicorn

from .config import Settings
from .main import configure_logging, create_app

faulthandler.enable()   # systemd's watchdog dræber med SIGABRT: stakken havner i journalen
settings = Settings()
configure_logging(settings.log_level)
# proxy_headers=False: uvicorn må IKKE selv omskrive klientens adresse ud fra X-Forwarded-For (en klient kan sætte den, og nginx
# viderefører den). Klientens adresse afgøres i app/clientip.py ud fra listen over betroede proxyer (SIK-3).
uvicorn.run(create_app(settings), host=settings.host, port=settings.port, log_level=settings.log_level.lower(), proxy_headers=False,
            timeout_graceful_shutdown=10)
