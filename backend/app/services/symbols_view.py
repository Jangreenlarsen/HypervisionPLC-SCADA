"""Bindinger og visning: opsætning -> bindinger (farve, flow, tilstandsudseende), signal-tags og `symbol_view`. Del af symbolstandarden (lag 3); udgives via `services/symbols.py`."""

from __future__ import annotations

import re
from typing import Any
from .symbols_refs import alarm_tag, FLOW, LEVEL, parse_alarm_ref, parse_flow_of, POS
from .symbols_logic import is_logic_ref, PSEUDO_KINDS, pseudo_tag, split_logic_ref
from .symbols_plan import mode_info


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
