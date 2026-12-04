"""Symbolopsætningens skema (pydantic): positioner, signaler, animationer, grafer, flow og `SymbolConfig`. Del af symbolstandarden (lag 3); udgives via `services/symbols.py`."""

from __future__ import annotations

from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from .bindings import (ColorParams, FlowParams, LevelParams, MoveParams, RangeParams,
                       RotateParams, TextParams, ToggleParams, _P, _color)
from .expression import ExpressionError, validate_expression
from .symbols_refs import MAX_ANIMS, MAX_LOGIC, MAX_LOGIC_INPUTS, MAX_PLANES, MAX_POSITIONS, MAX_SIGNALS


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid")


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
