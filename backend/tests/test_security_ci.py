"""SIK-13: licenstjek (deploy/check_licenses.py) og udløbstjek af pip-audit-undtagelser (deploy/pip_audit_ignores.py)."""
from __future__ import annotations

import importlib.util
import json
import sys
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy"
SECURITY = ROOT / ".github" / "security"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, DEPLOY / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod  # kræves af @dataclass sammen med `from __future__ import annotations`
    spec.loader.exec_module(mod)
    return mod


lic = _load("check_licenses")
ign = _load("pip_audit_ignores")


def _sbom(*components: dict) -> dict:
    return {"bomFormat": "CycloneDX", "components": list(components)}


def _c(name: str, licenses, version: str = "1.0", group: str | None = None) -> dict:
    c = {"type": "library", "name": name, "version": version}
    if group:
        c["group"] = group
    if licenses is not None:
        c["licenses"] = licenses
    return c


def _id(x: str) -> dict:
    return {"license": {"id": x}}


def _name(x: str) -> dict:
    return {"license": {"name": x}}


def _expr(x: str) -> dict:
    return {"expression": x}


# ------------------------------------------------------------------ allowlist
@pytest.mark.parametrize("spdx", [
    "MIT", "BSD-2-Clause", "BSD-3-Clause", "ISC", "Apache-2.0", "PSF-2.0", "Python-2.0", "LGPL-2.1-or-later", "LGPL-3.0-only",
    "MPL-2.0", "GPL-3.0-only", "AGPL-3.0-or-later", "0BSD", "Unlicense", "CC0-1.0", "BlueOak-1.0.0", "Zlib", "MIT-0", "mit",
    "LGPL-2.1+", "GPL-3.0", "AGPL-3.0+",  # forældede former
])
def test_tilladte_licenser(spdx):
    ok, desc = lic.check_component([_id(spdx)])
    assert ok and desc == spdx


@pytest.mark.parametrize("spdx", ["GPL-2.0-only", "LGPL-2.0-only", "SSPL-1.0", "BUSL-1.1", "CC-BY-NC-4.0", "Proprietary", "LicenseRef-x", "BSD-4-Clause"])
def test_licenser_uden_for_listen_afvises(spdx):
    ok, _ = lic.check_component([_id(spdx)])
    assert not ok


def test_manglende_licens():
    for licenses in (None, [], [{}], [{"license": {}}], [{"license": {"id": "  "}}], [{"license": "MIT"}]):
        assert lic.check_component(licenses) == (False, "(mangler)")


# ------------------------------------------------------------------ SPDX-udtryk
@pytest.mark.parametrize("expr, expected", [
    ("MIT OR GPL-2.0-only", True),             # én gren er nok
    ("GPL-2.0-only OR MIT", True),
    ("MIT AND GPL-2.0-only", False),           # AND kræver begge
    ("MIT AND Apache-2.0", True),
    ("(MPL-2.0 OR Apache-2.0)", True),          # npm skriver udtrykket i parentes
    ("Apache-2.0 OR BSD-3-Clause", True),
    ("GPL-2.0-only OR SSPL-1.0", False),
    ("(MIT OR GPL-2.0-only) AND BSD-3-Clause", True),
    ("(MIT OR GPL-2.0-only) AND SSPL-1.0", False),
    ("MIT OR GPL-2.0-only AND SSPL-1.0", True),   # AND binder stærkere end OR
    ("GPL-2.0-only AND SSPL-1.0 OR MIT", True),
    ("Apache-2.0 WITH LLVM-exception", True),     # WITH: grundlicensen afgør
    ("GPL-2.0-only WITH Classpath-exception-2.0", False),
    ("mit or apache-2.0", True),                  # operatorer og id'er uden hensyn til store/små bogstaver
])
def test_spdx_udtryk(expr, expected):
    assert lic.eval_expression(expr) is expected
    assert lic.check_component([_expr(expr)])[0] is expected


@pytest.mark.parametrize("expr", ["", "MIT OR", "OR MIT", "(MIT", "MIT)", "MIT AND AND ISC", "MIT WITH", "MIT ISC", "()"])
def test_ugyldigt_udtryk_er_ukendt_og_afvises(expr):
    with pytest.raises(ValueError):
        lic.eval_expression(expr)
    assert lic.check_component([_expr(expr)])[0] is False


# ------------------------------------------------------------------ flere poster og navne
def test_id_afgoer_og_classifier_dublet_ignoreres():
    # som PyNaCl/bcrypt: SPDX-id plus den samme licens som classifier-navn
    ok, desc = lic.check_component([_id("Apache-2.0"), _name("License :: OSI Approved :: Apache Software License")])
    assert ok and desc == "Apache-2.0"


def test_alle_id_poster_skal_vaere_tilladt():
    assert lic.check_component([_id("MIT"), _id("GPL-2.0-only")])[0] is False
    assert lic.check_component([_id("MIT"), _expr("GPL-2.0-only")])[0] is False


def test_navne_classifiers_oversaettes():
    assert lic.check_component([_name("License :: OSI Approved :: MIT License")]) == (True, "License :: OSI Approved :: MIT License")
    assert lic.check_component([_name("MIT")])[0] is True                      # fri tekst, der er et SPDX-id
    assert lic.check_component([_name("Apache-2.0 OR MIT")])[0] is True
    assert lic.check_component([_name("License :: OSI Approved :: MIT License"), _name("License :: Other/Proprietary License")])[0] is True


def test_uentydige_navne_afvises():
    # "BSD License" kan være 2-, 3- eller 4-klausul; den uversionerede LGPL-classifier kan være LGPL-2.0 — kræver en undtagelse
    assert lic.check_component([_name("License :: OSI Approved :: BSD License")])[0] is False
    assert lic.check_component([_name("License :: OSI Approved :: GNU Library or Lesser General Public License (LGPL)")])[0] is False
    assert lic.check_component([_name("Proprietary")])[0] is False
    assert lic.check_component([_name("  ")]) == (False, "(mangler)")


# ------------------------------------------------------------------ undtagelser og SBOM
def test_check_sboms_finder_fejl_og_navngiver_dem():
    sboms = [_sbom(_c("ok", [_id("MIT")]), _c("ingen", None, "2.0"), _c("viral", [_id("SSPL-1.0")], "3.0"), _c("uplot", [_id("MIT")], group="@x"))]
    errors, warnings, seen = lic.check_sboms(sboms, {})
    assert len(errors) == 2 and not warnings
    assert any(e.startswith("ingen 2.0: ingen licens") for e in errors)
    assert any(e.startswith("viral 3.0") and "SSPL-1.0" in e for e in errors)
    assert seen["MIT"] == 2 and seen["(mangler)"] == 1


def test_undtagelse_goer_pakken_tilladt_men_kun_for_samme_licens():
    sbom = _sbom(_c("Paramiko", [_name("License :: OSI Approved :: GNU Library or Lesser General Public License (LGPL)")]))
    exc = {"paramiko": ("License :: OSI Approved :: GNU Library or Lesser General Public License (LGPL)", "begrundelse")}
    assert lic.check_sboms([sbom], exc)[0] == []
    # licensen ændres → undtagelsen gælder ikke længere
    ændret = _sbom(_c("paramiko", [_id("GPL-2.0-only")]))
    errors, _, _ = lic.check_sboms([ændret], exc)
    assert len(errors) == 1 and "undtagelsen gælder" in errors[0]


def test_undtagelse_for_manglende_licens_og_ubrugt_undtagelse_advarer():
    sbom = _sbom(_c("@scope/pkg", None), _c("fin", [_id("MIT")]))
    exc = {lic.norm_pkg("@scope/pkg"): ("(mangler)", "x"), "fin": ("(mangler)", "x"), "væk": ("GPL-2.0-only", "x")}
    errors, warnings, _ = lic.check_sboms([sbom], exc)
    assert errors == []
    assert any("'fin'" in w for w in warnings) and any("'væk'" in w for w in warnings)


def test_indlejrede_komponenter_tjekkes():
    sbom = _sbom({**_c("ydre", [_id("MIT")]), "components": [_c("indre", [_id("SSPL-1.0")])]})
    errors, _, _ = lic.check_sboms([sbom], {})
    assert len(errors) == 1 and errors[0].startswith("indre")


def test_load_exceptions(tmp_path):
    f = tmp_path / "e.txt"
    f.write_text("# kommentar\n\nParamiko | LGPL-2.1 | godkendt af Jan, 2026-11-04\n", encoding="utf-8")
    assert lic.load_exceptions(f) == {"paramiko": ("LGPL-2.1", "godkendt af Jan, 2026-11-04")}
    assert lic.load_exceptions(tmp_path / "findes-ikke.txt") == {}
    assert lic.load_exceptions(None) == {}
    for bad in ("pkg | MIT\n", "pkg | | begrundelse\n", "a | b | c | d\n", "pkg | MIT | x\nPkg | MIT | y\n"):
        f.write_text(bad, encoding="utf-8")
        with pytest.raises(ValueError):
            lic.load_exceptions(f)


def test_main_exitkoder(tmp_path, capsys):
    good = tmp_path / "good.json"
    good.write_text(json.dumps(_sbom(_c("a", [_id("MIT")]))), encoding="utf-8")
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(_sbom(_c("b", [_id("SSPL-1.0")]))), encoding="utf-8")
    assert lic.main([str(good)]) == 0
    assert lic.main([str(good), str(bad)]) == 1
    assert "::error::b 1.0" in capsys.readouterr().out
    exc = tmp_path / "exc.txt"
    exc.write_text("b | SSPL-1.0 | test\n", encoding="utf-8")
    assert lic.main(["--exceptions", str(exc), str(good), str(bad)]) == 0
    # ikke-SBOM, manglende fil og ugyldig undtagelsesfil
    junk = tmp_path / "junk.json"
    junk.write_text("[]", encoding="utf-8")
    assert lic.main([str(junk)]) == 2
    assert lic.main([str(tmp_path / "findes-ikke.json")]) == 2
    exc.write_text("ugyldig\n", encoding="utf-8")
    assert lic.main(["--exceptions", str(exc), str(good)]) == 2


def test_projektets_undtagelsesfil_er_gyldig():
    exc = lic.load_exceptions(SECURITY / "license-exceptions.txt")
    assert "paramiko" in exc  # den ene reelle undtagelse (LGPL-classifier uden version)


# ------------------------------------------------------------------ pip-audit-undtagelser (udløb)
TODAY = date(2026, 12, 4)


def test_ignore_parse_og_args():
    items = ign.parse("# c\n\nPYSEC-1 | begrundelse med, komma | 2027-01-31\nGHSA-aaaa-bbbb-cccc | x | 2026-12-31\n")
    assert [i.id for i in items] == ["PYSEC-1", "GHSA-aaaa-bbbb-cccc"]
    assert items[0].reason == "begrundelse med, komma" and items[0].expires == date(2027, 1, 31)
    assert ign.build_args(items) == "--ignore-vuln PYSEC-1 --ignore-vuln GHSA-aaaa-bbbb-cccc"
    assert ign.parse("") == [] and ign.build_args([]) == ""


@pytest.mark.parametrize("line", [
    "PYSEC-1 | x",                       # for få felter
    "PYSEC-1 | | 2027-01-01",            # tom begrundelse
    "PYSEC-1 | x | 31-01-2027",          # forkert datoformat
    "PYSEC-1 | x | 2027-02-30",          # ikke-eksisterende dato
    "PYSEC 1 | x | 2027-01-01",          # ugyldigt ID
    "--ignore-vuln | x | 2027-01-01",    # ID må ikke ligne et flag
    "PYSEC-1 | x | 2027-01-01 | y",
])
def test_ignore_ugyldige_linjer(line):
    with pytest.raises(ValueError):
        ign.parse(line + "\n")


def test_ignore_dublet():
    with pytest.raises(ValueError):
        ign.parse("PYSEC-1 | a | 2027-01-01\npysec-1 | b | 2027-01-01\n")


def test_ignore_udloeb_graense():
    items = ign.parse("A-1 | x | 2026-12-03\nB-2 | x | 2026-12-04\nC-3 | x | 2026-12-05\n")
    assert [i.id for i in ign.expired(items, TODAY)] == ["A-1"]      # på selve datoen gælder den endnu
    assert [i.id for i in ign.expiring_soon(items, TODAY)] == ["B-2", "C-3"]
    assert ign.expiring_soon(ign.parse("D-4 | x | 2026-12-19\nE-5 | x | 2026-12-18\n"), TODAY)[0].id == "E-5"
    assert [i.id for i in ign.expiring_soon(ign.parse("D-4 | x | 2026-12-19\n"), TODAY)] == []


def test_ignore_main_fejler_ved_udloebet_og_giver_ingen_args(tmp_path, capsys):
    f = tmp_path / "ignore.txt"
    f.write_text("PYSEC-1 | x | 2026-12-03\nPYSEC-2 | y | 2027-06-01\n", encoding="utf-8")
    assert ign.main([str(f)], today=TODAY) == 1
    cap = capsys.readouterr()
    assert "udløb 2026-12-03" in cap.err and "PYSEC-1" in cap.err and cap.out == ""
    f.write_text("PYSEC-2 | y | 2027-06-01\n", encoding="utf-8")
    assert ign.main([str(f)], today=TODAY) == 0
    assert capsys.readouterr().out.strip() == "--ignore-vuln PYSEC-2"


def test_ignore_main_ugyldig_fil_og_manglende_fil(tmp_path, capsys):
    f = tmp_path / "ignore.txt"
    f.write_text("skrald\n", encoding="utf-8")
    assert ign.main([str(f)], today=TODAY) == 1
    assert "::error::" in capsys.readouterr().err
    assert ign.main([str(tmp_path / "findes-ikke.txt")], today=TODAY) == 0   # ingen fil = ingen undtagelser
    assert capsys.readouterr().out.strip() == ""
    assert ign.main([], today=TODAY) == 2


def test_projektets_ignore_fil_er_gyldig_og_ikke_udloebet():
    items = ign.parse((SECURITY / "pip-audit-ignore.txt").read_text(encoding="utf-8"), "pip-audit-ignore.txt")
    # Kun formatet kontrolleres her: en udløbet undtagelse skal få CI til at fejle, ikke de lokale tests
    assert all(i.reason and i.expires.year >= 2026 for i in items)
