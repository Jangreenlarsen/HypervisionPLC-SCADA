#!/usr/bin/env python3
"""Undtagelser fra pip-audit (SIK-13): læser .github/security/pip-audit-ignore.txt og skriver `--ignore-vuln ID`-argumenter.

Kun stdlib. Bruges af CI-jobbet `security`:

    ARGS=$(python deploy/pip_audit_ignores.py .github/security/pip-audit-ignore.txt)
    pip-audit -r backend/requirements.lock --strict --require-hashes --disable-pip $ARGS

Format, én undtagelse pr. linje (# = kommentar, tomme linjer springes over):  ID | begrundelse | udløbsdato (ÅÅÅÅ-MM-DD)
En udløbet undtagelse (dato før i dag) eller en ugyldig linje giver exit 1 og ingen argumenter — så fejler CI-trinnet, og sårbarheden
skal vurderes igen (ret biblioteket, eller forny undtagelsen med ny begrundelse og dato). Udløber en undtagelse inden for 14 dage,
skrives en advarsel.
"""
from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
WARN_DAYS = 14


@dataclass(frozen=True)
class Ignore:
    id: str
    reason: str
    expires: date


def parse(text: str, source: str = "pip-audit-ignore.txt") -> list[Ignore]:
    """Parser filen. ValueError (med alle fejl samlet) ved ugyldig linje, tom begrundelse, ugyldig dato eller dublet."""
    out: list[Ignore] = []
    errors: list[str] = []
    seen: set[str] = set()
    for no, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) != 3 or not all(parts):
            errors.append(f"{source}:{no}: forventer 'ID | begrundelse | ÅÅÅÅ-MM-DD' med alle tre felter udfyldt")
            continue
        vid, reason, exp = parts
        if not ID_RE.match(vid):
            errors.append(f"{source}:{no}: ugyldigt ID '{vid}'")
            continue
        try:
            expires = date.fromisoformat(exp)
        except ValueError:
            errors.append(f"{source}:{no}: ugyldig udløbsdato '{exp}' (brug ÅÅÅÅ-MM-DD)")
            continue
        if vid.lower() in seen:
            errors.append(f"{source}:{no}: {vid} står to gange")
            continue
        seen.add(vid.lower())
        out.append(Ignore(vid, reason, expires))
    if errors:
        raise ValueError("\n".join(errors))
    return out


def expired(ignores: list[Ignore], today: date) -> list[Ignore]:
    """Undtagelser, hvis udløbsdato er før i dag (på selve datoen gælder den stadig)."""
    return [i for i in ignores if i.expires < today]


def expiring_soon(ignores: list[Ignore], today: date) -> list[Ignore]:
    limit = today + timedelta(days=WARN_DAYS)
    return [i for i in ignores if today <= i.expires <= limit]


def build_args(ignores: list[Ignore]) -> str:
    return " ".join(f"--ignore-vuln {i.id}" for i in ignores)


def main(argv: list[str] | None = None, today: date | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print("brug: pip_audit_ignores.py <pip-audit-ignore.txt>", file=sys.stderr)
        return 2
    path = Path(argv[0])
    today = today or date.today()
    try:
        ignores = parse(path.read_text(encoding="utf-8") if path.exists() else "", path.name)
    except (OSError, ValueError) as e:
        print(f"::error::Ugyldig undtagelsesfil: {e}", file=sys.stderr)
        return 1
    gone = expired(ignores, today)
    if gone:
        for i in gone:
            print(f"::error::Undtagelsen for {i.id} udløb {i.expires.isoformat()} ({i.reason}) — vurder sårbarheden igen: ret biblioteket, "
                  f"eller forny undtagelsen med ny begrundelse og dato i {path.name}", file=sys.stderr)
        return 1
    for i in expiring_soon(ignores, today):
        print(f"::warning::Undtagelsen for {i.id} udløber {i.expires.isoformat()}", file=sys.stderr)
    for i in ignores:
        print(f"undtagelse {i.id} (til {i.expires.isoformat()}): {i.reason}", file=sys.stderr)
    print(build_args(ignores))
    return 0


if __name__ == "__main__":
    sys.exit(main())
