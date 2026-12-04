"""Kilde-henvisninger (@pos, @val:, @flow:, @alarm: …), grænser og id-mønstre for symbolopsætningen. Del af symbolstandarden (lag 3); udgives via `services/symbols.py`."""

from __future__ import annotations

import re
from typing import Any



MAX_POSITIONS, MAX_PLANES, MAX_SIGNALS, MAX_ANIMS = 8, 8, 8, 12


MAX_LOGIC, MAX_LOGIC_INPUTS = 8, 4


POS = "@pos"


ON = "@on"   # kilden "Altid til" (v0.71.0): animationen er altid aktiv, uden et tag


RATE_POS = "@pos"   # v6.9.4: pumpens flow-rate følger dens position (Fra = stop, Til = kører) — flow_calc.pump_running


VAL = "@val:"   # kilden "fast værdi" (v1.4.0): `@val:75` — et tal i stedet for et tag; kun for tal-animationer


VAL_TYPES = {"level", "opacity", "scale", "rotate", "move"}   # tal-animationer der kan styres af en fast værdi


FLOW = "@flow"   # kilden "symbolets flow" (v6.1.0): den beregnede mængde gennem symbolet, l/min (flow_calc.py)


# v6.12.6 (Jan: et statusfelt med "symbolets flow" viste altid 0 — det ligger ikke i rørnettet): flowet i ET ANDET element på
# tegningen (en tank, et rør, en pumpe): "@flow:<element>" → flow:<tegning>:<element>
FLOW_OF = "@flow:"


_FLOW_OF_ID = re.compile(r"^[A-Za-z_][\w.\-]{0,119}$")


def parse_flow_of(src: Any) -> str | None:
    """`@flow:tank_3` → "tank_3" (eller None)."""
    if isinstance(src, str) and src.startswith(FLOW_OF) and _FLOW_OF_ID.match(src[len(FLOW_OF):]):
        return src[len(FLOW_OF):]
    return None


# kilden "symbolets flow-niveau" (v6.4.0): det målte flow placeret mellem lav (0,00) og høj (1,00) — til løbelysets fart, blink, farve
LEVEL = "@flowlevel"


_WAY = re.compile(r"^[A-Za-z0-9_+-]{1,12}>[A-Za-z0-9_+-]{1,12}\Z")


def parse_val_ref(src: Any) -> float | None:
    """Tallet i en fast værdi (`@val:75` → 75.0); None hvis det ikke er en fast værdi eller tallet er ugyldigt/uendeligt."""
    if not isinstance(src, str) or not src.startswith(VAL):
        return None
    try:
        v = float(src[len(VAL):])
    except ValueError:
        return None
    return v if v == v and abs(v) != float("inf") else None


ALARM_REF = "@alarm:"   # kilden "alarm på et tag" (v0.74.0): @alarm:active:<tag> eller @alarm:unack:<tag>


ALARM_KINDS = ("active", "unack")


def parse_alarm_ref(src: Any) -> tuple[str, str] | None:
    """`@alarm:active:Pumpe1_Fejl` → ("active", "Pumpe1_Fejl"); None hvis det ikke er en (gyldig) alarmkilde."""
    if not isinstance(src, str) or not src.startswith(ALARM_REF):
        return None
    kind, _, tag = src[len(ALARM_REF):].partition(":")
    return (kind, tag) if kind in ALARM_KINDS and tag else None


def alarm_tag(kind: str, tag: str) -> str:
    """Live-navnet alarmmotoren udgiver (`:` findes ikke i tag-navne)."""
    return f"alarm:{tag}:{kind}"


_SIG_ID = re.compile(r"^[A-Za-z0-9_]{1,10}\Z")


_LOGIC_ID = re.compile(r"^L[0-9]{1,2}\Z")


_PIN = re.compile(r"[0-9]{4}")   # bruges med fullmatch: kun ASCII-cifre, ingen linjeskift
