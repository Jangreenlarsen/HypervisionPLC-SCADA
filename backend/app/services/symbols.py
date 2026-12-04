"""Symbolstandard: én konfiguration pr. symbol (lag 3).

Spec: docs/SYMBOLSTANDARD.md · teknik: docs/SYMBOLSTANDARD_IMPLEMENTERING.md afsnit 3 og 5.1.
Reference for opførsel: docs/prototyper/symbolguide.html (`validate`).

Konfigurationen valideres her — guiden i browseren viser det samme live, men serveren afgør. Fejl samles pr.
trin i guiden (2 Signaler, 3 Kontakter, 4 Visning, 5 Betjening), så frontend kan sætte fejlprikker; advarsler
blokerer ikke.

Delene valideres mod tegningens geometri (ikke en kopi af bibliotekets beskrivelse): Niveau kræver et <rect>,
Værdi et <text>, Løbelys streger eller et rør. Så virker reglerne også for symboler brugeren selv har tegnet.

QA-6 (Q-13): modulet er delt i sammenhængende dele: skema i `symbols_models`, kilde-henvisninger i `symbols_refs`, logik og
pseudo-tags i `symbols_logic`, skriveplan og driftsart i `symbols_plan`, bindinger og visning i `symbols_view` og validering i
`symbols_validate`. Her bor `SymbolService`; alle offentlige navne udgives stadig herfra (`from app.services.symbols import …`).
"""

# ruff: noqa: F401  (symbols_* genudgives herfra: `from app.services.symbols import …` er det offentlige import-sted)
from __future__ import annotations

import logging
from typing import Any, Callable

from ..storage.db import Database
from .auth import CurrentUser, hash_password
from .bindings import DEFAULT_OFF, DEFAULT_ON
from .errors import ServiceError
from .operate import INT_RANGES, to_raw
from .svg_sanitize import describe_element, index_svg, named_symbols
from .symbols_refs import (
    ALARM_KINDS, ALARM_REF, alarm_tag, FLOW, FLOW_OF, _FLOW_OF_ID, LEVEL, _LOGIC_ID, MAX_ANIMS, MAX_LOGIC, MAX_LOGIC_INPUTS,
    MAX_PLANES, MAX_POSITIONS, MAX_SIGNALS, ON, parse_alarm_ref, parse_flow_of, parse_val_ref, _PIN, POS, RATE_POS, _SIG_ID,
    VAL, VAL_TYPES, _WAY,
)
from .symbols_models import (
    ABlink, AColor, AFlicker, AFlow, AMove, Anim, ANIM_LABEL, ANIM_PARAMS, ARotate, AScale, ASegments, AText, AToggle, Chart,
    CHART_RANGES, feedback_coverage, FLICKER_PALETTE, FlowCfg, FlowSource, has_feedback, Lock, LogicBlock, LogicInput,
    LookItem, _M, MAX_CHART_TAGS, MeasuredFlow, NUMERIC_ONLY, Plane, PortColors, POS_FIELDS, Position, Signal, SymbolConfig,
    WHEN_TYPES,
)
from .symbols_logic import (
    cfg_refs, config_tags, evaluate_logic, _fmt, _input_value, is_logic_ref, _is_set, logic_pseudo_tags, logic_results,
    PSEUDO_KINDS, pseudo_tag, split_logic_ref, too_many_anims,
)
from .symbols_plan import (
    mode_info, mode_of, needs_pin, needs_pin_mode, positions_between, write_plan,
)
from . import symbols_plan as _plan
from .symbols_view import (
    config_bindings, effective_look, LOOK_DEFAULT_OFF, part_instance, port_color_bindings, signal_tags, state_look_bindings,
    symbol_view,
)
from .symbols_validate import (
    _logic_cycle, map_config, Result, _scaling, _TagInfo, validate_config,
)

# (som tildeling, ikke import: `targets` er også navnet på lokale variable/parametre i SymbolService nedenfor)
targets = _plan.targets

log = logging.getLogger(__name__)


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
