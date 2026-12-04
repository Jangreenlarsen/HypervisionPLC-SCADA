"""QA-6 (Q-12, Q-13): db.py og symbols.py er delt i moduler — det offentlige import-sted er uændret, og værktøjet finder stadig skemaversionen."""
from __future__ import annotations

from pathlib import Path

from app import tool
from app.storage import db as db_mod
from app.storage import db_schema

ROOT = Path(__file__).resolve().parents[2]


def test_release_schema_reads_db_schema_py_and_falls_back_to_db_py(tmp_path):
    storage = tmp_path / "backend" / "app" / "storage"
    storage.mkdir(parents=True)
    assert tool.release_schema(tmp_path) is None
    (storage / "db.py").write_text("SCHEMA_VERSION = 17   # før QA-6\n", encoding="utf-8")
    assert tool.release_schema(tmp_path) == 17
    (storage / "db_schema.py").write_text("SCHEMA_VERSION = 26   # efter QA-6\n", encoding="utf-8")
    assert tool.release_schema(tmp_path) == 26                      # db_schema.py først
    (storage / "db_schema.py").write_text("# uden tal\n", encoding="utf-8")
    assert tool.release_schema(tmp_path) == 17                      # ellers den gamle placering


def test_release_schema_of_this_checkout_matches_the_code():
    assert tool.release_schema(ROOT) == db_mod.SCHEMA_VERSION == db_schema.SCHEMA_VERSION


def test_database_facade_exports_the_names_the_rest_of_the_code_imports():
    for name in ("Database", "SCHEMA_VERSION", "_SCHEMA", "SchemaTooNew", "TransactionLost", "VersionConflict", "Catalog", "TAG_FIELDS",
                 "check_schema_not_newer", "read_schema_version", "schema_too_new_text", "quick_check", "prefix_range", "search_text",
                 "_ro_connect"):
        assert hasattr(db_mod, name), name


def test_symbols_facade_exports_the_public_names():
    from app.services import symbols
    for name in ("SymbolService", "SymbolConfig", "validate_config", "config_tags", "POS", "ON", "DEFAULT_ON", "DEFAULT_OFF", "write_plan",
                 "positions_between", "signal_tags", "symbol_view", "map_config", "targets", "_TagInfo", "MAX_ANIMS", "ALARM_REF"):
        assert hasattr(symbols, name), name
