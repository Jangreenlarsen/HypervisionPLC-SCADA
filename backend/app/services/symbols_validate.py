"""Validering af en symbolopsætning (prototypens `validate`): `validate_config`, `map_config` og hjælpere. Del af symbolstandarden (lag 3); udgives via `services/symbols.py`."""

from __future__ import annotations

import math
from typing import Any
from pydantic import ValidationError
from .errors import ServiceError
from .operate import INT_RANGES, to_raw
from .tagsource import TagSourceError, parse_source
from .symbols_refs import _LOGIC_ID, _SIG_ID, _WAY, ALARM_REF, FLOW, FLOW_OF, LEVEL, MAX_ANIMS, MAX_POSITIONS, ON, parse_alarm_ref, parse_flow_of, parse_val_ref, POS, RATE_POS, VAL, VAL_TYPES
from .symbols_models import ANIM_LABEL, ANIM_PARAMS, feedback_coverage, FlowSource, has_feedback, Lock, NUMERIC_ONLY, POS_FIELDS, SymbolConfig, WHEN_TYPES
from .symbols_logic import _fmt, _is_set, cfg_refs, is_logic_ref, split_logic_ref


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
