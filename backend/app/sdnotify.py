"""systemd-notify uden afhængigheder (DRI-5): READY=1 / STOPPING=1 / WATCHDOG=1 til $NOTIFY_SOCKET.

Uden NOTIFY_SOCKET (tests, udvikling, Windows, CI uden systemd) er alt en no-op. Watchdog'en slås til af koden selv (enable_watchdog). Må ikke kaste."""

from __future__ import annotations

import logging
import os
import socket

log = logging.getLogger(__name__)


def notify(msg: str) -> bool:
    """Send `msg` (fx "READY=1") til systemd. True hvis den blev sendt; False hvis der intet at sende til, eller sendingen fejlede."""
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr or not hasattr(socket, "AF_UNIX"):
        return False
    if addr.startswith("@"):
        addr = "\0" + addr[1:]          # abstrakt adresse
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.settimeout(1.0)
            sock.connect(addr)
            sock.sendall(msg.encode("utf-8"))
        return True
    except (OSError, AttributeError) as exc:
        log.debug("sd_notify(%s) fejlede: %s", msg, exc)
        return False


WATCHDOG_S = 30


def enable_watchdog(seconds: int = WATCHDOG_S) -> bool:
    """Slå systemd's watchdog til fra koden (ikke i unit-filen): `WATCHDOG_USEC=` overstyrer WatchdogSec for den kørende proces, og
    `WATCHDOG=1` starter uret. Så kræver unit'en intet af koden — en tilbagerulning til en ældre version (uden ping) bliver ikke dræbt,
    for overstyringen nulstilles ved genstart. Kræver NotifyAccess=main. True hvis beskeden blev sendt (ellers er der ingen watchdog)."""
    if not notify(f"WATCHDOG_USEC={seconds * 1_000_000}"):
        return False
    notify("WATCHDOG=1")
    return True


def ping_interval(seconds: float) -> float:
    """Sekunder mellem WATCHDOG=1: en tredjedel af tidsgrænsen, højst 10 s."""
    return min(10.0, seconds / 3)
