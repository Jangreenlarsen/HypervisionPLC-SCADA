#!/usr/bin/env python3
"""Licenstjek af CycloneDX-SBOM'er (SIK-13): fejler på licenser uden for en allowlist af AGPL-kompatible licenser og på manglende licens.

Kun stdlib. Bruges af CI-jobbet `security` (.github/workflows/ci.yml):

    python deploy/check_licenses.py --exceptions .github/security/license-exceptions.txt sbom-python.cdx.json sbom-npm.cdx.json

Regler
- Hver komponent får sin licens fra `licenses[]`: `expression` (SPDX-udtryk med AND/OR/WITH og parenteser), `license.id` (SPDX-id)
  eller `license.name` (fri tekst, fx en Python-classifier som "License :: OSI Approved :: MIT License").
- Poster med SPDX-id/-udtryk afgør: ALLE skal være tilladt (et OR-udtryk er tilladt, hvis én af grenene er; AND kræver begge).
  Findes kun navne (classifiers, fri tekst), er komponenten tilladt, hvis ét af dem kan oversættes til en tilladt licens.
- Manglende licens og ukendt/uoversat licens fejler — medmindre pakken står i undtagelsesfilen med netop den licens, som SBOM'en
  angiver (ændres licensen, fejler pakken igen). Format, én pr. linje: `pakke | licens | begrundelse` (# = kommentar).
- Afslutter med 0 (alt tilladt), 1 (overtrædelser) eller 2 (ugyldig fil/brug).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Iterator

# Tilladte (AGPL-3.0-kompatible) licenser, SPDX-id'er med små bogstaver. Gennemgået mod GNU's kompatibilitetsliste (SIK-13):
# permissive licenser (MIT, BSD, ISC, Apache-2.0, PSF, 0BSD, Zlib, Unlicense, CC0, BlueOak, MIT-0) og svag/stærk copyleft, som
# AGPL-3.0 kan kombineres med (LGPL 2.1+/3.0, MPL-2.0, GPL-3.0, AGPL-3.0). Bevidst ikke med: GPL-2.0-only, LGPL-2.0-only (uden "eller
# senere"), SSPL, BUSL, CC-BY-NC, "proprietary" — de kræver en begrundet undtagelse.
ALLOWED = {
    "mit", "mit-0", "isc", "0bsd", "unlicense", "cc0-1.0", "zlib", "blueoak-1.0.0",
    "bsd-2-clause", "bsd-3-clause",
    "apache-2.0",
    "psf-2.0", "python-2.0",
    "mpl-2.0",
    "lgpl-2.1-only", "lgpl-2.1-or-later", "lgpl-3.0-only", "lgpl-3.0-or-later",
    "gpl-3.0-only", "gpl-3.0-or-later",
    "agpl-3.0-only", "agpl-3.0-or-later",
}

# Forældede SPDX-id'er (og "+"-suffikset) → nuværende
DEPRECATED = {
    "lgpl-2.1": "lgpl-2.1-only", "lgpl-2.1+": "lgpl-2.1-or-later",
    "lgpl-3.0": "lgpl-3.0-only", "lgpl-3.0+": "lgpl-3.0-or-later",
    "gpl-3.0": "gpl-3.0-only", "gpl-3.0+": "gpl-3.0-or-later",
    "agpl-3.0": "agpl-3.0-only", "agpl-3.0+": "agpl-3.0-or-later",
}

# Fri tekst / classifiers → SPDX-id (små bogstaver). Kun entydige; "BSD License" og den uversionerede LGPL-classifier kan
# ikke afgøres og skal derfor have en undtagelse (eller et SPDX-id i pakkens metadata).
NAME_ALIASES = {
    "license :: osi approved :: mit license": "mit",
    "mit license": "mit",
    "license :: osi approved :: isc license (iscl)": "isc",
    "license :: osi approved :: apache software license": "apache-2.0",
    "apache software license": "apache-2.0",
    "apache license 2.0": "apache-2.0",
    "apache 2.0": "apache-2.0",
    "license :: osi approved :: python software foundation license": "psf-2.0",
    "python software foundation license": "psf-2.0",
    "license :: osi approved :: mozilla public license 2.0 (mpl 2.0)": "mpl-2.0",
    "mozilla public license 2.0 (mpl 2.0)": "mpl-2.0",
    "license :: osi approved :: the unlicense (unlicense)": "unlicense",
    "license :: osi approved :: zlib/libpng license": "zlib",
    "license :: osi approved :: gnu affero general public license v3": "agpl-3.0-only",
    "license :: osi approved :: gnu affero general public license v3 or later (agplv3+)": "agpl-3.0-or-later",
    "license :: osi approved :: gnu general public license v3 (gplv3)": "gpl-3.0-only",
    "license :: osi approved :: gnu general public license v3 or later (gplv3+)": "gpl-3.0-or-later",
    "license :: osi approved :: gnu lesser general public license v3 (lgplv3)": "lgpl-3.0-only",
    "license :: osi approved :: gnu lesser general public license v3 or later (lgplv3+)": "lgpl-3.0-or-later",
    "license :: cc0 1.0 universal (cc0 1.0) public domain dedication": "cc0-1.0",
}


def normalize_id(s: str) -> str:
    """SPDX-id → små bogstaver, forældede former og "+" oversat til den nuværende."""
    k = s.strip().lower()
    return DEPRECATED.get(k, k)


def is_allowed_id(s: str) -> bool:
    return normalize_id(s) in ALLOWED


_TOKEN = re.compile(r"\s*(\(|\)|[^\s()]+)")


def _tokens(expr: str) -> list[str]:
    out: list[str] = []
    pos = 0
    expr = expr.strip()
    while pos < len(expr):
        m = _TOKEN.match(expr, pos)
        if not m:
            break
        out.append(m.group(1))
        pos = m.end()
    return out


def eval_expression(expr: str) -> bool:
    """Er SPDX-udtrykket tilladt? OR: én gren er nok; AND: alle; WITH: grundlicensen afgør (undtagelsen er en tilføjelse).
    Præcedens som i SPDX: WITH > AND > OR. Rejser ValueError ved ugyldig syntaks (kalderen behandler det som ukendt)."""
    toks = _tokens(expr)
    if not toks:
        raise ValueError("tomt udtryk")
    pos = 0

    def peek() -> str | None:
        return toks[pos] if pos < len(toks) else None

    def take() -> str:
        nonlocal pos
        t = toks[pos]
        pos += 1
        return t

    def is_op(t: str | None) -> bool:
        return t is not None and t.upper() in ("AND", "OR", "WITH")

    def at(kw: str) -> bool:
        t = peek()
        return t is not None and t.upper() == kw

    def atom() -> bool:
        t = peek()
        if t is None:
            raise ValueError("udtrykket slutter for tidligt")
        if t == "(":
            take()
            v = or_expr()
            if peek() != ")":
                raise ValueError("manglende )")
            take()
            return v
        if t == ")" or is_op(t):
            raise ValueError(f"uventet {t!r}")
        take()
        ok = is_allowed_id(t)
        if at("WITH"):
            take()
            exc = peek()
            if exc is None or exc in ("(", ")") or is_op(exc):
                raise ValueError("WITH uden undtagelse")
            take()
        return ok

    def and_expr() -> bool:
        v = atom()
        while at("AND"):
            take()
            r = atom()
            v = v and r
        return v

    def or_expr() -> bool:
        v = and_expr()
        while at("OR"):
            take()
            r = and_expr()
            v = v or r
        return v

    result = or_expr()
    if pos != len(toks):
        raise ValueError(f"uventet {toks[pos]!r}")
    return result


def _name_allowed(name: str) -> bool:
    k = name.strip().lower()
    if not k:
        return False
    alias = NAME_ALIASES.get(k)
    if alias:
        return alias in ALLOWED
    try:  # "MIT", "Apache-2.0 OR MIT" som fri tekst er også gyldige SPDX-udtryk
        return eval_expression(name)
    except ValueError:
        return False


def check_component(licenses: list[dict[str, Any]] | None) -> tuple[bool, str]:
    """(tilladt, beskrivelse). Beskrivelsen er den licens, undtagelsesfilen skal navngive; "(mangler)" uden licens."""
    structured: list[tuple[str, bool]] = []
    names: list[tuple[str, bool]] = []
    for entry in licenses or []:
        if not isinstance(entry, dict):
            continue
        if isinstance(entry.get("expression"), str) and entry["expression"].strip():
            e = entry["expression"].strip()
            try:
                structured.append((e, eval_expression(e)))
            except ValueError:
                structured.append((e, False))
            continue
        lic = entry.get("license")
        if not isinstance(lic, dict):
            continue
        if isinstance(lic.get("id"), str) and lic["id"].strip():
            i = lic["id"].strip()
            structured.append((i, is_allowed_id(i)))
        elif isinstance(lic.get("name"), str) and lic["name"].strip():
            n = lic["name"].strip()
            names.append((n, _name_allowed(n)))
    if not structured and not names:
        return False, "(mangler)"
    if structured:
        # Navne ved siden af id/udtryk er blot en classifier-dublet af samme licens: id/udtryk afgør
        desc = "; ".join(d for d, _ in structured)
        return all(ok for _, ok in structured), desc
    desc = "; ".join(d for d, _ in names)
    return any(ok for _, ok in names), desc


def iter_components(items: list[Any]) -> Iterator[dict[str, Any]]:
    for c in items or []:
        if isinstance(c, dict):
            yield c
            yield from iter_components(c.get("components") or [])


def component_name(c: dict[str, Any]) -> str:
    n = str(c.get("name") or "?")
    g = c.get("group")
    return f"{g}/{n}" if g else n


def norm_pkg(n: str) -> str:
    return re.sub(r"[-_.]+", "-", n.strip()).lower()


def load_exceptions(path: Path | None) -> dict[str, tuple[str, str]]:
    """{normaliseret pakkenavn: (licens, begrundelse)}. ValueError ved fejl i filen."""
    out: dict[str, tuple[str, str]] = {}
    if path is None or not path.exists():
        return out
    for no, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) != 3 or not all(parts):
            raise ValueError(f"{path.name}:{no}: forventer 'pakke | licens | begrundelse' med alle tre felter udfyldt")
        pkg = norm_pkg(parts[0])
        if pkg in out:
            raise ValueError(f"{path.name}:{no}: {parts[0]} står to gange")
        out[pkg] = (parts[1], parts[2])
    return out


def check_sboms(sboms: list[dict[str, Any]], exceptions: dict[str, tuple[str, str]]) -> tuple[list[str], list[str], Counter[str]]:
    """(fejl, advarsler, tæller pr. licens). Fejl = komponenter uden tilladt licens og uden gyldig undtagelse."""
    errors: list[str] = []
    warnings: list[str] = []
    seen: Counter[str] = Counter()
    used: set[str] = set()
    for sbom in sboms:
        for c in iter_components(sbom.get("components") or []):
            name = component_name(c)
            version = str(c.get("version") or "?")
            ok, desc = check_component(c.get("licenses"))
            seen[desc] += 1
            if ok:
                continue
            exc = exceptions.get(norm_pkg(name))
            if exc is not None and exc[0].strip().lower() == desc.strip().lower():
                used.add(norm_pkg(name))
                continue
            if exc is not None:
                errors.append(f"{name} {version}: licensen er '{desc}', men undtagelsen gælder '{exc[0]}' — gennemgå og ret undtagelsen")
            elif desc == "(mangler)":
                errors.append(f"{name} {version}: ingen licens i SBOM'en")
            else:
                errors.append(f"{name} {version}: licensen '{desc}' er ikke på listen over AGPL-kompatible licenser")
    for pkg in sorted(set(exceptions) - used):
        warnings.append(f"undtagelsen for '{pkg}' bruges ikke (pakken er væk, eller licensen er nu tilladt) — fjern den")
    return errors, warnings, seen


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Licenstjek af CycloneDX-SBOM'er mod en allowlist af AGPL-kompatible licenser")
    ap.add_argument("sbom", nargs="+", type=Path, help="CycloneDX JSON-filer")
    ap.add_argument("--exceptions", type=Path, default=None, help="undtagelsesfil: 'pakke | licens | begrundelse'")
    args = ap.parse_args(argv)
    sboms: list[dict[str, Any]] = []
    for p in args.sbom:
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            print(f"::error::Kan ikke læse SBOM {p}: {e}")
            return 2
        if not isinstance(data, dict) or not isinstance(data.get("components"), list):
            print(f"::error::{p} er ikke en CycloneDX-SBOM med 'components'")
            return 2
        sboms.append(data)
    try:
        exceptions = load_exceptions(args.exceptions)
    except (OSError, ValueError) as e:
        print(f"::error::Undtagelsesfilen er ugyldig: {e}")
        return 2
    errors, warnings, seen = check_sboms(sboms, exceptions)
    total = sum(seen.values())
    for lic, n in sorted(seen.items(), key=lambda kv: (-kv[1], kv[0])):
        print(f"  {n:3d}  {lic}")
    for w in warnings:
        print(f"::warning::{w}")
    for e in errors:
        print(f"::error::{e}")
    if errors:
        print(f"{len(errors)} af {total} komponenter har ingen tilladt licens (tilføj kun en undtagelse efter en begrundet vurdering).")
        return 1
    print(f"OK: alle {total} komponenter har en AGPL-kompatibel licens ({len(exceptions)} undtagelser).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
