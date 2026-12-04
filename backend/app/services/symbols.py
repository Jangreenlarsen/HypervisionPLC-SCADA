"""Symbolstandard: én konfiguration pr. symbol (lag 3).

Spec: docs/SYMBOLSTANDARD.md · teknik: docs/SYMBOLSTANDARD_IMPLEMENTERING.md afsnit 3 og 5.1.
Reference for opførsel: docs/prototyper/symbolguide.html (`validate`).

Konfigurationen valideres her — guiden i browseren viser det samme live, men serveren afgør. Fejl samles pr.
trin i guiden (2 Signaler, 3 Kontakter, 4 Visning, 5 Betjening), så frontend kan sætte fejlprikker; advarsler
blokerer ikke.

Delene valideres mod tegningens geometri (ikke en kopi af bibliotekets beskrivelse): Niveau kræver et <rect>,
Værdi et <text>, Løbelys streger eller et rør. Så virker reglerne også for symboler brugeren selv har tegnet.
"""

from __future__ import annotations

import logging
import math
import re
from typing import Any, Callable, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from ..storage.db import Database
from .auth import CurrentUser, hash_password
from .bindings import (DEFAULT_OFF, DEFAULT_ON, ColorParams, FlowParams, LevelParams, MoveParams, RangeParams,
                       RotateParams, TextParams, ToggleParams, _P, _color)
from .expression import ExpressionError, validate_expression
from .errors import ServiceError
from .operate import INT_RANGES, to_raw
from .svg_sanitize import describe_element, index_svg, named_symbols
from .tagsource import TagSourceError, parse_source

log = logging.getLogger(__name__)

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


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ------------------------------------------------------------------ skema (afsnit 3.2)

class Position(_M):
    label: str = Field(max_length=20)
    # v6.7.0 (design B): typens tilstand, positionen er — `label` er navnet på tegningen. None = en egen position (som før)
    state: str | None = Field(default=None, max_length=30)

    @field_validator("state")
    @classmethod
    def _state(cls, v: str | None) -> str | None:
        v = " ".join((v or "").split())
        if v and any(ord(c) < 32 for c in v):
            raise ValueError("tilstandens navn må ikke indeholde kontroltegn")
        return v or None

    _l = field_validator("label")(lambda cls, v: " ".join((v or "").split()))


class Signal(_M):
    id: str
    tag: str = Field(default="", max_length=64)
    fb: str = Field(default="", max_length=64)
    write: Literal["set", "pulse"] = "set"
    ms: int = 500
    rest: float | None = None
    virtual: bool = False   # fjernet (v6.0.0-b0395, virtuelle signaler): læses fra ældre opsætninger, men ignoreres og gemmes som False

    _s = field_validator("tag", "fb")(lambda cls, v: (v or "").strip())


def feedback_coverage(cfg: "SymbolConfig") -> str:
    """Tilbagemelding på kontaktplanernes signaler: 'all', 'none' eller 'mixed' (v2.5.1). Blandet er ikke tilladt."""
    used = {p.signal for p in cfg.planes}
    fbs = [bool(s.fb) for s in cfg.signals if s.id in used]
    return "all" if fbs and all(fbs) else "mixed" if any(fbs) else "none"


def has_feedback(cfg: "SymbolConfig") -> bool:
    """Har alle signaler i kontaktplanerne en tilbagemelding? Kræves for Vis = PLC'ens position (v2.5.1)."""
    return feedback_coverage(cfg) == "all"


class Plane(_M):
    signal: str
    values: list[float | None]


class LogicInput(_M):
    """Én indgang til en logikblok: et tag (til/fra, eller et tal sammenlignet med en grænse) eller en tidligere blok (`@L1`)."""
    src: str = Field(default="", max_length=64)
    neg: bool = False                                  # NOT på indgangen
    cmp: Literal["", "ge", "le", "eq"] = ""            # kun for tal-tags: ≥, ≤, =
    value: float | None = None

    _s = field_validator("src")(lambda cls, v: (v or "").strip())


class LogicBlock(_M):
    """AND/OR over 1–4 indgange (+ NOT pr. indgang og på resultatet). Kan bruges som kilde (`@L1`) i animationer og som indgang i senere blokke."""
    id: str
    name: str = Field(default="", max_length=40)
    op: Literal["and", "or"] = "and"
    inputs: list[LogicInput] = Field(default_factory=list, max_length=MAX_LOGIC_INPUTS)
    invert: bool = False

    _n = field_validator("name")(lambda cls, v: " ".join((v or "").split()))


class Lock(_M):
    positions: list[bool] = Field(default_factory=list)
    leave: bool = False


# Animationernes parametre: appens bindingsparametre (bindings.py) + det der kun giver mening for symboler —
# værdier pr. position (kilde = symbolets position), "når ≥ X" og blinkfrekvens.
class AColor(ColorParams):
    colors: list[str] | None = None

    @field_validator("colors")
    @classmethod
    def _cols(cls, v: list[str] | None) -> list[str] | None:
        return None if v is None else [_color(c) for c in v]


class AToggle(ToggleParams):
    at_least: float | None = None
    set: list[bool] | None = None


class ABlink(AToggle):
    speed: Literal["slow", "normal", "fast"] = "normal"


FLICKER_PALETTE = ["#ff3b00", "#ff8c1a", "#ffd21a"]   # rød, orange, gul


class AFlicker(AToggle):
    """Blafrer: delen blafrer og skifter tilfældigt mellem farverne i `palette` (1–3; v0.70.0), mens kilden er aktiv
    (som Roterer: til/fra, ≥, pr. position). `color` er fra v0.69.0 (én farve) og bruges, hvis der ikke er en palette."""
    palette: list[str] = Field(default_factory=lambda: list(FLICKER_PALETTE), min_length=1, max_length=3)
    color: str | None = None

    @field_validator("palette")
    @classmethod
    def _pal(cls, v: list[str]) -> list[str]:
        return [_color(c) for c in v]

    @field_validator("color")
    @classmethod
    def _col(cls, v: str | None) -> str | None:
        return None if v is None else _color(v)

    @model_validator(mode="after")
    def _from_color(self) -> "AFlicker":
        # gemt med v0.69.0: én farve og ingen palette → den farve først, derefter standardfarverne
        if "palette" not in self.model_fields_set and self.color:
            self.palette = [self.color, *FLICKER_PALETTE[1:]]
        return self


class AText(TextParams):
    pass


class ARotate(RotateParams):
    angles: list[float] | None = None
    # Hastighed (v0.97.0): sekunder om drejet; 0 = med det samme; None = som før (glidende pr. position, ellers straks)
    glide_s: float | None = Field(default=None, ge=0, le=10)


class AMove(MoveParams):
    dxs: list[float] | None = None
    dys: list[float] | None = None


class AScale(RangeParams):
    """Størrelse (v0.85.0): delen skaleres om sin midte — size_min % ved min, size_max % ved max."""
    size_min: float = Field(default=50, gt=0, le=1000)
    size_max: float = Field(default=150, gt=0, le=1000)


class ASegments(_P):
    """Segment-display (v2.9.0): tallet vises på displayets cifre (7- eller 11-segment, antal cifre efter tegningen).
    `expression`/`decimals` som under Værdi; `zeros`: foranstillede nuller; `align`: højre eller venstre; `on`/`off`: farver."""
    decimals: int | None = Field(default=None, ge=0, le=6)
    expression: str = Field(default="", max_length=80)
    zeros: bool = False
    align: Literal["right", "left"] = "right"
    on: str = "#7cc47f"
    off: str = "#3d3d3d"

    _cols = field_validator("on", "off")(lambda cls, v: _color(v))

    @field_validator("expression")
    @classmethod
    def _expression(cls, v: str) -> str:
        try:
            return validate_expression(v)
        except ExpressionError as exc:
            raise ValueError(f"beregningen er ugyldig: {exc}") from None


class AFlow(FlowParams):
    dirs: list[Literal[-1, 0, 1]] | None = None


ANIM_PARAMS: dict[str, type[BaseModel]] = {
    "fill": AColor, "stroke": AColor, "blink": ABlink, "visible": AToggle, "spin": AToggle,
    "level": LevelParams, "opacity": RangeParams, "text": AText, "rotate": ARotate, "move": AMove, "flow": AFlow,
    "flicker": AFlicker, "scale": AScale, "segments": ASegments,
}
ANIM_LABEL = {"fill": "Farve", "stroke": "Stregfarve", "blink": "Blink", "visible": "Synlig", "spin": "Roterer",
              "level": "Niveau", "opacity": "Gennemsigtighed", "text": "Værdi", "rotate": "Drej", "move": "Flyt",
              "flow": "Løbelys", "flicker": "Blafrer", "scale": "Størrelse", "segments": "Segmenter"}
# Animationer der kan være "aktiv/passiv" (til/fra-agtige); de andre følger et tal hele tiden
WHEN_TYPES = {"fill", "stroke", "blink", "visible", "spin", "flicker", "flow"}
# Parametre pr. position: (feltnavn(e) der skal have én værdi pr. position) — kun når kilden er @pos
POS_FIELDS = {"fill": ("colors",), "stroke": ("colors",), "blink": ("set",), "visible": ("set",), "spin": ("set",),
              "rotate": ("angles",), "move": ("dxs", "dys"), "flow": ("dirs",), "text": (), "flicker": ("set",), "segments": ()}
NUMERIC_ONLY = {"level", "opacity", "scale", "segments"}


class Anim(_M):
    part: str = Field(max_length=120)
    type: Literal["fill", "stroke", "blink", "visible", "spin", "level", "opacity", "text", "rotate", "move", "flow", "flicker", "scale", "segments"]
    # "aktiv/passiv" (v0.72.0): når animationen ikke er aktiv, rører den ikke delen — så kan en anden (eller standarden)
    # på samme del bestemme. Standard: "aktiv/ikke aktiv" (viser sin fra-tilstand).
    when: bool = False
    src: str = Field(default="", max_length=120)
    params: dict[str, Any] = Field(default_factory=dict)
    only: list[bool] | None = None
    auto: bool = False      # fjernet (v6.0.0-b0395, signalvejenes grundanimationer): læses fra ældre opsætninger, men ignoreres
    # v1.12.0: et tag hvis værdi ER positionsnummeret (0, 1, 2 …) — animationen får én værdi pr. position, som med kilden "position"
    by_value: bool = False
    # v1.13.0: hvilke tag-værdier hører til hvilken position — "fra-værdi" pr. position (stigende). Position j gælder for værdier
    # fra pos_values[j] op til næste positions fra-værdi; under den første: ingen position. None = værdien ER positionsnummeret.
    pos_values: list[float] | None = Field(default=None, max_length=MAX_POSITIONS)

    _s = field_validator("src", "part")(lambda cls, v: (v or "").strip())


CHART_RANGES = (900, 3600, 8 * 3600, 86400, 7 * 86400)
MAX_CHART_TAGS = 4


class Chart(_M):
    """Trendgraf (v0.91.0): historikken for 1-4 tags som kurve eller søjler over en periode."""
    tags: list[str] = Field(default_factory=list, max_length=MAX_CHART_TAGS)
    range_s: int = 3600
    style: Literal["line", "bar"] = "line"
    bars: int = Field(default=24, ge=4, le=60)
    y_min: float | None = None
    y_max: float | None = None
    title: str = Field(default="", max_length=60)
    # forklaringen med tagenes navne og værdier (v0.93.0)
    legend: Literal["top", "bottom", "none"] = "top"
    font_scale: float = Field(default=1.0, ge=0.5, le=3.0)
    bold: bool = True
    values: bool = True
    # middelkurve (v1.21.0): glidende middelværdi over de seneste avg_h timer (0 = ingen), som stiplet linje (both) eller i stedet (avg)
    avg_h: float = Field(default=0, ge=0, le=720)
    avg_mode: Literal["both", "avg"] = "both"

    @field_validator("range_s")
    @classmethod
    def _range(cls, v: int) -> int:
        if v not in CHART_RANGES:
            raise ValueError(f"perioden skal være en af {', '.join(str(r) for r in CHART_RANGES)} sekunder")
        return v

    @field_validator("tags")
    @classmethod
    def _tags(cls, v: list[str]) -> list[str]:
        out: list[str] = []
        for t in v:
            t = (t or "").strip()
            if t and t not in out:
                out.append(t)
        return out


class FlowSource(_M):
    """Flow-rate eller restriktion (v6.1.0): et tag eller en fast værdi (`@val:0.5`); værdien divideres med `max` (fx 100 for
    et tag i procent) og holdes i 0–1. Tom = 1 (fuld rate / ingen restriktion)."""
    src: str = Field(default="", max_length=64)
    max: float = Field(default=1, gt=0, le=1_000_000)

    _s = field_validator("src")(lambda cls, v: (v or "").strip())


class PortColors(_M):
    """Portfarver ud fra de åbne veje (v6.3.0): i hver position får punkterne på en åben vej farven `open`, de andre `closed`.
    Punkternes dele (port_a, port_b …) står i symboltypens Ind/ud og veje."""
    open: str = "#2e7d32"
    closed: str = "#000000"
    anim: Literal["stroke", "fill"] = "stroke"

    _c = field_validator("open", "closed")(lambda cls, v: _color(v))


class MeasuredFlow(_M):
    """Målt flow (v6.3.0) med baseline (v6.4.0, Jan): et tag fra en flowsensor, og hvad der er LAVT og HØJT flow (fx 15,1 og 16,5
    l/min). Det målte flow mellem dem bliver symbolets flow-niveau 0,00–1,00 (kilden "symbolets flow-niveau")."""
    src: str = Field(default="", max_length=64)
    max: float = Field(default=1, gt=0, le=1_000_000)      # (fra v6.3.0, bruges ikke — beholdt, så gemte opsætninger kan læses)
    low: float = Field(default=0, ge=-1_000_000, le=1_000_000)
    high: float = Field(default=100, ge=-1_000_000, le=1_000_000)

    _s = field_validator("src")(lambda cls, v: (v or "").strip())

    @model_validator(mode="after")
    def _range(self) -> "MeasuredFlow":
        if not self.low < self.high:
            raise ValueError("målt flow: lavt flow skal være mindre end højt flow")
        return self


class FlowCfg(_M):
    """Symbolets rolle i flowberegningen (v6.1.0, flow_calc.py)."""
    pump: bool = False                                        # pumper (giver flow fra IND til UD)
    capacity: int = Field(default=100, ge=0, le=65535)        # l/min ved fuld rate
    rate: FlowSource = Field(default_factory=FlowSource)      # pumpens flow-rate 0–1
    restrict: FlowSource = Field(default_factory=FlowSource)  # restriktion 0 (blokeret) – 1 (ingen)
    # Ventiler med positioner: de åbne veje ("AB>A") i hver position; None = alle veje er åbne
    open: list[list[str]] | None = Field(default=None, max_length=MAX_POSITIONS)
    # v6.3.0: en flowmåler (et tag med det målte flow, l/min) — pumperne gennem symbolet skaleres efter målingen
    measured: MeasuredFlow = Field(default_factory=MeasuredFlow)
    port_colors: PortColors | None = None


class LookItem(_M):
    """Én dels udseende i en tilstand (v6.7.0): farve (fill/stroke), vinkel (rotate) eller Til/Fra (visible/blink/spin)."""
    part: str = Field(pattern=r"^[a-z0-9_]{1,40}$")
    anim: Literal["fill", "stroke", "rotate", "visible", "blink", "spin"]
    value: bool | float | str

    @model_validator(mode="after")
    def _value(self) -> "LookItem":
        if self.anim in ("fill", "stroke"):
            self.value = _color(self.value if isinstance(self.value, str) else "")
        elif self.anim == "rotate":
            if isinstance(self.value, bool) or not isinstance(self.value, (int, float)) or not -360 <= self.value <= 360:
                raise ValueError("vinklen skal være et tal mellem −360 og 360")
        elif not isinstance(self.value, bool):
            raise ValueError("værdien skal være Til eller Fra")
        return self


class SymbolConfig(_M):
    type: str = "custom"
    op: Literal["positions", "pulse", "entry", "view"] = "view"
    passive: bool = False   # v2.8.0: positioner vises fra tilbagemeldingen, symbolet kan ikke betjenes (kun med op = positions)
    positions: list[Position] = Field(default_factory=list, max_length=MAX_POSITIONS)
    signals: list[Signal] = Field(default_factory=list, max_length=MAX_SIGNALS)
    planes: list[Plane] = Field(default_factory=list, max_length=MAX_PLANES)
    fault: str = Field(default="", max_length=64)
    display: Literal["remote", "local"] = "remote"
    validate_s: float = 5
    alarm: Literal["", "low", "medium", "high"] = "medium"
    confirm: bool = True
    badge: bool = True   # v2.12.0: tilstandsmærket (✓ … ! ?) på Overview — kan fravælges
    # NY-7: driftsart (manuel/auto). Id på ét af symbolets signaler (uden for kontaktplanerne): dets værdi (tilbagemelding, ellers
    # kommando) er driftsarten, og det skrives, når operatøren skifter driftsart. Kun for positioner. `mode_auto_high`: 1 = auto.
    mode_signal: str = Field(default="", max_length=10)
    mode_auto_high: bool = True
    click: Literal["dialog", "step"] = "dialog"   # v1.11.0: "step" = tryk venstre/højre side af symbolet for at skifte position
    pulse_ms: int = 500
    lock: Lock = Field(default_factory=Lock)
    anims: list[Anim] = Field(default_factory=list, max_length=MAX_ANIMS)
    logic: list[LogicBlock] = Field(default_factory=list, max_length=MAX_LOGIC)
    chart: Chart | None = None
    flow: FlowCfg | None = None     # v6.1.0: flowberegningen
    # v6.7.0 (design B): afvigelser fra typens udseende pr. tilstand — {tilstand: [{part, anim, value}]}; resten følger typen
    state_look: dict[str, list[LookItem]] = Field(default_factory=dict)

    @field_validator("state_look")
    @classmethod
    def _state_look(cls, v: dict[str, list[LookItem]]) -> dict[str, list[LookItem]]:
        if len(v) > 12 or any(not k.strip() or len(k) > 30 or any(ord(c) < 32 for c in k) or len(items) > 24 for k, items in v.items()):
            raise ValueError("højst 12 tilstande med højst 24 afvigelser hver")
        return {k: items for k, items in v.items() if items}

    _f = field_validator("fault")(lambda cls, v: (v or "").strip())


# ------------------------------------------------------------------ hjælp

def _fmt(v: float) -> str:
    return f"{v:g}"


def _is_set(v: Any) -> bool:
    return v is not None


PSEUDO_KINDS = ("pos", "remote", "state", "locked")

def too_many_anims(config: Any, element: str = "") -> bool:
    """Over grænsen for antal animationer (12)? — til backup/forudindstillinger, som valideres uden element."""
    n = len((config or {}).get("anims") or []) if isinstance(config, dict) else 0
    return n > MAX_ANIMS


def is_logic_ref(src: Any) -> bool:
    """`@L1` — kilden er en logikblok (`@pos` er positionen, `@on` er "Altid til")."""
    return isinstance(src, str) and src.startswith("@") and src not in (POS, ON, FLOW, LEVEL) and not src.startswith((ALARM_REF, VAL, FLOW_OF))


def split_logic_ref(src: str, own: str = "") -> tuple[str, str]:
    """`@L1` → (eget symbol, L1); `@pumpe:L1` → (pumpe, L1) — en blok i et andet symbol på samme tegning."""
    element, _, block = src[1:].rpartition(":")
    return (element or own), block


def cfg_refs(cfg: dict[str, Any]) -> list[str]:
    """Alle henvisninger til logikblokke (`@L1`, `@symbol:L1`) i en konfiguration: blokkenes indgange,
    animationernes kilde og løbelysets retning."""
    refs = [i.get("src", "") for b in cfg.get("logic", []) for i in b.get("inputs", [])]
    for a in cfg.get("anims", []):
        refs.append(a.get("src", ""))
        refs.append(str((a.get("params") or {}).get("dir_tag") or ""))
    return [r for r in refs if is_logic_ref(r)]


def logic_pseudo_tags(drawing_id: str, element: str, cfg: dict[str, Any]) -> dict[str, str]:
    """{blok-id: pseudo-tag i live-cachen} for symbolets logikblokke."""
    return {b["id"]: pseudo_tag(drawing_id, element, f"logic:{b['id']}") for b in cfg.get("logic", [])}


def pseudo_tag(drawing_id: str, element: str, kind: str) -> str:
    """Afledt værdi for et symbol i live-cachen (afsnit 5.2). `:` findes ikke i tag-navne, så navnene kan ikke kollidere."""
    return f"sym:{drawing_id}:{element}:{kind}"


def config_tags(config: dict[str, Any]) -> list[str]:
    """Alle tags en konfiguration læser eller skriver (signaler, tilbagemeldinger, fejl/låst, animationskilder og
    løbelysets retnings-tag). Bruges overalt hvor en tegnings tags samles (regel 12)."""
    out: list[str] = []

    def add(name: Any) -> None:
        if isinstance(name, str) and name and not name.startswith("@") and not name.startswith(("sym:", "path:")) and name not in out:   # (sym:/path: = intern værdi / en fjernet signalvejs gamle tag)
            out.append(name)

    for s in config.get("signals", []):
        add(s.get("tag"))
        add(s.get("fb"))
    add(config.get("fault"))
    for b in config.get("logic", []):
        for i in b.get("inputs", []):
            add(i.get("src"))
    for t in (config.get("chart") or {}).get("tags", []):   # trendgrafens tags (adgang, sletning, Trends)
        add(t)
    for a in config.get("anims", []):
        if (alarm := parse_alarm_ref(a.get("src"))) is not None:
            add(alarm[1])
        add(a.get("src"))
        if a.get("type") == "flow":
            add((a.get("params") or {}).get("dir_tag"))
    for k in ("rate", "restrict", "measured"):   # flowberegningens tags (v6.1.0; målt flow v6.3.0)
        add(((config.get("flow") or {}).get(k) or {}).get("src"))
    return out


def _input_value(lv: Any, inp: dict[str, Any]) -> bool | None:
    """Indgangens sandhedsværdi; None = ukendt (komm.fejl, manglende værdi eller forkert type)."""
    if lv is None or lv.quality != "good" or lv.value is None:
        return None
    v = lv.value
    if isinstance(v, bool):
        return v
    if not isinstance(v, (int, float)):
        return None
    cmp, limit = inp.get("cmp") or "", inp.get("value")
    if not cmp or limit is None:
        return v != 0
    if cmp == "ge":
        return v >= limit
    if cmp == "le":
        return v <= limit
    return abs(v - limit) <= 1e-9 * max(1.0, abs(limit))


def logic_results(configs: dict[str, dict[str, Any]], value_of: Callable[[str], Any]) -> dict[tuple[str, str], bool | None]:
    """Beregn alle logikblokke på én tegning: {(symbol, blok-id): Til/Fra/ukendt}. `configs` = symbol → konfiguration.
    Tre-værdi-logik: en afgørende indgang vinder (AND med en Fra = Fra, OR med en Til = Til) selv om en anden er
    ukendt; ellers er resultatet ukendt. En blok kan bruge blokke i andre symboler (`@symbol:L1`); en løkke
    (afvises ved gem) giver ukendt i stedet for uendelig rekursion."""
    memo: dict[tuple[str, str], bool | None] = {}
    visiting: set[tuple[str, str]] = set()

    def block(element: str, bid: str) -> bool | None:
        key = (element, bid)
        if key in memo:
            return memo[key]
        b = next((x for x in (configs.get(element) or {}).get("logic", []) if x.get("id") == bid), None)
        if b is None or key in visiting:
            return None
        visiting.add(key)
        vals: list[bool | None] = []
        for inp in b.get("inputs", []):
            src = inp.get("src") or ""
            if src.startswith("@"):
                v = block(*split_logic_ref(src, element))
            else:
                v = _input_value(value_of(src), inp)
            vals.append(None if v is None else (not v if inp.get("neg") else v))
        if not vals:
            r = None
        elif b.get("op") == "or":
            r = True if any(v is True for v in vals) else False if all(v is False for v in vals) else None
        else:
            r = False if any(v is False for v in vals) else True if all(v is True for v in vals) else None
        visiting.discard(key)
        memo[key] = (not r) if (r is not None and b.get("invert")) else r
        return memo[key]

    for element, cfg in configs.items():
        for b in cfg.get("logic", []):
            block(element, b["id"])
    return memo


def evaluate_logic(blocks: list[dict[str, Any]], value_of: Callable[[str], Any]) -> dict[str, bool | None]:
    """Ét symbols blokke alene (uden henvisninger til andre symboler)."""
    res = logic_results({"": {"logic": blocks}}, value_of)
    return {bid: v for (_, bid), v in res.items()}


def targets(cfg: dict[str, Any], k: int) -> dict[str, float]:
    """Hvad position k sætter: {signal-id: værdi} fra kontaktplanerne (første plan pr. signal; tomme celler røres ikke)."""
    out: dict[str, float] = {}
    sigs = {s["id"] for s in cfg.get("signals", [])}
    for p in cfg.get("planes", []):
        if p["signal"] in sigs and p["signal"] not in out and k < len(p["values"]) and p["values"][k] is not None:
            out[p["signal"]] = p["values"][k]
    return out


def positions_between(cfg: dict[str, Any], origin: int | None, target: int) -> set[int]:
    """Positionerne på vejen fra `origin` til `target`: dem hvor hvert signal har enten udgangspositionens eller målets værdi
    (et binært symbol skrives bit for bit, så PLC'en kan passere mellemkoder). Altid med `origin` og `target`. Ukendt
    udgangsposition → kun målet. Signaler, en position ikke rører, giver ingen begrænsning."""
    if origin is None:
        return {target}
    a, b = targets(cfg, origin), targets(cfg, target)
    allowed = {sid: [v for v in (a.get(sid), b.get(sid)) if v is not None] for sid in {*a, *b}}
    out = {origin, target}
    for j in range(len(cfg.get("positions", []))):
        t = targets(cfg, j)
        if all(sid not in t or any(math.isclose(float(t[sid]), float(v), abs_tol=1e-9) for v in vals)
               for sid, vals in allowed.items() if vals):
            out.add(j)
    return out


def write_plan(cfg: dict[str, Any], k: int, current: Callable[[str], Any] | None = None) -> list[dict[str, Any]]:
    """Skriveplanen for et skift til position k (prototypens `plannedWrites`):
    - sat-signaler springes over hvis kommando-tagget allerede har værdien (`current(tag)`; None = ukendt → skriv);
    - pulssignaler skrives altid (værdi, så hvileværdi efter `ms`);
    - break-before-make: skrivninger mod 0/Fra først, derefter resten — i planernes rækkefølge.
    → [{"signal", "tag", "value", "pulse": bool, "ms", "rest"}]"""
    sigs = {s["id"]: s for s in cfg.get("signals", [])}
    plan = []
    for sid, value in targets(cfg, k).items():
        s = sigs[sid]
        if not s.get("tag"):
            continue
        pulse = s.get("write") == "pulse"
        if not pulse and current is not None:
            now = current(s["tag"])
            if now is not None and not isinstance(now, str) and math.isclose(float(now), float(value), abs_tol=1e-9):
                continue
        plan.append({"signal": sid, "tag": s["tag"], "value": value, "pulse": pulse,
                     "ms": s.get("ms", 500) if pulse else None, "rest": s.get("rest") if pulse else None})
    return sorted(plan, key=lambda w: 0 if float(w["value"]) == 0 else 1)


def needs_pin(cfg: dict[str, Any], shown: int | None, to: int) -> bool:
    """Nøglelås: låst mål, eller (med "kode for at forlade") en låst vist position der forlades."""
    lock = cfg.get("lock") or {}
    locked = lock.get("positions") or []
    is_locked = lambda j: j is not None and 0 <= j < len(locked) and bool(locked[j])  # noqa: E731
    return is_locked(to) or (bool(lock.get("leave")) and is_locked(shown) and shown != to)


def config_bindings(drawing_id: str, element: str, cfg: dict[str, Any], parts: set[str]) -> list[dict[str, Any]]:
    """Symbolets animationer som almindelige bindinger, så Overview tegner dem med den eksisterende motor
    (afsnit 7.1). Kilden "position" bliver pseudo-tagget `…:pos` med `params.pos = True`; "gælder i positionerne"
    bliver `params.only` + `params.pos_tag`; "aktiv/passiv" bliver `params.when`. Dele der ikke findes i tegningen,
    springes over. Rækkefølgen bevares: står flere animationer af samme slags på samme del, og er mindst én aktiv/passiv,
    vinder den øverste aktive (canvas.ts); ellers vinder den sidste."""
    pos_tag = pseudo_tag(drawing_id, element, "pos")
    labels = [p["label"] for p in cfg.get("positions", [])]
    out: list[dict[str, Any]] = []
    for i, a in enumerate(cfg.get("anims", [])):
        target = element if a["part"] == "all" else a["part"]
        if target != element and target not in parts:
            continue
        params = {k: v for k, v in (a.get("params") or {}).items() if v is not None}
        if a["src"] == POS or a.get("by_value"):
            params["pos"] = True   # tagets/positionens værdi (0, 1, 2 …) vælger værdien i listen
            if a.get("by_value") and a.get("pos_values"):
                params["pos_values"] = a["pos_values"]   # tagets værdi → position efter fra-værdierne (aldrig midt imellem)
            if a["type"] == "text":
                params["labels"] = labels
        dir_ref = params.get("dir_tag")
        if isinstance(dir_ref, str) and is_logic_ref(dir_ref):   # løbelysets retning styret af en logikblok
            owner, bid = split_logic_ref(dir_ref, element)
            params["dir_tag"] = pseudo_tag(drawing_id, owner, f"logic:{bid}")
        if a.get("only"):
            params["only"] = a["only"]
            params["pos_tag"] = pos_tag
        if a.get("when"):
            params["when"] = True
        if a["type"] in ("fill", "stroke") and not params.get("pos"):
            params["nonzero_on"] = True   # v6.8.1: guidens "Over 0"/"0" gælder også med ekstra grænser (animate.ts colorFor)
        if is_logic_ref(a["src"]):
            owner, bid = split_logic_ref(a["src"], element)
            tag = pseudo_tag(drawing_id, owner, f"logic:{bid}")
        elif (alarm := parse_alarm_ref(a["src"])) is not None:
            tag = alarm_tag(*alarm)
        elif a["src"] == LEVEL:
            tag = f"flowlvl:{drawing_id}:{element}"      # 0,00 (lavt flow) … 1,00 (højt flow), flow_calc.flow_levels
            if a["type"] == "flow":
                params["mode"] = "onoff"
                params["flow_max"] = 1                   # løbelysets fart efter niveauet
        elif a["src"] == FLOW or parse_flow_of(a["src"]):
            tag = f"flow:{drawing_id}:{parse_flow_of(a['src']) or element}"
            params.setdefault("abs", True)       # mængden (uden fortegn) til farve/blink
            if a["type"] == "flow":
                params["mode"] = "onoff"         # et symbols flow er en mængde uden retning: løbelyset kører, når der er flow
                params.pop("abs", None)
        else:
            tag = pos_tag if a["src"] == POS else a["src"]
        out.append({"element": target, "position": 1000 + i, "tag": tag,
                    "anim": a["type"], "params": params, "source": "symbol", "symbol": element})
    return out


def part_instance(element: str, part: str, ids: set[str]) -> str | None:
    """Delens id i tegningen: bibliotekets del `port_a` hedder `<symbol>_port_a` (evt. med et løbenummer) på et indsat symbol."""
    for cand in (f"{element}_{part}", part):
        if cand in ids:
            return cand
    rx = re.compile(rf"(^|_){re.escape(part)}(_\d+)?$")
    hits = sorted(i for i in ids if rx.search(i))
    return hits[0] if len(hits) == 1 else None


def port_color_bindings(drawing_id: str, element: str, cfg: dict[str, Any], flow_def: dict[str, Any] | None,
                        ids: set[str], taken: set[tuple[str, str]]) -> list[dict[str, Any]]:
    """Portfarver ud fra de åbne veje (v6.3.0, PLAN.md › Flow-model runde 2): for en ventil med positioner farves hvert punkt med
    en del (port_a …) efter, om det ligger på en åben vej i positionen. Bindingerne følger positionen (`pos`), og lægges aldrig
    oven på en animation af samme slags på delen (`taken`)."""
    fl = cfg.get("flow") or {}
    pc = fl.get("port_colors")
    opens = fl.get("open")
    if not pc or cfg.get("op") != "positions" or not isinstance(opens, list) or not flow_def:
        return []
    anim = pc.get("anim", "stroke")
    out: list[dict[str, Any]] = []
    for port in flow_def.get("ports", []):
        part = port.get("part")
        target = part_instance(element, part, ids) if part else None
        if not target or (target, anim) in taken:
            continue
        name = port["name"]
        colors = [pc.get("open", "#2e7d32") if any(name in w.split(">") for w in (ws or [])) else pc.get("closed", "#000000")
                  for ws in opens]
        out.append({"element": target, "position": 1900, "tag": pseudo_tag(drawing_id, element, "pos"), "anim": anim,
                    "params": {"pos": True, "colors": colors}, "source": "symbol", "symbol": element, "port_colors": True})
    return out


LOOK_DEFAULT_OFF = {"visible": True, "blink": False, "spin": False}     # en del uden udseende i tilstanden: som tegnet


def effective_look(type_states: list[dict[str, Any]] | None, state_look: dict[str, Any] | None, state: str | None
                   ) -> dict[tuple[str, str], Any]:
    """Tilstandens udseende for dette symbol: typens, med symbolets afvigelser ovenpå → {(del, animation): værdi}."""
    if not state:
        return {}
    out: dict[tuple[str, str], Any] = {}
    st = next((s for s in (type_states or []) if s.get("name") == state), None)
    for it in (st or {}).get("look", []):
        out[(it["part"], it["anim"])] = it["value"]
    for it in (state_look or {}).get(state, []):
        out[(it["part"], it["anim"])] = it["value"]
    return out


def state_look_bindings(drawing_id: str, element: str, cfg: dict[str, Any], type_def: dict[str, Any] | None,
                        ids: set[str], taken: set[tuple[str, str]]) -> list[dict[str, Any]]:
    """Tilstandenes udseende som bindinger (v6.7.0, design B): for hver del og animation én binding med en værdi pr. position,
    fra typens tilstande med symbolets afvigelser ovenpå. En position uden tilstand (eller uden udseende for delen) viser delen
    som tegnet. Lægges aldrig oven på en animation af samme slags på delen (`taken` — egne animationer vinder)."""
    if cfg.get("op") != "positions":
        return []
    positions = cfg.get("positions", [])
    looks = [effective_look((type_def or {}).get("states"), cfg.get("state_look"), p.get("state")) for p in positions]
    keys = sorted({k for lk in looks for k in lk})
    out: list[dict[str, Any]] = []
    for part, anim in keys:
        target = part_instance(element, part, ids)
        if not target or (target, anim) in taken:
            continue
        vals = [lk.get((part, anim)) for lk in looks]
        if anim in ("fill", "stroke"):
            params: dict[str, Any] = {"pos": True, "colors": vals}
        elif anim == "rotate":
            params = {"pos": True, "angles": vals}
        else:
            params = {"pos": True, "set": [LOOK_DEFAULT_OFF[anim] if v is None else bool(v) for v in vals]}
        out.append({"element": target, "position": 1800, "tag": pseudo_tag(drawing_id, element, "pos"), "anim": anim,
                    "params": params, "source": "symbol", "symbol": element, "state_look": True})
    return out


def signal_tags(cfg: dict[str, Any]) -> list[dict[str, str]]:
    """De PLC-tags symbolets opsætning bruger, med rollen: `cmd` (signalets `tag`, kommandoen), `fb` (tilbagemeldingen) og `fault`
    (fejltilbagemeldingen). `signal` er signalets id (tomt for fejl), `label` den tekst boksen viser som overskrift. Uden dubletter (første
    rolle vinder) og uden interne værdier (`sym:`, `flow:` …). Alle indgår i `config_tags`, dermed i tegningens adgang (scope.visible_tags)."""
    out: list[dict[str, str]] = []
    seen: set[str] = set()

    def add(signal: str, label: str, role: str, name: Any) -> None:
        if (isinstance(name, str) and name and not name.startswith("@") and name not in seen
                and not name.startswith(("sym:", "path:", "flow:", "flowp:", "flowlvl:"))):
            seen.add(name)
            out.append({"signal": signal, "label": label, "role": role, "tag": name})

    for s in cfg.get("signals", []):
        sid = str(s.get("id") or "")
        add(sid, sid, "cmd", s.get("tag"))
        add(sid, sid, "fb", s.get("fb"))
    add("", "", "fault", cfg.get("fault"))
    return out


def mode_info(cfg: dict[str, Any]) -> dict[str, Any] | None:
    """NY-7: symbolets driftsart-signal → {signal, read (tagget der aflæses: tilbagemelding, ellers kommando), write (kommando-tagget),
    auto_high (1 = auto)}. None = symbolet har ingen driftsart (eller signalet findes ikke). Valideringen kræver et kommando-tag på
    driftsart-signalet, så `write` er altid sat; en opsætning uden (manipuleret) giver ingen driftsart i stedet for et skift, der ikke kan udføres."""
    sid = cfg.get("mode_signal")
    if not sid or cfg.get("op") != "positions" or cfg.get("passive"):
        return None
    sig = next((s for s in cfg.get("signals", []) if s.get("id") == sid), None)
    if sig is None:
        return None
    write = str(sig.get("tag") or "")
    read = str(sig.get("fb") or write)
    if not write or not read:
        return None
    return {"signal": str(sid), "read": read, "write": write, "auto_high": cfg.get("mode_auto_high", True) is not False}


def mode_of(info: dict[str, Any], value: Any, quality: str, age_s: float | None = None, max_age_s: float | None = None) -> str:
    """'auto', 'manual' eller 'unknown' (ingen frisk værdi). Til/fra: sandt = auto, hvis `auto_high`. Er `age_s` og `max_age_s`
    givet, er en værdi ældre end `max_age_s` (eller uden tidspunkt) heller ikke frisk — et tag der ikke længere polles, må ikke
    blive stående som "manuel"."""
    if quality != "good" or value is None:
        return "unknown"
    if max_age_s is not None and (age_s is None or age_s > max_age_s):
        return "unknown"
    return "auto" if bool(value) == info["auto_high"] else "manual"


def needs_pin_mode(cfg: dict[str, Any], shown: int | None) -> bool:
    """NY-7: skift af driftsart kræver koden, når symbolet har "kode for at forlade" og den VISTE position er låst — samme regel som
    når positionen forlades. Er den viste position ukendt, kræves koden, hvis nogen position er låst (fail-closed). Driftsarten og fejl/låst-tagget blokerer aldrig skiftet; koden er den eneste ekstra betingelse."""
    lock = cfg.get("lock") or {}
    locked = lock.get("positions") or []
    if not lock.get("leave"):
        return False
    if shown is None:   # fail-closed: kendes den viste position ikke (komm.fejl, mellemstilling), kan den være en låst — koden kræves
        return any(bool(x) for x in locked)
    return 0 <= shown < len(locked) and bool(locked[shown])


def symbol_view(drawing_id: str, element: str, cfg: dict[str, Any], has_pin: bool) -> dict[str, Any]:
    """Det Overview behøver om et konfigureret symbol (afsnit 6) — aldrig koden, kun om den er sat."""
    view = {"op": cfg.get("op"), "labels": [p["label"] for p in cfg.get("positions", [])],
            "display": cfg.get("display"), "confirm": bool(cfg.get("confirm", True)),
            "lock_positions": (cfg.get("lock") or {}).get("positions") or [],
            "lock_leave": bool((cfg.get("lock") or {}).get("leave")), "has_pin": has_pin,
            "fault": cfg.get("fault") or "", "pulse_ms": cfg.get("pulse_ms"),
            "click": cfg.get("click") if cfg.get("op") == "positions" and cfg.get("click") == "step" else "dialog",
            "passive": bool(cfg.get("passive")), "badge": cfg.get("badge", True) is not False}
    view["signal_tags"] = signal_tags(cfg)
    if (mode := mode_info(cfg)) is not None:
        view["mode"] = {"signal": mode["signal"], "tag": mode["read"], "auto_high": mode["auto_high"]}
    if cfg.get("op") == "positions":
        view["pseudo"] = {k: pseudo_tag(drawing_id, element, k) for k in PSEUDO_KINDS}
    if cfg.get("op") in ("pulse", "entry") and cfg.get("signals"):
        view["tag"] = cfg["signals"][0].get("tag")
    if cfg.get("chart"):
        view["chart"] = cfg["chart"]
    return view


class _TagInfo:
    """Det valideringen behøver om et tag."""

    def __init__(self, row: dict[str, Any]):
        self.row = row
        self.name = row["name"]
        try:
            self.source = parse_source(row["source"])
        except TagSourceError:
            self.source = None
        src = self.source
        self.is_bool = bool(src and (src.kind in ("coil", "di") or src.datatype == "bool"))
        # ST-variabler kendes først fra live-værdien — så kan typen ikke afgøres her
        self.known = bool(src and src.kind not in ("logic", "global"))
        self.writable = bool(row["writable"]) and bool(src and src.kind in ("hr", "coil", "logic", "global"))

    def range(self) -> tuple[float, float] | None:
        """Tilladt område i tekniske enheder: tagets min/max hvis sat, ellers datatypens område (skaleret)."""
        lo, hi = self.row.get("min"), self.row.get("max")
        if lo is not None and hi is not None:
            return float(lo), float(hi)
        if not self.source or self.source.datatype not in INT_RANGES:
            return None
        rlo, rhi = INT_RANGES[self.source.datatype]
        scale, off = float(self.row["scale"]), float(self.row["offset"])
        a, b = rlo * scale + off, rhi * scale + off
        lo2, hi2 = (min(a, b), max(a, b))
        return (float(lo) if lo is not None else lo2, float(hi) if hi is not None else hi2)

    def range_text(self) -> str:
        r = self.range()
        return f"{_fmt(r[0])}–{_fmt(r[1])}" if r else "tagets område"

    def exact(self, value: float) -> str | None:
        """None hvis værdien kan skrives præcist til tagget; ellers en dansk forklaring."""
        r = self.range()
        if r and not r[0] <= value <= r[1]:
            return f"{_fmt(value)} er uden for {self.range_text()} for {self.name}"
        if self.source is None:
            return None
        try:
            _, actual = to_raw(value, self.source, float(self.row["scale"]), float(self.row["offset"]))
        except ServiceError as exc:
            return exc.message
        if not math.isclose(float(actual), value, rel_tol=1e-9, abs_tol=1e-9):
            return f"{_fmt(value)} kan ikke skrives præcist til {self.name} (bliver {_fmt(float(actual))})"
        return None


# ------------------------------------------------------------------ validering (prototypens `validate`)

class Result:
    def __init__(self) -> None:
        self.steps: dict[str, list[str]] = {"2": [], "3": [], "4": [], "5": []}
        self.warnings: list[str] = []

    def err(self, step: str, msg: str) -> None:
        self.steps[step].append(msg)

    @property
    def count(self) -> int:
        return sum(len(v) for v in self.steps.values())

    def first(self) -> str:
        for step, msgs in self.steps.items():
            if msgs:
                return f"Trin {step}: {msgs[0]}"
        return ""


def _logic_cycle(element: str, own: list[dict[str, Any]], others: dict[str, dict[str, Any]]) -> str | None:
    """Find en løkke mellem logikblokke på tværs af symboler (A bruger B der bruger A). → 'symbol:blok' eller None."""
    graph: dict[tuple[str, str], list[tuple[str, str]]] = {}
    for el, blocks in {**{e: c.get("logic", []) for e, c in others.items()}, element: own}.items():
        for b in blocks:
            graph[(el, b["id"])] = [split_logic_ref(i["src"], el) for i in b.get("inputs", []) if i.get("src", "").startswith("@")]
    state: dict[tuple[str, str], int] = {}

    def visit(node: tuple[str, str]) -> tuple[str, str] | None:
        if state.get(node) == 2:
            return None
        if state.get(node) == 1:
            return node
        state[node] = 1
        for nxt in graph.get(node, []):
            if nxt in graph and (hit := visit(nxt)) is not None:
                return hit
        state[node] = 2
        return None

    for node in graph:
        if (hit := visit(node)) is not None:
            return f"{hit[0]}:{hit[1]}" if hit[0] != element else hit[1]
    return None


def map_config(cfg: dict[str, Any], source: dict[str, Any], target: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Oversæt en opsætning fra ét symbol til et andet ("kopiér opsætning til flere"). Animationer på "hele symbolet" følger
    med; en animation på en del oversættes til målets del med samme biblioteksnavn (data-hv-pid) — findes den ikke, springes
    animationen over. Nøglelåsen følger ikke med (koden er pr. symbol). → (ny opsætning, noter til brugeren)."""
    import copy
    out = copy.deepcopy(cfg)
    notes: list[str] = []
    by_pid = {p.get("pid"): pid for pid, p in (target.get("parts") or {}).items() if p.get("pid")}
    kept = []
    for i, a in enumerate(out.get("anims", [])):
        part = a.get("part", "all")
        if part == "all":
            kept.append(a)
            continue
        pid = ((source.get("parts") or {}).get(part) or {}).get("pid")
        mapped = by_pid.get(pid) if pid else None
        if mapped is None:
            notes.append(f"Animation {i + 1} ({ANIM_LABEL.get(a.get('type'), a.get('type'))} på '{pid or part}') findes ikke i dette symbol — sprunget over.")
            continue
        kept.append({**a, "part": mapped})
    out["anims"] = kept
    lock = out.get("lock") or {}
    if any(lock.get("positions") or []):
        out["lock"] = {"positions": [False] * len(lock.get("positions") or []), "leave": False}
        notes.append("Nøglelåsen er ikke kopieret — koden er pr. symbol; sæt den i guiden, hvis den skal bruges her.")
    return out, notes


def _scaling(row: dict[str, Any]) -> tuple[float, float]:
    return (float(row.get("scale") if row.get("scale") is not None else 1.0),
            float(row.get("offset") if row.get("offset") is not None else 0.0))


def validate_config(raw: Any, element: dict[str, Any], tags: dict[str, dict[str, Any]],
                    has_pin: bool, element_id: str = "",
                    others: dict[str, dict[str, Any]] | None = None) -> tuple[dict[str, Any], Result]:
    """Valider og normalisér en konfiguration mod symbolets geometri (`describe_element`) og tags.
    → (normaliseret config, Result). Skemafejl (forkerte felter/typer) kaster ServiceError 400 straks."""
    try:
        cfg = SymbolConfig.model_validate(raw)
    except ValidationError as exc:
        details = "; ".join(f"{'.'.join(str(p) for p in e['loc']) or 'config'}: {e['msg']}" for e in exc.errors())
        raise ServiceError(400, f"Ugyldig symbol-konfiguration — {details}") from None
    res = Result()
    others = others or {}   # de andre symbolers konfigurationer på tegningen (til henvisninger mellem logikblokke)
    other_blocks = {el: {b["id"] for b in c.get("logic", [])} for el, c in others.items()}
    info = {n: _TagInfo(t) for n, t in tags.items()}
    cfg.type = element["type"]
    if len(cfg.anims) > MAX_ANIMS:
        raise ServiceError(400, f"Ugyldig symbol-konfiguration — anims: højst {MAX_ANIMS} animationer")
    n = len(cfg.positions)
    P = cfg.op == "positions"

    def tag_of(name: str) -> _TagInfo | None:
        return info.get(name)

    # -- betjeningsform
    if P:
        if not 2 <= n <= MAX_POSITIONS:
            res.err("3", f"Et symbol med positioner skal have 2–{MAX_POSITIONS} positioner.")
    else:
        cfg.positions, cfg.planes = [], []
        cfg.lock = Lock()
        cfg.click = "dialog"   # venstre/højre-betjening giver kun mening for positioner
        cfg.passive = False
        n = 0
    if cfg.passive:   # kun visning: ingen betjening, ingen kommando — PLC'ens position er det eneste der vises
        cfg.display, cfg.click, cfg.confirm, cfg.fault, cfg.alarm = "remote", "dialog", False, "", ""
        cfg.lock = Lock()
        for s in cfg.signals:
            s.tag, s.write, s.rest = "", "set", None
    if cfg.op == "view":
        cfg.signals = []
    if cfg.mode_signal and not (P and not cfg.passive):   # NY-7: driftsart kun for et betjent symbol med positioner
        res.warnings.append("Driftsart bruges kun på et symbol med positioner, der kan betjenes — den er fjernet.")
        cfg.mode_signal = ""
    if cfg.op in ("pulse", "entry"):
        if len(cfg.signals) != 1:
            res.err("2", "Vælg præcis ét signal.")
        s = cfg.signals[0] if cfg.signals else None
        t = tag_of(s.tag) if s and s.tag else None
        if s and not s.tag:
            res.err("2", f"{s.id}: vælg et kommando-tag.")
        elif s and t is None:
            res.err("2", f"{s.id}: tagget '{s.tag}' findes ikke.")
        elif t is not None:
            if not t.writable:
                res.err("2", f"{s.id}: {t.name} er ikke skrivbart.")
            if cfg.op == "pulse" and t.known and not t.is_bool:
                res.err("2", "En trykknap kræver et til/fra-tag.")
            if cfg.op == "entry" and t.known and t.is_bool:
                res.err("2", "Et setpunkt kræver et tal-tag (register).")
        if s:
            s.fb, s.write, s.rest = "", "set", None
        if cfg.op == "pulse" and not 100 <= cfg.pulse_ms <= 10_000:
            res.err("5", "Pulslængde skal være 100–10000 ms.")

    # -- signaler (trin 2)
    ids = [s.id for s in cfg.signals]
    for s in cfg.signals:
        s.virtual = False
    for a in cfg.anims:
        a.auto = False
    if P:
        if not cfg.signals:
            res.err("2", "Tilføj mindst ét signal.")
        seen_tag: dict[str, str] = {}
        for s in cfg.signals:
            if not _SIG_ID.match(s.id):
                res.err("2", f"Signal-id '{s.id}' må kun bestå af bogstaver, tal og _ (højst 10).")
            if ids.count(s.id) > 1:
                res.err("2", f"To signaler har id'et {s.id}.")
            if cfg.passive:   # intet kommando-tag: tilbagemeldingen er det eneste der læses
                if not s.fb:
                    res.err("2", f"{s.id}: vælg en tilbagemelding — passiv visning finder positionen ud fra den.")
                elif tag_of(s.fb) is None:
                    res.err("2", f"{s.id}: tilbagemeldingen '{s.fb}' findes ikke.")
                elif s.fb in seen_tag:
                    res.err("2", f"{s.id} og {seen_tag[s.fb]} bruger samme tilbagemelding {s.fb}.")
                else:
                    seen_tag[s.fb] = s.id
                if not any(p.signal == s.id for p in cfg.planes):
                    res.warnings.append(f"{s.id} ({s.fb}) bruges ikke af nogen kontaktplan.")
                continue
            if not s.tag:
                res.err("2", f"{s.id}: vælg et kommando-tag.")
                continue
            t = tag_of(s.tag)
            if t is None:
                res.err("2", f"{s.id}: tagget '{s.tag}' findes ikke.")
                continue
            if not t.writable:
                res.err("2", f"{s.id}: {t.name} er ikke skrivbart.")
            if t.source is not None and t.source.datatype == "real":
                res.err("2", f"{s.id}: {t.name} er et kommatal (real) — brug et til/fra-tag eller et heltals-register.")
            if s.tag in seen_tag:
                res.err("2", f"{s.id} og {seen_tag[s.tag]} bruger samme tag {s.tag}.")
            else:
                seen_tag[s.tag] = s.id
            if s.fb and s.fb == s.tag:
                res.warnings.append(f"{s.id}: tilbagemeldingen er det samme tag som kommandoen ({s.tag}) — PLC'ens position "
                                    "viser så kun det, der sidst er skrevet, og kontrollerer ikke anlægget.")
            elif s.fb:
                fb = tag_of(s.fb)
                if fb is None:
                    res.err("2", f"{s.id}: tilbagemeldingen '{s.fb}' findes ikke.")
                elif fb.known and t.known and fb.is_bool != t.is_bool:
                    res.err("2", f"{s.id}: tilbagemeldingen har en anden type end kommandoen.")
                elif not fb.known:
                    # ST-variablens type kendes først live (guiden tjekker den i trin 6)
                    res.warnings.append(f"{s.id}: tilbagemeldingen {fb.name} er en ST-variabel — kontrollér i trin 6, at den giver "
                                        + ("Til/Fra (0/1)." if t.is_bool else "de samme tal, som kontaktplanen skriver."))
                elif not fb.is_bool and _scaling(fb.row) != _scaling(t.row):
                    res.warnings.append(f"{s.id}: tilbagemeldingen {fb.name} er skaleret anderledes end kommandoen {t.name} — "
                                        "den skal give præcis værdierne i kontaktplanen, ellers kan positionen ikke findes.")
                elif not fb.is_bool:
                    res.warnings.append(f"{s.id}: tilbagemeldingen {fb.name} er et register — det skal give præcis værdierne i "
                                        "kontaktplanen (et statusord med flere bit gør positionen ukendt).")
            if t.is_bool:
                s.write, s.rest = "set", None   # til/fra-signaler sættes altid
            if not any(p.signal == s.id for p in cfg.planes) and s.id != cfg.mode_signal:
                res.warnings.append(f"{s.id} ({s.tag}) bruges ikke af nogen kontaktplan.")
    if cfg.mode_signal:   # NY-7: driftsart-signalet (kun positioner, ikke passiv — se ovenfor)
        ms = next((s for s in cfg.signals if s.id == cfg.mode_signal), None)
        if ms is None:
            res.err("2", f"Driftsart: signalet '{cfg.mode_signal}' findes ikke.")
        else:
            if any(p.signal == ms.id for p in cfg.planes):
                res.err("3", f"Driftsart: {ms.id} må ikke indgå i en kontaktplan — driftsarten skiftes for sig, ikke som en position.")
            ms.write, ms.rest = "set", None
            for what, name in (("kommandoen", ms.tag), ("tilbagemeldingen", ms.fb)):
                mt = tag_of(name) if name else None
                if mt is not None and mt.known and not mt.is_bool:
                    res.err("2", f"Driftsart: {what} {mt.name} skal være et til/fra-tag (1 = {'auto' if cfg.mode_auto_high else 'manuel'}).")
                elif mt is not None and not mt.known:
                    # ST-variablens type kendes først live (som for andre tilbagemeldinger)
                    res.warnings.append(f"Driftsart: {what} {mt.name} er en ST-variabel — kontrollér, at den giver Til/Fra (0/1).")
            if cfg.display != "remote":
                # I auto flytter PLC'en selv udstyret: med "Valgt position" ville hver af PLC'ens egne skift give en afvigelsesalarm
                res.err("4", "Driftsart kræver, at Vis er \"PLC'ens position\" (med tilbagemelding på signalerne i kontaktplanerne, trin 2) "
                             "— i auto flytter PLC'en selv udstyret, og \"Valgt position\" ville give falske afvigelser.")
    if cfg.op == "positions" and feedback_coverage(cfg) == "mixed":
        res.err("2", "Enten skal alle signaler i kontaktplanerne have en tilbagemelding, eller ingen af dem — ellers er "
                     "PLC'ens position kun delvis kontrolleret.")
    if cfg.fault:
        ft = tag_of(cfg.fault)
        if ft is None:
            res.err("2", f"Fejl/låst-tagget '{cfg.fault}' findes ikke.")
        elif ft.known and not ft.is_bool:
            res.err("2", "Fejl/låst-tagget skal være et til/fra-tag.")

    # -- positioner og kontaktplaner (trin 3)
    labels = [p.label for p in cfg.positions]
    if P:
        if any(not lb for lb in labels):
            res.err("3", "Alle positioner skal have et navn.")
        if len(set(labels)) != len(labels):
            res.err("3", "To positioner har samme navn.")
        if not cfg.planes:
            res.err("3", "Opret mindst én kontaktplan.")
        sigs = {s.id: s for s in cfg.signals}
        for i, p in enumerate(cfg.planes):
            nm = f"Plan {i + 1}"
            s = sigs.get(p.signal)
            if s is None:
                res.err("3", f"{nm}: vælg hvilket signal planet styrer.")
                continue
            first = next(k for k, q in enumerate(cfg.planes) if q.signal == p.signal)
            if first != i:
                res.err("3", f"{nm}: {s.id} styres allerede af plan {first + 1} — ét signal pr. plan.")
            if len(p.values) != n:
                res.err("3", f"{nm}: skal have én celle pr. position ({n}).")
                continue
            t = tag_of(s.fb if cfg.passive else s.tag)
            for j, v in enumerate(p.values):
                if not _is_set(v) or t is None:
                    continue
                where = f"{nm}, {labels[j] or j + 1}"
                if t.is_bool:
                    if v not in (0, 1):
                        res.err("3", f"{where}: et til/fra-signal er Til (1), Fra (0) eller røres ikke.")
                elif cfg.passive:
                    continue   # læses kun: tilbagemeldingen sammenlignes med cellen, intet skal kunne skrives præcist
                elif not float(v).is_integer():
                    res.err("3", f'{where}: "{_fmt(v)}" er ikke et heltal.')
                elif (why := t.exact(float(v))) is not None:
                    res.err("3", f"{where}: {why}.")
            skip = [f'"{labels[j]}"' for j, v in enumerate(p.values) if not _is_set(v) and j < n]
            if skip:
                res.warnings.append(f"{nm} røres ikke i {', '.join(skip)} — {s.id} beholder værdien fra forrige position.")
        readable = [p for p in cfg.planes if p.signal in sigs and sigs[p.signal].write != "pulse" and len(p.values) == n]
        cols = [tuple(p.values[j] for p in readable) for j in range(n)]
        for j, col in enumerate(cols):
            k = cols.index(col)
            if k != j:
                res.err("3", f'"{labels[k]}" og "{labels[j]}" har ens kontaktmønster og kan ikke skelnes.')
        # puls med hvileværdi (felterne står i trin 2)
        for s in cfg.signals:
            if s.write != "pulse":
                continue
            vals = [v for p in cfg.planes if p.signal == s.id for v in p.values if _is_set(v)]
            if not 100 <= s.ms <= 10_000:
                res.err("2", f"{s.id}: pulslængde skal være 100–10000 ms.")
            if s.rest is None:
                res.err("2", f"{s.id}: hvileværdien skal sættes.")
            elif not float(s.rest).is_integer():
                res.err("2", f"{s.id}: hvileværdien skal være et heltal.")
            elif s.rest in vals:
                res.err("2", f"{s.id}: hvileværdien {_fmt(s.rest)} er også en positions værdi.")
            elif (t := tag_of(s.tag)) is not None and (why := t.exact(float(s.rest))) is not None:
                res.err("2", f"{s.id}: hvileværdien — {why}.")
        if cfg.planes and not readable:
            res.err("3", "Mindst ét plan skal styre et signal der sættes (ikke puls), ellers kan positionen ikke aflæses.")

    # -- logikblokke (trin 4)
    block_ids: list[str] = []
    for b in cfg.logic:
        nm = f"Logik {b.id}"
        if not _LOGIC_ID.match(b.id):
            res.err("4", f"Blok-id '{b.id}' skal være som L1, L2 …")
        elif b.id in block_ids:
            res.err("4", f"To logikblokke har id'et {b.id}.")
        if not b.inputs:
            res.err("4", f"{nm}: tilføj mindst én indgang.")
        for k, inp in enumerate(b.inputs):
            w = f"{nm}, indgang {k + 1}"
            if not inp.src:
                res.err("4", f"{w}: vælg et tag eller en tidligere blok.")
                continue
            if inp.src.startswith("@"):
                owner, bid = split_logic_ref(inp.src, element_id)
                if not inp.src[1:].count(":"):
                    if bid not in block_ids:
                        res.err("4", f"{w}: '{bid}' er ikke en tidligere blok (en blok kan kun bruge blokke over sig).")
                elif owner == element_id:
                    res.err("4", f"{w}: brug @{bid} til symbolets egne blokke.")
                elif bid not in other_blocks.get(owner, set()):
                    res.err("4", f"{w}: symbolet '{owner}' har ikke blokken '{bid}'.")
                inp.cmp, inp.value = "", None
                continue
            t = tag_of(inp.src)
            if t is None:
                res.err("4", f"{w}: tagget '{inp.src}' findes ikke.")
            elif inp.cmp:
                if inp.value is None:
                    res.err("4", f"{w}: angiv grænseværdien.")
                if t.known and t.is_bool:
                    res.err("4", f"{w}: {t.name} er et til/fra-tag — en sammenligning kræver et tal-tag.")
            else:
                inp.value = None
                if t.known and not t.is_bool:
                    res.err("4", f"{w}: {t.name} er et tal-tag — vælg ≥, ≤ eller = og en grænseværdi.")
        block_ids.append(b.id)
    if cycle := _logic_cycle(element_id, [b.model_dump() for b in cfg.logic], others):
        res.err("4", f"Logikblokkene danner en løkke (via {cycle}) — en blok kan ikke afhænge af sig selv.")
    own_refs = [i.src for b in cfg.logic for i in b.inputs] + [a.src for a in cfg.anims] + \
               [str((a.params or {}).get("dir_tag") or "") for a in cfg.anims]
    used_blocks = {split_logic_ref(s, element_id)[1] for s in own_refs
                   if is_logic_ref(s) and split_logic_ref(s, element_id)[0] == element_id} | \
                  {split_logic_ref(s)[1] for c in others.values() for s in cfg_refs(c)
                   if ":" in s and split_logic_ref(s)[0] == element_id}
    for b in cfg.logic:
        if b.id not in used_blocks:
            res.warnings.append(f"Logik {b.id}{f' ({b.name})' if b.name else ''} bruges ikke af nogen animation eller blok.")

    # -- flow (v6.1.0, trin 4): pumpe, kapacitet, rate/restriktion (tag eller fast værdi) og åbne veje pr. position
    if cfg.flow is not None:
        if cfg.flow.measured.src and (cfg.flow.measured.src.startswith("@") or tag_of(cfg.flow.measured.src) is None):
            res.err("4", f"Målt flow: tagget '{cfg.flow.measured.src}' findes ikke.")
        if cfg.flow.port_colors is not None and (cfg.op != "positions" or cfg.flow.open is None):
            res.warnings.append("Portfarverne bruges kun på et symbol med positioner og åbne veje pr. position.")
        for label, fs in (("Flow-rate", cfg.flow.rate), ("Restriktion", cfg.flow.restrict)):
            if not fs.src:
                continue
            if fs.src == RATE_POS and label == "Flow-rate":
                if cfg.op != "positions" or not cfg.positions:
                    res.err("4", "Flow-rate: \"følger pumpens position\" kræver, at symbolet har positioner (fx Fra og Til).")
                continue
            if fs.src.startswith(VAL):
                v = parse_val_ref(fs.src)
                if v is None or not 0 <= v <= fs.max:
                    res.err("4", f"{label}: den faste værdi skal være et tal mellem 0 og {_fmt(fs.max)}.")
            elif fs.src.startswith("@"):
                res.err("4", f"{label}: vælg et tag eller en fast værdi.")
            elif tag_of(fs.src) is None:
                res.err("4", f"{label}: tagget '{fs.src}' findes ikke.")
        if cfg.flow.open is not None:
            if not P:
                cfg.flow.open = None
            else:
                opens = [list(dict.fromkeys(x.strip() for x in ws)) for ws in cfg.flow.open]
                opens = (opens + [[] for _ in range(n)])[:n]
                for j, ws in enumerate(opens):
                    if bad := [w for w in ws if not _WAY.match(w)]:
                        res.err("4", f"Flow: vejen '{bad[0]}' i position {j + 1} er ugyldig (fx AB>A).")
                cfg.flow.open = opens
        if not cfg.flow.pump:
            cfg.flow.rate = FlowSource()

    # -- visning (trin 4)
    if not 1 <= cfg.validate_s <= 120:
        res.err("4", "Valideringstid skal være 1–120 s.")
    if cfg.op == "positions" and cfg.display == "remote" and not has_feedback(cfg):
        res.err("4", "Vis \"PLC'ens position\" kræver en tilbagemelding på alle signaler i kontaktplanerne (trin 2) "
                     "— tilføj dem, eller vælg \"Valgt position\".")
    parts = element["parts"]
    for i, a in enumerate(cfg.anims):
        nm = f"Animation {i + 1}"
        target = element if a.part == "all" else parts.get(a.part)
        if target is None:
            res.err("4", f"{nm}: delen '{a.part}' findes ikke i symbolet.")
            continue
        if a.type == "level" and target["tag"] != "rect":
            res.err("4", f"{nm}: Niveau kræver en rektangel-del (<rect>), ikke <{target['tag']}>.")
        if a.type == "segments" and (a.part != "all" or not str(element.get("type", "")).startswith("segdisplay")):
            res.err("4", f"{nm}: Segmenter hører til et segment-display (vælg \"Hele symbolet\" som del).")
        if a.type == "text" and target["tag"] not in ("text", "tspan"):
            res.err("4", f"{nm}: Værdi kræver en tekst-del (<text>), ikke <{target['tag']}>.")
        if a.when and a.type not in WHEN_TYPES:
            res.err("4", f"{nm}: {ANIM_LABEL[a.type]} kan ikke være aktiv/passiv — den følger et tal hele tiden.")
        if a.type == "flow" and not target["line"]:
            res.err("4", f"{nm}: Løbelys kræver streger eller et rør i delen.")
        if not a.src:
            res.err("4", f"{nm}: vælg hvad der styrer den.")
            continue
        pos_src = a.src == POS
        on_src = a.src == ON
        val_src = a.src.startswith(VAL)
        if val_src:
            if parse_val_ref(a.src) is None:
                res.err("4", f"{nm}: ugyldig fast værdi '{a.src[len(VAL):]}' — angiv et tal.")
                continue
            if a.type not in VAL_TYPES:
                res.err("4", f"{nm}: {ANIM_LABEL[a.type]} kan ikke styres af en fast værdi — vælg et tag (eller \"Altid til\").")
                continue
        logic_src = is_logic_ref(a.src)
        alarm_src = a.src.startswith(ALARM_REF)
        if alarm_src:
            ref = parse_alarm_ref(a.src)
            if ref is None:
                res.err("4", f"{nm}: ugyldig alarmkilde — vælg 'aktiv' eller 'ukvitteret' og et tag.")
                continue
            if a.type in NUMERIC_ONLY or a.type == "text":
                res.err("4", f"{nm}: {ANIM_LABEL[a.type]} kan ikke styres af en alarm — vælg et tal-tag.")
                continue
            row = tags.get(ref[1])
            if row is None:
                res.err("4", f"{nm}: tagget '{ref[1]}' findes ikke.")
                continue
            if row.get("alarm_on") is None and all(row.get(f"alarm_{k}") is None for k in ("hh", "h", "l", "ll")):
                res.warnings.append(f"Trin 4: {nm}: tagget '{ref[1]}' har ingen alarm endnu — opsæt den i trin 6.")
        flow_src = a.src == FLOW or a.src.startswith(FLOW_OF)
        if a.src.startswith(FLOW_OF) and parse_flow_of(a.src) is None:
            res.err("4", f"{nm}: vælg det element, hvis flow animationen skal følge.")
            continue
        level_src = a.src == LEVEL
        if level_src and (cfg.flow is None or not cfg.flow.measured.src):
            res.err("4", f"{nm}: \"symbolets flow-niveau\" kræver et målt flow med lavt og højt flow (Flow › Målt flow nedenfor).")
            continue
        if on_src and (a.type in NUMERIC_ONLY or a.type == "text"):
            res.err("4", f"{nm}: {ANIM_LABEL[a.type]} kan ikke styres af \"Altid til\" — vælg et tal-tag.")
            continue
        if pos_src and not P:
            res.err("4", f"{nm}: symbolet har ingen positioner.")
            continue
        if logic_src:
            owner, bid = split_logic_ref(a.src, element_id)
            if (owner == element_id and ":" not in a.src and bid not in block_ids) or \
                    (":" in a.src and (owner == element_id or bid not in other_blocks.get(owner, set()))):
                res.err("4", f"{nm}: logikblokken '{a.src[1:]}' findes ikke.")
                continue
            if a.type in NUMERIC_ONLY:
                res.err("4", f"{nm}: {ANIM_LABEL[a.type]} kan ikke styres af en logikblok — vælg et tal-tag.")
                continue
        elif flow_src or level_src:
            pass   # den beregnede mængde (l/min) eller flow-niveauet (0–1): som et tal-tag
        elif not pos_src and not on_src and not alarm_src and not val_src:
            t = tag_of(a.src)
            if t is None:
                res.err("4", f"{nm}: tagget '{a.src}' findes ikke.")
                continue
            # Et coil/til-fra-tag kan også styre Niveau/Gennemsigtighed/Størrelse: Fra = 0, Til = 100 (se fraction i animate.ts)
        elif val_src:
            pass   # fast værdi: intet tag at slå op
        elif a.type in NUMERIC_ONLY:
            res.err("4", f"{nm}: {ANIM_LABEL[a.type]} kan ikke styres af positionen — vælg et tal-tag.")
            continue
        try:
            params = ANIM_PARAMS[a.type].model_validate(a.params).model_dump()
        except ValidationError as exc:
            res.err("4", f"{nm}: " + "; ".join(f"{'.'.join(str(p) for p in e['loc']) or a.type}: {e['msg']}"
                                               for e in exc.errors()))
            continue
        fields = POS_FIELDS.get(a.type, ())
        # "Pr. værdi": kun for et almindeligt tag og animationer med en værdi pr. position (ikke Værdi-teksten)
        by_value = bool(a.by_value) and not pos_src and not a.src.startswith("@") and bool(fields)
        if by_value and not P:
            res.err("4", f"{nm}: \"pr. værdi\" kræver, at symbolet har positioner (vælg Positioner i trin 1).")
            continue
        a.by_value = by_value
        if not by_value:
            a.pos_values = None
        elif a.pos_values is not None:
            pv = a.pos_values
            if len(pv) != n:
                res.err("4", f"{nm}: angiv en fra-værdi pr. position ({n}).")
                continue
            if any(v != v or abs(v) == float("inf") for v in pv) or any(b <= a_ for a_, b in zip(pv, pv[1:])):
                res.err("4", f"{nm}: positionernes fra-værdier skal være tal i stigende rækkefølge (fx 0, 1, 2).")
                continue
        if pos_src or by_value:
            for f in fields:
                if params.get(f) is None or len(params[f]) != n:
                    res.err("4", f"{nm}: angiv en værdi pr. position ({f}).")
        else:
            for f in fields:
                params[f] = None   # pr.-position-værdier giver kun mening med kilden "position"
        if a.type == "flow":
            if params["base"].lower() == params["light"].lower():
                res.err("4", f"{nm}: løbelysets to farver skal være forskellige.")
            if params["dir_tag"]:
                dt = params["dir_tag"]
                if dt == a.src:
                    res.err("4", f"{nm}: retnings-tagget skal være et andet tag end det der styrer start/stop.")
                elif is_logic_ref(dt):
                    owner, bid = split_logic_ref(dt, element_id)
                    local = ":" not in dt
                    if (local and bid not in block_ids) or (not local and (owner == element_id or bid not in other_blocks.get(owner, set()))):
                        res.err("4", f"{nm}: retningens logikblok '{dt[1:]}' findes ikke.")
                elif tag_of(dt) is None:
                    res.err("4", f"{nm}: retnings-tagget '{params['dir_tag']}' findes ikke.")
        a.params = params
        if a.only is not None:
            if not P or a.by_value or pos_src:   # "gælder i" læser symbolets egen position — ryddes ved "pr. værdi" (v1.13.1) og når kilden er positionen (v2.11.1)
                a.only = None
            elif len(a.only) != n:
                res.err("4", f"{nm}: 'gælder i positionerne' skal have én afkrydsning pr. position.")
            elif not any(a.only):
                res.warnings.append(f"{nm} gælder ikke i nogen position.")
            elif all(a.only):
                a.only = None    # gælder i alle = ingen begrænsning
    # -- trendgraf (v0.91.0)
    if cfg.chart is not None:
        if not cfg.chart.tags:
            res.err("4", "Graf: vælg mindst ét tag.")
        for t in cfg.chart.tags:
            ti = tag_of(t)
            if ti is None:
                res.err("4", f"Graf: tagget '{t}' findes ikke.")
            elif not ti.row.get("trend"):
                res.warnings.append(f"Graf: tagget '{t}' gemmer ikke historik — slå det til i trin 6, ellers er grafen tom.")
        if cfg.chart.y_min is not None and cfg.chart.y_max is not None and not cfg.chart.y_min < cfg.chart.y_max:
            res.err("4", "Graf: Y-aksens min skal være mindre end max.")
    if cfg.op == "view" and not cfg.anims and not cfg.logic and cfg.chart is None and cfg.flow is None:
        # (v6.3.0: et symbol med en rolle i flowberegningen — pumpe, restriktion, flowmåler — må stå uden animation)
        res.err("4", "Et visningssymbol skal have mindst én animation, en logikblok eller en flow-opsætning.")

    # -- nøglelås (trin 5)
    if P:
        if len(cfg.lock.positions) != n:
            cfg.lock.positions = (cfg.lock.positions + [False] * n)[:n]
        if any(cfg.lock.positions) and not has_pin:
            res.err("5", "Koden til nøglelåsen skal være præcis 4 cifre.")
        if cfg.lock.positions and all(cfg.lock.positions):
            res.warnings.append("Alle positioner er låst — operatøren skal bruge koden til ethvert skift.")
    return cfg.model_dump(), res


# ------------------------------------------------------------------ service

class SymbolService:
    def __init__(self, db: Database, drawings: Any):
        self.db = db
        self.drawings = drawings
        # Kaldes efter gem/slet (fx så runtime genberegner position og pseudo-tags)
        self.on_change: Callable[[str, str], None] | None = None

    def migration_report(self) -> dict[str, Any] | None:
        """Rapporten fra opgraderingen v5.1.0 (None = ingen rapport eller ryddet)."""
        from .migrations import v51_symbols
        return v51_symbols.report(self.db)

    def clear_migration_report(self) -> None:
        from .migrations import v51_symbols
        v51_symbols.clear_report(self.db)

    def info(self, drawing_id: str, element: str, svg: str | None = None) -> dict[str, Any] | None:
        """Symbolets form (type, dele)."""
        return describe_element(self.drawings.svg(drawing_id) if svg is None else svg, element)

    def _element(self, drawing_id: str, element: str) -> dict[str, Any]:
        self.drawings._require(drawing_id)
        info = self.info(drawing_id, element)
        if info is None:
            raise ServiceError(404, f"Elementet '{element}' findes ikke i den aktive version af tegningen")
        return info

    def _tags(self) -> dict[str, dict[str, Any]]:
        return {t["name"]: t for t in self.db.list_tags()}

    def get(self, drawing_id: str, element: str) -> dict[str, Any]:
        """Konfigurationen for et symbol — aldrig PIN eller hash (CLAUDE.md regel 6), kun om en kode er sat."""
        self.drawings._require(drawing_id)
        row = self.db.get_symbol_config(drawing_id, element)
        info = self.info(drawing_id, element)
        warnings: list[str] = []
        if row is not None and info is not None:
            _, res = validate_config(row["config"], info, self._tags(),
                                     self.db.get_symbol_pin_hash(drawing_id, element) is not None, element,
                                     {k: v for k, v in self.configs(drawing_id).items() if k != element})
            warnings = res.warnings + [f"Trin {k}: {m}" for k, v in res.steps.items() for m in v]
        return {"element": element, "config": row["config"] if row else None,
                "updated_at": row["updated_at"] if row else None, "updated_by": row["updated_by"] if row else None,
                "has_pin": self.db.get_symbol_pin_hash(drawing_id, element) is not None,
                "orphaned": info is None, "symbol": info, "warnings": warnings,
                "logic_pool": self.logic_pool(drawing_id, element)}

    def put(self, actor: CurrentUser, drawing_id: str, element: str, config: Any, pin: str | None = None) -> dict[str, Any]:
        info = self._element(drawing_id, element)
        if pin is not None and not _PIN.fullmatch(pin):
            raise ServiceError(400, "Koden til nøglelåsen skal være præcis 4 cifre", {"steps": {"5": ["Koden til nøglelåsen skal være præcis 4 cifre."]}})
        has_pin = pin is not None or self.db.get_symbol_pin_hash(drawing_id, element) is not None
        others = {k: v for k, v in self.configs(drawing_id).items() if k != element}
        normalized, res = validate_config(config, info, self._tags(), has_pin, element, others)
        if not res.count:
            gone = {b["id"] for b in (self.db.get_symbol_config(drawing_id, element) or {}).get("config", {}).get("logic", [])} \
                - {b["id"] for b in normalized.get("logic", [])}
            for user, bid in self._logic_users(drawing_id, element, gone):
                res.err("4", f"Blokken {bid} bruges af symbolet '{user}' — fjern dens henvisning dér først.")
        if res.count:
            raise ServiceError(400, f"Symbolet kan ikke gemmes ({res.count} fejl) — {res.first()}",
                               {"steps": res.steps, "warnings": res.warnings})
        self.db.set_symbol_config(drawing_id, element, normalized, actor.username)
        if pin is not None:
            self.db.set_symbol_pin_hash(drawing_id, element, hash_password(pin), actor.username)
        log.info("Symbol %s#%s gemt af %s (op=%s, %d animationer)", drawing_id, element, actor.username,
                 normalized["op"], len(normalized["anims"]))
        if self.on_change is not None:
            self.on_change(drawing_id, element)
        return {"element": element, "config": normalized, "warnings": res.warnings,
                "has_pin": self.db.get_symbol_pin_hash(drawing_id, element) is not None}

    def used_ids(self, drawing_id: str) -> list[str]:
        """Element-id'er der har en symbolopsætning eller en binding på tegningen — også dem, der ikke findes i den aktive
        version. Tegn må ikke give nye elementer disse id'er, ellers "vågner" en gammel opsætning op på det nye element."""
        self.drawings._require(drawing_id)
        ids = set(self.configs(drawing_id)) | {b["element"] for b in self.db.list_bindings(drawing_id)}
        ids |= {m for g in self.db.list_symbol_groups(drawing_id) for m in g["members"]}   # gruppemedlemmer (v0.131.1)
        return sorted(ids)

    def list_symbols(self, drawing_id: str) -> list[dict[str, Any]]:
        """Symbolerne i tegningens aktive version, med om de har en opsætning og de tags, opsætningen bruger
        (til "kopiér opsætning til flere" og tags oven på tegningen i Tegn, v6.8.0)."""
        self.drawings._require(drawing_id)
        cfgs = self.configs(drawing_id)
        return [{"element": s["id"], "name": s["name"], "type": s["type"], "configured": s["id"] in cfgs,
                 "tags": config_tags(cfgs[s["id"]]) if s["id"] in cfgs else []}
                for s in named_symbols(self.drawings.svg(drawing_id))]

    def list_symbols_ids(self, drawing_id: str) -> list[dict[str, str]]:
        """Alle elementer med id i tegningens aktive version (til at afgøre, om et gruppemedlem er forsvundet)."""
        return [{"id": e} for e in index_svg(self.drawings.svg(drawing_id))]

    def copy_to(self, actor: CurrentUser, drawing_id: str, source: str, targets: list[str], overwrite: bool) -> dict[str, Any]:
        """Kopiér et symbols GEMTE opsætning til andre symboler på tegningen. Hver kopi oversættes (dele efter navn) og
        valideres som et almindeligt gem; et mål der fejler, påvirker ikke de andre. Symboler der allerede har en opsætning,
        springes over, medmindre `overwrite`. → {"results": [{element, status: ok|skipped|error, message, notes}], …}"""
        self.drawings._require(drawing_id)
        row = self.db.get_symbol_config(drawing_id, source)
        if row is None:
            raise ServiceError(409, "Symbolet har ingen gemt opsætning — gem den i guiden, før den kopieres")
        svg = self.drawings.svg(drawing_id)
        src_info = self.info(drawing_id, source, svg)
        if src_info is None:
            raise ServiceError(404, f"Elementet '{source}' findes ikke i den aktive version af tegningen")
        tags = self._tags()
        results: list[dict[str, Any]] = []
        for target in dict.fromkeys(targets):        # unikke, i den valgte rækkefølge
            if target == source:
                continue
            res_row: dict[str, Any] = {"element": target, "status": "ok", "message": "", "notes": []}
            results.append(res_row)
            info = self.info(drawing_id, target, svg)
            if info is None:
                res_row.update(status="error", message="Findes ikke i den aktive version af tegningen")
                continue
            existing = self.db.get_symbol_config(drawing_id, target)
            if existing is not None and not overwrite:
                res_row.update(status="skipped", message="Har allerede en opsætning (sæt hak i 'Overskriv' for at erstatte den)")
                continue
            mapped, notes = map_config(row["config"], src_info, info)
            res_row["notes"] = notes
            has_pin = self.db.get_symbol_pin_hash(drawing_id, target) is not None
            others = {k: v for k, v in self.configs(drawing_id).items() if k != target}
            normalized, res = validate_config(mapped, info, tags, has_pin, target, others)
            if not res.count and existing is not None:
                gone = {b["id"] for b in existing["config"].get("logic", [])} - {b["id"] for b in normalized.get("logic", [])}
                for user, bid in self._logic_users(drawing_id, target, gone):
                    res.err("4", f"Blokken {bid} bruges af symbolet '{user}' — kan ikke overskrives.")
            if res.count:
                res_row.update(status="error", message=res.first())
                continue
            self.db.set_symbol_config(drawing_id, target, normalized, actor.username)
            if self.on_change is not None:
                self.on_change(drawing_id, target)
        counts = {k: sum(1 for r in results if r["status"] == k) for k in ("ok", "skipped", "error")}
        log.info("Opsætning for %s#%s kopieret af %s: %s", drawing_id, source, actor.username, counts)
        return {"source": source, "results": results, **counts}

    def set_pin(self, actor: CurrentUser, drawing_id: str, element: str, pin: str) -> dict[str, Any]:
        """Sæt/skift koden til nøglelåsen (skriv-kun): gemmes kun som hash, returnerer kun at den er sat (regel 6)."""
        self._element(drawing_id, element)
        if self.db.get_symbol_config(drawing_id, element) is None:
            raise ServiceError(404, f"'{element}' har ingen symbol-konfiguration — opsæt symbolet før koden sættes")
        if not _PIN.fullmatch(pin or ""):
            raise ServiceError(400, "Koden til nøglelåsen skal være præcis 4 cifre")
        self.db.set_symbol_pin_hash(drawing_id, element, hash_password(pin), actor.username)
        log.info("Kode til symbol %s#%s sat af %s", drawing_id, element, actor.username)
        if self.on_change is not None:
            self.on_change(drawing_id, element)
        return {"element": element, "has_pin": True}

    def clear_pin(self, actor: CurrentUser, drawing_id: str, element: str) -> dict[str, Any]:
        """Fjern koden. Låste positioner kan derefter ikke vælges før en ny kode er sat (sikker standard)."""
        self.drawings._require(drawing_id)
        if not self.db.delete_symbol_pin(drawing_id, element):
            raise ServiceError(404, f"'{element}' har ingen kode")
        log.info("Kode til symbol %s#%s fjernet af %s", drawing_id, element, actor.username)
        if self.on_change is not None:
            self.on_change(drawing_id, element)
        return {"element": element, "has_pin": False}

    def _logic_users(self, drawing_id: str, element: str, block_ids: set[str]) -> list[tuple[str, str]]:
        """(symbol, blok) for andre symboler på tegningen der bruger en af blokkene i `element`."""
        out: list[tuple[str, str]] = []
        if not block_ids:
            return out
        for other, cfg in self.configs(drawing_id).items():
            if other == element:
                continue
            srcs = cfg_refs(cfg)
            for s in srcs:
                if ":" in s:
                    owner, bid = split_logic_ref(s)
                    if owner == element and bid in block_ids and (other, bid) not in out:
                        out.append((other, bid))
        # gruppe-animationer på andre symboler der henviser til blokkene (v0.131.1)
        for row in self.db.list_group_anims(drawing_id):
            if row["element"] == element:
                continue
            for s in cfg_refs({"anims": row["anims"]}):
                if ":" in s:
                    owner, bid = split_logic_ref(s)
                    label = f"{row['element']} (gruppen {row['group_name']})"
                    if owner == element and bid in block_ids and (label, bid) not in out:
                        out.append((label, bid))
        return out

    def logic_pool(self, drawing_id: str, element: str) -> list[dict[str, Any]]:
        """Logikblokke i de ANDRE symboler på tegningen — til guidens valg af kilde."""
        svg = self.drawings.svg(drawing_id)
        out: list[dict[str, Any]] = []
        for other, cfg in self.configs(drawing_id).items():
            if other == element or not cfg.get("logic"):
                continue
            info = self.info(drawing_id, other, svg)
            if info is None:
                continue   # forældreløs
            for b in cfg["logic"]:
                out.append({"element": other, "symbol": info.get("name") or other, "id": b["id"], "name": b.get("name") or ""})
        return out

    def delete(self, drawing_id: str, element: str) -> None:
        self.drawings._require(drawing_id)
        old = self.db.get_symbol_config(drawing_id, element)
        if old is not None:
            users = self._logic_users(drawing_id, element, {b["id"] for b in old["config"].get("logic", [])})
            if users:
                raise ServiceError(409, f"Symbolets logikblok {users[0][1]} bruges af symbolet '{users[0][0]}' — fjern henvisningen dér først")
        if not self.db.delete_symbol_config(drawing_id, element):
            raise ServiceError(404, f"'{element}' har ingen symbol-konfiguration")
        if self.on_change is not None:
            self.on_change(drawing_id, element)

    def delete_many(self, drawing_id: str, elements: list[str]) -> dict[str, list[str]]:
        """Fjern opsætningen på flere symboler på én gang (v1.2.1). Alt eller intet: bruger et symbol, der IKKE fjernes, en
        logikblok i et af dem (eller en gruppe-animation gør), afvises hele fjernelsen. Blokke, som kun de fjernede symboler
        bruger indbyrdes, er ikke et problem. Elementer uden opsætning springes over."""
        self.drawings._require(drawing_id)
        targets = list(dict.fromkeys(e for e in elements if e))
        have = {e: self.db.get_symbol_config(drawing_id, e) for e in targets}
        doomed = {e for e, row in have.items() if row is not None}
        for e in sorted(doomed):
            blocks = {b["id"] for b in have[e]["config"].get("logic", [])}
            if remaining := [u for u in self._logic_users(drawing_id, e, blocks) if u[0] not in doomed]:
                raise ServiceError(409, f"Symbolets logikblok {remaining[0][1]} i '{e}' bruges af '{remaining[0][0]}' — fjern henvisningen dér først (intet er fjernet)")
        for e in sorted(doomed):
            self.db.delete_symbol_config(drawing_id, e)
            if self.on_change is not None:
                self.on_change(drawing_id, e)
        return {"removed": sorted(doomed), "skipped": [e for e in targets if e not in doomed]}

    # ------------------------------------------------------------ forsvundne opsætninger (v0.88.0)

    def orphaned(self, drawing_id: str) -> list[dict[str, Any]]:
        """Opsætninger på elementer, der ikke findes i tegningens aktive version (slettet i Tegn eller fået et nyt id)."""
        self.drawings._require(drawing_id)
        present = index_svg(self.drawings.svg(drawing_id))
        return [{"element": e, "type": cfg.get("type", ""), "op": cfg.get("op", ""),
                 "anims": [{"part": a.get("part"), "type": a.get("type"), "src": a.get("src", "")} for a in cfg.get("anims", [])],
                 "has_pin": self.db.get_symbol_pin_hash(drawing_id, e) is not None}
                for e, cfg in self.configs(drawing_id).items()
                if e not in present]

    def move(self, actor: CurrentUser, drawing_id: str, source: str, target: str) -> dict[str, Any]:
        """Flyt en forsvundet opsætning til et andet element. Dele følger id-mønstret `<symbol>_<del>` (fx `pumpe_pil` →
        `pumpe_4_pil`); animationer på dele, der ikke findes på målet, droppes (med besked). PIN flyttes med."""
        row = self.db.get_symbol_config(drawing_id, source)
        if row is None:
            raise ServiceError(404, f"'{source}' har ingen symbol-opsætning")
        if source in index_svg(self.drawings.svg(drawing_id)):
            raise ServiceError(409, f"'{source}' findes stadig i tegningen — kun en forsvundet opsætning kan flyttes")
        info = self._element(drawing_id, target)
        if self.db.get_symbol_config(drawing_id, target) is not None:
            raise ServiceError(409, f"'{target}' har allerede en opsætning — fjern den først, eller vælg et andet element")
        users = self._logic_users(drawing_id, source, {b["id"] for b in row["config"].get("logic", [])})
        if users:
            raise ServiceError(409, f"Symbolets logikblok {users[0][1]} bruges af symbolet '{users[0][0]}' — fjern henvisningen dér først")
        cfg = dict(row["config"])
        anims, dropped = [], []
        for a in cfg.get("anims", []):
            part = a.get("part", "all")
            if part != "all":
                new = target + part[len(source):] if part.startswith(source + "_") else None
                if new is None or new not in info["parts"]:
                    dropped.append(part)
                    continue
                a = {**a, "part": new}
            anims.append(a)
        cfg["anims"] = anims
        pin_hash = self.db.get_symbol_pin_hash(drawing_id, source)
        if pin_hash is not None:
            self.db.set_symbol_pin_hash(drawing_id, target, pin_hash, actor.username)
        try:
            result = self.put(actor, drawing_id, target, cfg)
        except Exception:
            if pin_hash is not None:
                self.db.delete_symbol_pin(drawing_id, target)   # målet havde ingen opsætning — ryd op igen
            raise
        self.db.delete_symbol_config(drawing_id, source)
        # gruppernes medlemskab og animationer følger med (v0.131.2); deres dele oversættes som symbolets egne
        moved = self.db.rename_element_in_groups(drawing_id, source, target, valid_parts=set(info["parts"]))
        log.info("Symbolopsætning %s#%s flyttet til %s af %s (%d animationer droppet)", drawing_id, source, target,
                 actor.username, len(dropped))
        if self.on_change is not None:
            self.on_change(drawing_id, source)
        return {**result, "dropped": dropped, "group_dropped": moved["dropped"], "group_discarded": moved["discarded"]}

    def trend_symbols(self, drawing_ids: set[str] | None) -> list[dict[str, Any]]:
        """De opsatte symboler med deres tags, tegning for tegning — til "Vælg symbol" i Trends (v0.80.0).
        Kun symboler i tegningens aktive version (en opsætning på et fjernet element springes over).
        drawing_ids=None: alle tegninger."""
        out: list[dict[str, Any]] = []
        for d in self.db.list_drawings():
            if drawing_ids is not None and d["id"] not in drawing_ids:
                continue
            cfgs = self.configs(d["id"])
            if not cfgs:
                continue
            try:
                names = {s["id"]: s["name"] for s in named_symbols(self.drawings.svg(d["id"]))}
            except ServiceError as e:
                log.warning("Trends: symbolerne i '%s' kunne ikke læses: %s", d["id"], e)
                continue
            for element, cfg in cfgs.items():
                tags = config_tags(cfg)
                if element in names and tags:
                    out.append({"drawing": d["id"], "drawing_name": d["name"], "element": element,
                                "name": names[element] or element, "tags": tags})
        return out

    def configs(self, drawing_id: str) -> dict[str, dict[str, Any]]:
        return {r["element"]: r["config"] for r in self.db.list_symbol_configs(drawing_id)}

    def tags_for_drawing(self, drawing_id: str) -> set[str]:
        """Tags + pseudo-tags som tegningens symboler læser/viser (til adgang pr. tegning)."""
        out: set[str] = set()
        for row in self.db.list_group_anims(drawing_id):   # animationer ejet af grupper (v0.131.0)
            out.update(config_tags({"anims": row["anims"]}))
        for element, cfg in self.configs(drawing_id).items():
            out.update(config_tags(cfg))
            if cfg.get("op") == "positions":
                out.update(pseudo_tag(drawing_id, element, k) for k in PSEUDO_KINDS)
            out.update(logic_pseudo_tags(drawing_id, element, cfg).values())
        return out

    def usage(self, tag: str) -> list[str]:
        """Symboler der bruger tagget — så det ikke kan slettes imens (som bindinger og ugeprogrammer)."""
        # v6.9.2 (analysen 2026-11-13): en gammel opsætning (elementet er ikke i den aktive version) beskyttes stadig — den kan
        # flyttes til et nyt element — men siges som det, den er, så brugeren ved, hvor den fjernes
        present: dict[str, set[str] | None] = {}

        def where(did: str, el: str) -> str:
            if did not in present:
                try:
                    present[did] = set(index_svg(self.drawings.svg(did)))
                except Exception:
                    present[did] = None
            ids = present[did]
            return f"{did}#{el}" if ids is None or el in ids else f"{did}#{el} (gammel opsætning — fjern den under Bindinger)"

        used = [where(r["drawing_id"], r["element"]) for r in self.db.list_symbol_configs()
                if tag in config_tags(r["config"])]
        used += [f"{r['drawing_id']}#{r['element']} (gruppen {r['group_name']})" for r in self.db.list_group_anims()
                 if tag in config_tags({"anims": r["anims"]})]
        return used


# Bruges af backup-import (tags valideres der mod backuppens tagliste)
__all__ = ["SymbolService", "SymbolConfig", "validate_config", "config_tags", "POS", "ON", "DEFAULT_ON", "DEFAULT_OFF"]
