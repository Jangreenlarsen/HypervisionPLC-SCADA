"""Typede fejl fra PLC-klient-laget.

Service-laget ser kun disse — aldrig rå httpx-exceptions (ARCHITECTURE.md, lag 4a).
`message` er altid en læsbar tekst; kommer fejlen fra PLC'en, er det PLC'ens egen tekst.
"""

from __future__ import annotations

from typing import Any


class PlcError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.message = message
        self.status = status


class PlcAuthError(PlcError):
    """Login afvist (forkert brugernavn/adgangskode) eller intet token i svaret."""


class PlcForbidden(PlcError):
    """403 — brugeren på PLC'en mangler rolle/privilegie."""


class PlcRateLimited(PlcError):
    """429 — PLC'ens rate-limiter har afvist kaldet."""


class PlcUnreachable(PlcError):
    """Netværksfejl/timeout — PLC'en svarer ikke. `connect`: der kunne slet ikke oprettes forbindelse (afvist eller
    connect-timeout) — så er hele PLC'en nede, ikke kun ét langsomt kald (DAT-3).
    `unsent`: kaldet er BEVISELIGT ikke sendt (login-kaldet før en skrivning fejlede, ingen ledig forbindelse i puljen), så
    en skrivning er ikke udført. Uden `connect`/`unsent` ved en timeout efter afsendelsen er udfaldet ukendt (BET-5)."""

    def __init__(self, message: str, status: int | None = None, *, connect: bool = False, unsent: bool = False):
        super().__init__(message, status)
        self.connect = connect
        self.unsent = unsent

    @property
    def not_sent(self) -> bool:
        """Intet er sendt til PLC'en (forbindelsen kunne ikke oprettes, eller kaldet nåede aldrig ud)."""
        return self.connect or self.unsent


class PlcHalfWritten(PlcUnreachable):
    """En skrivning over flere registre (32-bit via input-register) er kun delvist udført: de første ord er skrevet, et senere
    fejlede. Udfaldet er ukendt/ufuldstændigt — behandles som alle andre skrivninger med ukendt udfald (en puls sender fx stadig
    hvileværdien), aldrig som "intet sendt" (`not_sent` er altid falsk)."""

    def __init__(self, message: str, *, words_written: int, words_total: int):
        super().__init__(message)
        self.words_written = words_written
        self.words_total = words_total


class PlcApiError(PlcError):
    """Alle øvrige fejlsvar fra PLC'en (400/404/409/500 ... og uventede statusser)."""


def extract_error_message(status: int, body: Any, text: str) -> str:
    """Find den mest specifikke fejltekst i et PLC-svar.

    PLC'en svarer normalt `{"error": "...", "status": N}`, men vi må ikke antage det:
    tom body, ikke-JSON (fx en proxy-fejlside) og andre JSON-former skal også give
    en meningsfuld tekst.
    """
    if isinstance(body, dict):
        for key in ("error", "message", "detail"):
            value = body.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    if isinstance(body, dict) and isinstance(body.get("result"), str):  # /api/ext-svar uden "error"
        return f"slaven svarede '{body['result']}'"
    if isinstance(body, list) and body:
        parts = [str(item.get("msg", item)) if isinstance(item, dict) else str(item) for item in body]
        return "; ".join(parts)[:300]
    if text and text.strip():
        return text.strip()[:300]
    return f"HTTP {status} fra PLC"
