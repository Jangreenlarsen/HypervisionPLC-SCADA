"""Henvisninger, pseudo-tags og logikblokke: hvilke tags en opsætning bruger, og evaluering af logik. Del af symbolstandarden (lag 3); udgives via `services/symbols.py`."""

from __future__ import annotations

from typing import Any, Callable
from .symbols_refs import ALARM_REF, FLOW, FLOW_OF, LEVEL, MAX_ANIMS, ON, parse_alarm_ref, POS, VAL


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
