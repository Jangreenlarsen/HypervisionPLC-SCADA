"""Tegninger: upload (saneret), versioner, bindinger og den samlede visning til Overview."""

from __future__ import annotations

import logging
import re
import threading
import time
import unicodedata
from typing import Any

from ..logthrottle import log_throttle
from ..storage.db import Database, VersionConflict
from ..storage.files import DrawingFiles
from .bindings import CLICK_TYPES, WRITE_CLICKS, BindingError, auto_binding, binding_tags, validate_binding
from .errors import ServiceError
from .live_cache import LiveCache
from .svg_sanitize import SvgError, index_svg, named_symbols, sanitize_svg, subtree_ids, subtree_map, symbol_roots
from .connection_groups import connection_kinds, group_bindings
from .drawing_tree import check_parent, clean_parent
from .flow_defs import kind_of, merged as merged_flow_defs, piece_types
from .symbols import config_bindings, port_color_bindings, state_look_bindings, symbol_view
from .tagsource import TagSourceError, parse_source

log = logging.getLogger("scada.drawings")


def slugify(name: str) -> str:
    text = unicodedata.normalize("NFKD", name.replace("æ", "ae").replace("ø", "oe").replace("å", "aa")
                                 .replace("Æ", "ae").replace("Ø", "oe").replace("Å", "aa"))
    text = re.sub(r"[^a-z0-9]+", "-", text.encode("ascii", "ignore").decode().lower()).strip("-")
    return text[:48] or "tegning"


def _report(result: Any) -> dict[str, Any]:
    return {
        "removed_elements": result.removed_elements,
        "removed_attributes": result.removed_attributes,
        "element_count": len(result.element_ids),
    }


KEEP_VERSIONS = 50                  # beskæring (DRI-3): de nyeste versioner pr. tegning (+ den aktive, uanset alder)
PRUNE_DONE_KEY = "version_prune_done"   # meta: sat når den første beskæring er sket (backup taget først)
CACHE_MAX = 256   # gemte beregninger (tegninger / kombinationer af tegninger) — ved flere tømmes de og bygges op igen


class DrawingService:
    def __init__(self, db: Database, files: DrawingFiles, cache: LiveCache):
        self.db = db
        self.files = files
        self.cache = cache
        self._eff: dict[str, tuple[tuple[Any, ...], list[dict[str, Any]]]] = {}   # gemte effektive bindinger pr. tegning
        self.cache_stats = {"hits": 0, "misses": 0}
        self.keep_versions = KEEP_VERSIONS
        self.backups: Any = None                      # BackupService (sættes af main.py): backup før første beskæring
        self._prune_lock = threading.Lock()

    # ------------------------------------------------------------- tegninger

    def list(self) -> list[dict[str, Any]]:
        start = self.start_drawing()
        return [{**{k: d[k] for k in ("id", "name", "active_version", "version_count", "updated_at")}, "start": d["id"] == start,
                 "disabled": bool(d["disabled"]), "parent_id": d["parent_id"]}
                for d in self.db.list_drawings()]

    def set_parent(self, drawing_id: str, parent_id: Any, reveal_depth: bool = True) -> tuple[str | None, str | None]:
        """Sæt/ryd den overordnede tegning (tom/whitespace/None = ingen). Reglerne (findes, ikke sig selv, ingen cirkel, højst
        4 niveauer også for undertræet) afgøres i samme transaktion som skrivningen. → (gammel forælder, ny forælder);
        er de ens, skrives intet (hverken updated_at eller audit hos kalderen)."""
        self._require(drawing_id)
        new = clean_parent(parent_id)
        try:
            old, error = self.db.set_drawing_parent(
                drawing_id, new, lambda parents, names: check_parent(parents, names, drawing_id, new, reveal_depth))
        except KeyError:
            raise ServiceError(404, f"Tegningen '{drawing_id}' findes ikke") from None
        if error is not None:
            log.info("Overordnet tegning afvist for %s -> %r: %s", drawing_id, new, error)
            raise ServiceError(400, error)
        if old != new:
            log.info("Overordnet tegning for %s: %s -> %s", drawing_id, old, new)
        return old, new

    def disabled_ids(self) -> set[str]:
        """Deaktiverede tegninger (v1.6.0): offline — ingen live-data, ingen betjening, ingen symbol-runtime."""
        return {d["id"] for d in self.db.list_drawings() if d["disabled"]}

    def is_disabled(self, drawing_id: str) -> bool:
        d = self.db.get_drawing(drawing_id)
        return bool(d and d["disabled"])

    def set_disabled(self, drawing_id: str, disabled: bool) -> dict[str, Any]:
        self._require(drawing_id)
        self.db.set_drawing_disabled(drawing_id, disabled)
        return self.get(drawing_id)

    def start_drawing(self) -> str | None:
        """Tegningen Overview åbner med. En slettet tegning ignoreres (Overview falder tilbage til den første)."""
        start = self.db.get_setting("start_drawing")
        return start if start and self.db.get_drawing(start) is not None else None

    def set_start_drawing(self, drawing_id: str | None) -> None:
        drawing_id = (drawing_id or "").strip() or None
        if drawing_id is not None:
            self._require(drawing_id)
        self.db.set_setting("start_drawing", drawing_id)

    def _require(self, drawing_id: str) -> dict[str, Any]:
        drawing = self.db.get_drawing(drawing_id)
        if drawing is None:
            raise ServiceError(404, f"Tegningen '{drawing_id}' findes ikke")
        return drawing

    def require(self, drawing_id: str) -> dict[str, Any]:
        """Tegningens række, eller ServiceError 404 (til API-laget, som ikke må røre databasen)."""
        return self._require(drawing_id)

    def flow_inputs(self, drawing_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
        """(opsætning pr. symbol-element, flow-definitioner) til flow-preview."""
        configs = {r["element"]: r["config"] for r in self.db.list_symbol_configs(drawing_id)}
        return configs, merged_flow_defs(self.db.list_symbol_flow())

    def get(self, drawing_id: str) -> dict[str, Any]:
        drawing = self._require(drawing_id)
        versions = [{k: v[k] for k in ("version", "comment", "size", "width", "height", "created_at")}
                    for v in self.db.list_versions(drawing_id)]
        return {"id": drawing["id"], "name": drawing["name"], "active_version": drawing["active_version"],
                "disabled": bool(drawing["disabled"]), "parent_id": drawing["parent_id"], "versions": versions}

    def create(self, name: str, svg: str, comment: str = "") -> dict[str, Any]:
        name = (name or "").strip()
        if not name:
            raise ServiceError(400, "Tegningen skal have et navn")
        if len(name) > 80:
            raise ServiceError(400, "Navnet må højst være 80 tegn")
        result = self._sanitize(svg)
        base = slugify(name)
        drawing_id, n = base, 2
        while self.db.get_drawing(drawing_id) is not None:
            drawing_id, n = f"{base}-{n}", n + 1
        meta = {"size": len(result.svg.encode()), "width": result.width, "height": result.height, "comment": comment}
        version = self.db.add_drawing_version(drawing_id, name, meta, activate=True)
        self.files.write(drawing_id, version, result.svg)
        return {"drawing": self.get(drawing_id), "report": _report(result)}

    def add_version(self, drawing_id: str, svg: str, comment: str = "", activate: bool = True,
                    base_version: int | None = None, base_active: int | None = None) -> dict[str, Any]:
        """Gem en ny version. `base_version` (UI-2): den nyeste version, editoren startede fra — er tegningen ændret siden, afvises
        med 409 (`conflict: true`, `latest_version`, `latest_by`, `latest_at`), så en andens version ikke overskrives ubemærket.
        `base_active` (kun ved udgivelse): den udgivne version, editoren startede fra — er den skiftet (fx rullet tilbage af en anden),
        afvises udgivelsen også med 409 (`kind: "active"`). Uden `base_version`/`base_active`: ingen kontrol (som før; også "gem alligevel")."""
        self._require(drawing_id)
        result = self._sanitize(svg)
        meta = {"size": len(result.svg.encode()), "width": result.width, "height": result.height, "comment": comment}
        # DB'en tildeler versionsnummeret atomisk; filen skrives derefter under netop det nummer.
        with self.files.mutation_lock:        # ikke midt i en gendannelse (filer og rækker skiftes samlet)
            try:
                version = self.db.add_drawing_version(drawing_id, None, meta, activate=activate, base_version=base_version,
                                                      base_active=base_active)
            except VersionConflict as exc:
                raise self._conflict(drawing_id, exc) from None
            self.files.write(drawing_id, version, result.svg)
        pruned = self.prune_versions(drawing_id)
        ids = set(result.element_ids)
        orphans = sorted({b["element"] for b in self.db.list_bindings(drawing_id)} - ids)
        report = _report(result)
        report["orphaned_bindings"] = orphans
        # B4 (funktionsanalyse): også symboler sat op med guiden og gruppe-animationer, hvis element er væk
        report["orphaned_symbols"] = sorted(({r["element"] for r in self.db.list_symbol_configs(drawing_id)}
                                             | {r["element"] for r in self.db.list_group_anims(drawing_id)}) - ids)
        return {"drawing": self.get(drawing_id), "version": version, "report": report, "pruned": pruned}

    def _conflict(self, drawing_id: str, exc: VersionConflict) -> ServiceError:
        """409 med specifik tekst: hvem der gemte den nyere version og hvornår (brugeren fra audit-loggen, hvis den findes)."""
        by = ""
        active = exc.kind == "active"
        try:
            if active:      # den udgivne version er skiftet (udgivet/rullet tilbage): brugeren står i 'drawing.update' eller 'drawing.version'
                for row in self.db.list_audit(200, "drawing."):
                    d = row["detail"]
                    if row["target"] == drawing_id and (d.get("active_version") == exc.active or (d.get("version") == exc.active and row["action"] == "drawing.version")):
                        by = str(row["username"])
                        break
            else:
                for row in self.db.list_audit(200, "drawing.version"):
                    if row["target"] == drawing_id and row["detail"].get("version") == exc.latest:
                        by = str(row["username"])
                        break
        except Exception as err:  # noqa: BLE001 — navnet er kun pynt på beskeden
            log.warning("Kunne ikke finde hvem der ændrede %s (v%s): %s", drawing_id, exc.active if active else exc.latest, err)
        when = time.strftime("%H:%M", time.localtime(exc.created_at)) if exc.created_at is not None else ""
        who = f" af {by}" if by else ""
        at = f" kl. {when}" if when else ""
        if active:
            text = (f"Den udgivne version af tegningen er ændret{who}{at} siden du åbnede den (version {exc.active} er nu udgivet). "
                    "Gem som kladde i stedet, eller annullér og behold dine ændringer.")
        else:
            text = (f"Tegningen er ændret{who}{at} siden du åbnede den (version {exc.latest} findes nu). "
                    "Gem alligevel som kladde, eller annullér og behold dine ændringer.")
        log.info("Gem af %s afvist: %s er forældet (nyeste v%s, udgivet v%s, af %s)", drawing_id,
                 "udgivet version" if active else "base_version", exc.latest, exc.active, by or "ukendt")
        return ServiceError(409, text, {"conflict": True, "kind": exc.kind, "latest_version": exc.latest, "active_version": exc.active,
                                        "latest_by": by or None, "latest_at": exc.created_at})

    def prune_versions(self, drawing_id: str) -> list[int]:
        """Beskær tegningens versioner til de `keep_versions` nyeste + den aktive (DRI-3). → slettede versionsnumre (tom = intet).
        Aldrig den aktive. Rækkerne slettes i én transaktion, SVG-filerne først bagefter. Før den allerførste beskæring nogensinde
        tages en backup; kan den ikke tages (fx for lidt plads), beskæres der ikke. Kaster aldrig (en fejl her må ikke vælte et gem)."""
        try:
            with self._prune_lock, self.files.mutation_lock:      # ikke samtidig med en gendannelse (DRI-3)
                if not self.db.prunable_versions(drawing_id, self.keep_versions):
                    return []
                if self.db.get_meta(PRUNE_DONE_KEY) is None:
                    if self.backups is None:
                        return []
                    name = self.backups.save_to_server("foer-versionsbeskaering", "system")
                    self.db.set_meta(PRUNE_DONE_KEY, str(time.time()))
                    log.warning("Beskæring af tegningsversioner: backup taget før første beskæring (%s)", name)
                victims = self.db.prune_versions(drawing_id, self.keep_versions)
                if not victims:
                    return []
                freed = self.files.delete_versions(drawing_id, victims)
                log.info("Tegning %s: %d gamle versioner beskåret (%s), %d bytes frigjort", drawing_id, len(victims),
                         ", ".join(f"v{v}" for v in victims[:20]) + (" …" if len(victims) > 20 else ""), freed)
                if self.backups is not None:
                    self.backups.note_cleanup(freed, 0, len(victims))
                return victims
        except Exception as exc:  # noqa: BLE001 — beskæringen er en ekstra oprydning
            log_throttle.error(f"drawings.prune.{drawing_id}", "Beskæring af versioner af %s fejlede: %s", drawing_id, exc, exc_info=True, logger=log)
            return []

    def prune_all(self) -> dict[str, list[int]]:
        """Beskær alle tegninger (ved opstart, i en tråd). → tegning → slettede versioner (kun dem med noget slettet)."""
        out: dict[str, list[int]] = {}
        for d in self.db.list_drawings():
            victims = self.prune_versions(d["id"])
            if victims:
                out[d["id"]] = victims
        return out

    def _sanitize(self, svg: str) -> Any:
        try:
            return sanitize_svg(svg)
        except SvgError as exc:
            raise ServiceError(400, str(exc)) from None

    def rename(self, drawing_id: str, name: str) -> dict[str, Any]:
        self._require(drawing_id)
        name = (name or "").strip()
        if not name or len(name) > 80:
            raise ServiceError(400, "Navnet skal være 1-80 tegn")
        self.db.rename_drawing(drawing_id, name)
        return self.get(drawing_id)

    def activate(self, drawing_id: str, version: int) -> dict[str, Any]:
        self._require(drawing_id)
        if version not in {v["version"] for v in self.db.list_versions(drawing_id)}:
            raise ServiceError(404, f"Version {version} findes ikke for '{drawing_id}'")
        if not self.db.set_active_version(drawing_id, version):
            raise ServiceError(404, f"Version {version} findes ikke for '{drawing_id}' (kan være beskåret)")
        return self.get(drawing_id)

    def usage(self, drawing_id: str, allowed: set[str] | None = None) -> dict[str, Any]:
        """Hvad en sletning rammer — til bekræftelsen i brugerfladen. `allowed`: en begrænset brugers tegninger (None = alle);
        andre tegninger og brugere nævnes ikke (de skal ikke kunne afsløres her)."""
        drawing = self._require(drawing_id)
        all_drawings = self.db.list_drawings()
        names = {d["id"]: d["name"] for d in all_drawings}
        all_bindings = self.db.list_all_bindings()

        def seen(did: str) -> bool:
            return allowed is None or did in allowed

        gotos = sorted({names.get(b["drawing_id"], b["drawing_id"]) for b in all_bindings
                        if b["anim"] == "click:goto" and b["params"].get("drawing") == drawing_id
                        and b["drawing_id"] != drawing_id and seen(b["drawing_id"])})
        return {
            "id": drawing["id"], "name": drawing["name"],
            "versions": len(self.db.list_versions(drawing_id)),
            "bindings": sum(1 for b in all_bindings if b["drawing_id"] == drawing_id),
            "goto_from": gotos,                       # andre tegninger med en "gå til"-knap hertil
            "children": sorted(d["name"] for d in all_drawings if d["parent_id"] == drawing_id and seen(d["id"])),  # mister forælderen
            "start": self.db.get_setting("start_drawing") == drawing_id,
            "users": self.db.users_with_drawing(drawing_id) if allowed is None else [],  # brugere med adgang (begrænset til udvalgte tegninger)
        }

    def delete(self, drawing_id: str) -> None:
        self._require(drawing_id)
        orphans = [d["id"] for d in self.db.list_drawings() if d["parent_id"] == drawing_id]
        self.db.delete_drawing(drawing_id)      # undertegningerne mister forælderen i samme transaktion
        if orphans:
            log.info("Tegning %s slettet — undertegninger uden forælder: %s", drawing_id, ", ".join(orphans))
        self.db.delete_drawing_scope(drawing_id)
        if self.db.get_setting("start_drawing") == drawing_id:
            self.db.set_setting("start_drawing", None)
        self.files.delete(drawing_id)

    def svg(self, drawing_id: str, version: int | None = None) -> str:
        drawing = self._require(drawing_id)
        v = version if version is not None else drawing["active_version"]
        text = self.files.read(drawing_id, v)
        if text is None and version is not None and version not in {x["version"] for x in self.db.list_versions(drawing_id)}:
            raise ServiceError(404, f"Version {version} findes ikke for '{drawing_id}' (kan være beskåret)")
        if text is None:
            raise ServiceError(404, f"SVG-filen for '{drawing_id}' version {v} mangler på disken")
        return text

    # ------------------------------------------------------------- bindinger

    def bindings(self, drawing_id: str) -> list[dict[str, Any]]:
        self._require(drawing_id)
        return self.db.list_bindings(drawing_id)

    def set_element_bindings(self, drawing_id: str, element: str, items: list[Any]) -> list[dict[str, Any]]:
        index = index_svg(self.svg(drawing_id))
        # En tom liste fjerner bindingerne — det skal også virke for forældreløse bindinger,
        # hvis element er forsvundet i en ny version af tegningen.
        if element not in index and items:
            raise ServiceError(400, f"Elementet '{element}' findes ikke i den aktive version af tegningen")
        normalized = self._normalize_bindings(items)
        if normalized:
            self._refuse_if_configured(drawing_id, element, normalized)
        self.db.set_element_bindings(drawing_id, element, normalized)
        return [b for b in self.db.list_bindings(drawing_id) if b["element"] == element]

    def _config_owner(self, drawing_id: str, element: str) -> tuple[str, dict[str, Any]] | None:
        """Det wizard-konfigurerede symbol, som elementet er (en del af) — eller None."""
        configs = {r["element"]: r["config"] for r in self.db.list_symbol_configs(drawing_id)}
        if not configs:
            return None
        if element in configs:
            return element, configs[element]
        for root, parts in subtree_map(self.svg(drawing_id), set(configs)).items():
            if element in parts:
                return root, configs[root]
        return None

    def _symbol_owner(self, drawing_id: str, element: str) -> str | None:
        """Bibliotekssymbolet (eller det opsatte symbol), som elementet er eller er en del af — ellers None."""
        svg = self.svg(drawing_id)
        roots = set(symbol_roots(svg)) | {r["element"] for r in self.db.list_symbol_configs(drawing_id)}
        if element in roots:
            return element
        for root, parts in subtree_map(svg, roots).items():
            if element in parts:
                return root
        return None

    def _refuse_if_configured(self, drawing_id: str, element: str, items: list[dict[str, Any]]) -> None:
        """Symbolstandarden (v5.1.0: den eneste model): et bibliotekssymbol sættes op i guiden — simple bindinger på det og dets
        dele afvises i stedet for at gemme døde bindinger. Undtagelse: "Gå til tegning" på symbolets rod."""
        root = self._symbol_owner(drawing_id, element)
        if root is None:
            return
        op = (self.db.get_symbol_config(drawing_id, root) or {}).get("config", {}).get("op", "view")
        goto_ok = element == root and op == "view"      # et betjent symbol åbner sin dialog ved klik — der er ingen plads til "Gå til"
        if items and goto_ok and all(b["anim"] == "click:goto" for b in items):
            return
        where = f"'{root}'" if element == root else f"'{element}' er en del af symbolet '{root}', som"
        raise ServiceError(409, f"{where} er et symbol — det sættes op med Opsæt symbol (guiden), ikke med simple bindinger"
                                + (" (kun 'Gå til tegning' kan tilføjes på symbolet selv)" if goto_ok else ""))

    def _normalize_bindings(self, items: list[Any]) -> list[dict[str, Any]]:
        """Valider bindinger mod tags og regler (samme regler for manuelle og symbol-bindinger)."""
        normalized = []
        for item in items:
            try:
                b = validate_binding(item)
            except BindingError as exc:
                raise ServiceError(400, str(exc)) from None
            if b["anim"] == "click:goto":
                if self.db.get_drawing(b["params"]["drawing"]) is None:
                    raise ServiceError(400, f"Tegningen '{b['params']['drawing']}' findes ikke")
                normalized.append(b)
                continue
            tag = self.db.get_tag(b["tag"])
            if tag is None:
                raise ServiceError(400, f"Tagget '{b['tag']}' findes ikke")
            if b["anim"] == "flow" and (dir_tag := b["params"].get("dir_tag")):
                if dir_tag == b["tag"]:
                    raise ServiceError(400, "Retnings-tagget skal være et andet tag end start/stop-tagget")
                if self.db.get_tag(dir_tag) is None:
                    raise ServiceError(400, f"Retnings-tagget '{dir_tag}' findes ikke")
            if b["anim"] in WRITE_CLICKS and not tag["writable"]:
                raise ServiceError(400, f"Tagget '{b['tag']}' er ikke markeret skrivbart — ret det under Tags først")
            if b["anim"] in ("click:toggle", "click:pulse") and parse_source(tag["source"]).datatype == "real":
                raise ServiceError(400, f"{b['anim']} kræver et til/fra-tag (coil eller heltals-register), ikke real")
            normalized.append(b)
        if sum(1 for b in normalized if b["anim"] in CLICK_TYPES) > 1:
            raise ServiceError(400, "Et element kan kun have én klik-handling")
        return normalized

    # ----------------------------------------------------------------- symboler

    def _symbol_element(self, drawing_id: str, element: str) -> None:
        if element not in index_svg(self.svg(drawing_id)):
            raise ServiceError(404, f"Elementet '{element}' findes ikke i den aktive version af tegningen")

    def set_symbol_description(self, drawing_id: str, element: str, text: Any) -> None:
        """Symbolets forklaring (gemmes ved bindingerne, ikke i tegningen — kan ændres uden ny version)."""
        if not isinstance(text, str):
            raise ServiceError(400, "Forklaringen skal være tekst")
        text = " ".join(text.split()) if "\n" not in text else "\n".join(" ".join(l.split()) for l in text.strip().splitlines())
        if len(text) > 500:
            raise ServiceError(400, "Forklaringen må højst være 500 tegn")
        self._symbol_element(drawing_id, element)
        self.db.set_symbol_description(drawing_id, element, text)

    # ----------------------------------------------------------------- visning

    def stamp(self, drawing_id: str) -> tuple[Any, ...]:
        """Hvad den aktive tegnings beregnede bindinger afhænger af: konfigurationens skrivetæller og SVG-filens stempel.
        Er stemplet uændret, er en gemt beregning stadig rigtig (v4.12.0)."""
        d = self.db.get_drawing(drawing_id)
        return (self.db.config_gen, self.files.stamp(drawing_id, d["active_version"]) if d else None)

    def effective_bindings(self, drawing_id: str) -> list[dict[str, Any]]:
        """Eksplicitte + automatiske bindinger for den aktive version (uden forældreløse). Gemmes, til konfigurationen eller
        tegningen ændres: en begrænset bruger udløser den ved hvert kald, hvert 10. sekund pr. live-forbindelse (v4.12.0).
        Svaret må kun læses (dets ordbøger deles)."""
        stamp = self.stamp(drawing_id)
        hit = self._eff.get(drawing_id)
        if hit is not None and hit[0] == stamp:
            self.cache_stats["hits"] += 1
            return list(hit[1])
        self.cache_stats["misses"] += 1
        # Stemplet er taget FØR beregningen: skrives der imens, er det gamle stempel i cachen, og næste kald beregner forfra
        result = self._compute(drawing_id)[2]
        if len(self._eff) >= CACHE_MAX:     # slettede tegninger efterlader poster: hold størrelsen nede
            self._eff.clear()
        self._eff[drawing_id] = (stamp, result)
        return list(result)

    def view(self, drawing_id: str, visible_drawings: set[str] | None = None) -> dict[str, Any]:
        """Alt Overview behøver: SVG, effektive bindinger (eksplicitte + auto) og tag-metadata.
        `visible_drawings`: "gå til"-bindinger til tegninger brugeren ikke må se, fjernes."""
        drawing, svg, effective, orphans, tags = self._compute(drawing_id)
        if visible_drawings is not None:
            effective = [b for b in effective
                         if b["anim"] != "click:goto" or b["params"].get("drawing") in visible_drawings]
        used = sorted({t for b in effective for t in binding_tags(b)})
        meta = {n: self._meta(tags[n]) for n in used if n in tags}
        pins = self.db.symbol_pin_keys()
        index = index_svg(svg)
        configured = {r["element"]: symbol_view(drawing_id, r["element"], r["config"], (drawing_id, r["element"]) in pins)
                      for r in self.db.list_symbol_configs(drawing_id) if r["element"] in index}
        for v in configured.values():
            for name in [v.get("fault"), v.get("tag"), *(st["tag"] for st in v.get("signal_tags") or []), *((v.get("chart") or {}).get("tags") or [])]:
                if name and name in tags and name not in meta:
                    meta[name] = self._meta(tags[name])
        return {"id": drawing["id"], "name": drawing["name"], "version": drawing["active_version"],
                "disabled": bool(drawing["disabled"]), "svg": svg, "bindings": effective, "orphaned_bindings": sorted(set(orphans)), "tags": meta,
                "symbols": self.db.list_symbol_meta(drawing_id), "symbol_config": configured}

    def _compute(self, drawing_id: str) -> tuple[dict[str, Any], str, list[dict[str, Any]], list[str], dict[str, Any]]:
        drawing = self._require(drawing_id)
        svg = self.svg(drawing_id)
        index = index_svg(svg)
        tags = {t["name"]: t for t in self.db.list_tags()}

        effective: list[dict[str, Any]] = []
        orphans: list[str] = []
        explicit_elements: set[str] = set()
        configs = {r["element"]: r["config"] for r in self.db.list_symbol_configs(drawing_id) if r["element"] in index}
        # Symbolstandard (v5.1.0: den eneste model): et bibliotekssymbol sættes op i guiden. Bindinger og automatik på dets rod
        # og dele bruges ikke — kun "Gå til tegning" på roden.
        roots = set(symbol_roots(svg)) | set(configs)
        covered = subtree_ids(svg, roots)
        for b in self.db.list_bindings(drawing_id):
            explicit_elements.add(b["element"])
            if b["element"] not in index:
                orphans.append(b["element"])
                continue
            goto_ok = b["anim"] == "click:goto" and b["element"] in roots and configs.get(b["element"], {}).get("op", "view") == "view"
            if b["element"] in covered and not goto_ok:
                continue
            effective.append({**b, "source": "explicit"})

        for element, (el_tag, label) in index.items():
            if element in explicit_elements or element in covered:
                continue
            name = element if element in tags else label if label in tags else None
            if name is None:
                continue
            auto = auto_binding(el_tag, {"name": name, "is_bool": self._is_bool(tags[name])})
            if auto is not None:
                effective.append({"element": element, "position": 0, **auto, "source": "auto"})
        for element, cfg in configs.items():
            effective.extend(config_bindings(drawing_id, element, cfg, covered))
        effective.extend(self._group_bindings(drawing_id, svg, index))
        flow_defs = merged_flow_defs(self.db.list_symbol_flow())
        # tilstandenes udseende (v6.7.0, design B): typens, med symbolets afvigelser — egne animationer vinder (`taken`)
        stated = {e: c for e, c in configs.items() if c.get("op") == "positions" and any(p.get("state") for p in c.get("positions", []))}
        if stated:
            try:
                taken = {(b["element"], b["anim"]) for b in effective}
                subs = subtree_map(svg, set(stated))
                for element, cfg in stated.items():
                    effective.extend(state_look_bindings(drawing_id, element, cfg, flow_defs.get(cfg.get("type") or ""),
                                                         subs.get(element, set()), taken))
            except Exception:
                log.exception("Tilstandenes udseende på %s kunne ikke beregnes", drawing_id)
        # portfarver ud fra ventilernes åbne veje (v6.3.0) — aldrig oven på en animation af samme slags på delen
        colored = {e: c for e, c in configs.items() if (c.get("flow") or {}).get("port_colors")}
        if colored:
            try:
                taken = {(b["element"], b["anim"]) for b in effective}
                subs = subtree_map(svg, set(colored))
                for element, cfg in colored.items():
                    effective.extend(port_color_bindings(drawing_id, element, cfg, flow_defs.get(cfg.get("type") or ""),
                                                         subs.get(element, set()), taken))
            except Exception:
                log.exception("Portfarverne på %s kunne ikke beregnes", drawing_id)
        # forbindelsesgrupperne (v6.1.0): det beregnede flow på rør og rørstykker — aldrig oven på en anden animation af samme slags
        flows = [c.get("flow") or {} for c in configs.values()]
        caps = [int(f.get("capacity") or 0) for f in flows if f.get("pump")]
        try:   # pumper efter typen med positioner (v6.8.4/v6.8.7, flow_calc.type_pumps): også de giver standardgruppens løbelys
            caps += [int((flow_defs.get(s["type"]) or {}).get("capacity") or 100) for s in named_symbols(svg)
                     if kind_of(flow_defs, s["type"] or "") == "pump" and not (configs.get(s["id"]) or {}).get("flow")
                     and (configs.get(s["id"]) or {}).get("op") == "positions"]
        except Exception:
            log.exception("Pumperne efter typen på %s kunne ikke findes", drawing_id)
        # v6.8.7: uden bundne forbindelser kan der ikke beregnes flow — så heller ingen standardgruppe (rørene beholder deres udseende)
        if "data-hv-links" not in svg:
            caps = []
        try:
            effective.extend(group_bindings(drawing_id, connection_kinds(svg, piece_types(flow_defs)), self.db.list_connection_groups(drawing_id),
                                            float(max(caps) if caps else 100), {(b["element"], b["anim"]) for b in effective}, bool(caps)))
        except Exception:
            log.exception("Forbindelsesgrupperne på %s kunne ikke beregnes", drawing_id)
        return drawing, svg, effective, orphans, tags

    def _group_bindings(self, drawing_id: str, svg: str, index: dict[str, Any]) -> list[dict[str, Any]]:
        """Animationer ejet af symbolgrupper (v0.131.0): lægges efter symbolets egne, i gruppernes rækkefølge, så de gælder
        samtidig; flere af samme slags på samme del afgøres af den eksisterende prioritetsregel (canvas.ts)."""
        out: list[dict[str, Any]] = []
        order: dict[int, int] = {}
        rows = [r for r in self.db.list_group_anims(drawing_id) if r["element"] in index]
        subtrees = subtree_map(svg, {r["element"] for r in rows})   # ÉN gennemgang af tegningen (ikke én pr. række)
        for row in rows:
            gi = order.setdefault(row["group_id"], len(order))
            parts = subtrees.get(row["element"], set())
            for b in config_bindings(drawing_id, row["element"], {"anims": row["anims"]}, parts):
                out.append({**b, "position": 2000 + gi * 100 + (b["position"] - 1000), "source": "group",
                            "group": row["group_id"], "group_name": row["group_name"]})
        return out

    def _meta(self, tag: dict[str, Any]) -> dict[str, Any]:
        """Det Overview behøver om et tag — også til setpunkt-dialogen."""
        try:
            source = parse_source(tag["source"])
            kind, datatype = source.kind, source.datatype
        except TagSourceError:
            kind, datatype = "?", "?"
        return {"unit": tag["unit"], "decimals": tag["decimals"], "description": tag["description"],
                "plc": tag["plc"], "writable": tag["writable"], "min": tag["min"], "max": tag["max"],
                "confirm_write": tag["confirm_write"], "kind": kind, "datatype": datatype,
                "is_bool": self._is_bool(tag)}

    def _is_bool(self, tag: dict[str, Any]) -> bool:
        try:
            source = parse_source(tag["source"])
        except TagSourceError:
            return False
        if source.datatype == "bool":
            return True
        return isinstance(self.cache.get(tag["name"]).value, bool)  # ST-variabler: kendes først fra live-værdien

