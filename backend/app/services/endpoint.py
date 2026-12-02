"""Modpart for en gemt hemmelighed (SIK-5): hvem en adgangskode/token sendes til.

Ændres modparten (skema, vært eller port), må den gemte hemmelighed ikke følge med til den nye adresse — ellers kunne den, der
må rette adressen, få en anden server til at modtage adgangskoden. Kun sammenligningen bor her; reglen håndhæves i de services,
der ejer hemmelighederne (PLC'er, backup-destinationer, notifikationer) og ved gendannelse af en backup.
"""

from __future__ import annotations

from urllib.parse import urlsplit

_DEFAULT_PORT = {"http": 80, "https": 443}


def url_endpoint(url: object) -> tuple[str, str, int | None]:
    """(skema, vært, port) for en adresse — små bogstaver, med standardport udfyldt. Ugyldigt/tomt → ("", "", None)."""
    if not isinstance(url, str) or not url.strip():
        return ("", "", None)
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError:
        return ("", "", None)
    scheme = parts.scheme.lower()
    return (scheme, (parts.hostname or "").lower(), port if port is not None else _DEFAULT_PORT.get(scheme))


def host_endpoint(host: object, port: object = None) -> tuple[str, int | None]:
    """(vært, port) for en vært uden skema (backup-destinationer, SMTP). Værtsnavne er ikke store/små-følsomme."""
    name = host.strip().lower() if isinstance(host, str) else ""
    return (name, port if isinstance(port, int) and not isinstance(port, bool) else None)
