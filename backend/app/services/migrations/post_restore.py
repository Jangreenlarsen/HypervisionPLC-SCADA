"""Opgraderinger, der køres lige efter en gendannelse af en backup (flyttet fra `api/backup.py`, QA-5: API-laget rører ikke DB)."""
from __future__ import annotations

import logging
from typing import Any

from . import remove_paths, v51_symbols

log = logging.getLogger("scada.backup")


def run(symbols: Any, backups: Any, result: dict[str, Any]) -> dict[str, Any]:
    """Kør symbol-opgraderingen (v5.1.0) og oprydningen efter signalvejene (v6.0.0) på den gendannede database.
    → `result` udvidet med `symbol_migration` / `signal_path_removal`. Gendannelsen ER gennemført: fejl her vises, ændrer intet."""
    db = symbols.db
    # En ældre backup kan have den gamle symbolmodel (før v5.1.0): konvertér den gendannede tegningsopsætning med det samme
    try:
        report = v51_symbols.migrate(db, symbols, backups, True)
        if report:
            result = {**result, "symbol_migration": {"converted": len(report["converted"]), "manual": len(report["manual"])}}
    except Exception as exc:     # opgraderingen af symbolerne prøves igen ved næste opstart
        log.exception("Opgradering v5.1.0 efter gendannelse fejlede")
        db.set_meta(v51_symbols.DONE_KEY, None)
        result = {**result, "symbol_migration": {"error": str(exc)[:200]}}
    try:     # signalvejene er fjernet (v6.0.0-b0395): symboler i backuppen, der læste en vejs eller et symbols signal, står i rapporten
        rep = remove_paths.migrate(db, None, True)
        if rep:
            result = {**result, "signal_path_removal": {"setups": rep["setups"], "readers": len(rep["readers"])}}
    except Exception as exc:
        log.exception("Oprydning efter signalvejene ved gendannelse fejlede")
        result = {**result, "signal_path_removal": {"error": str(exc)[:200]}}
    return result
