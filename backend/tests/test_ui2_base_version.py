"""UI-2: `base_version` ved gem af en tegningsversion — 409 når nogen anden har gemt en nyere version siden redigeringen startede."""

from __future__ import annotations

from tests.test_updates import api  # noqa: F401

SVG = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><rect id="Tank" width="5" height="5"/></svg>'


def _new(api) -> str:
    return api.post("/api/drawings", json={"name": "Hoved", "svg": SVG}).json()["drawing"]["id"]


def _save(api, did: str, **extra):
    return api.post(f"/api/drawings/{did}/versions", json={"svg": SVG, "activate": False, **extra})


def _versions(api, did: str) -> list[int]:
    return [v["version"] for v in api.get(f"/api/drawings/{did}").json()["versions"]]


def test_uden_base_version_gemmer_som_for(api):
    did = _new(api)
    assert _save(api, did).status_code == 201
    assert _save(api, did).status_code == 201
    assert _versions(api, did) == [3, 2, 1]


def test_base_version_er_den_nyeste_gemmer(api):
    did = _new(api)
    r = _save(api, did, base_version=1)
    assert r.status_code == 201 and r.json()["version"] == 2
    # efter eget gem er den nye version basis
    assert _save(api, did, base_version=2).status_code == 201


def test_forældet_base_version_giver_409_med_specifik_tekst_og_gemmer_intet(api):
    did = _new(api)
    assert _save(api, did, base_version=1).status_code == 201     # "en anden" gemmer v2
    r = _save(api, did, base_version=1)                           # min fane startede fra v1
    assert r.status_code == 409
    body = r.json()
    assert body["conflict"] is True and body["latest_version"] == 2
    assert body["latest_by"] == "admin"
    assert "ændret af admin kl." in body["error"] and "siden du åbnede den" in body["error"]
    assert _versions(api, did) == [2, 1]                          # intet er skrevet
    # "Gem alligevel": uden base_version
    assert _save(api, did).status_code == 201
    assert _versions(api, did) == [3, 2, 1]


def test_konflikt_ændrer_ikke_den_aktive_version(api):
    did = _new(api)
    _save(api, did, base_version=1, activate=False)
    assert _save(api, did, base_version=1, activate=True).status_code == 409
    assert api.get(f"/api/drawings/{did}").json()["active_version"] == 1


def test_ugyldig_base_version_afvises(api):
    did = _new(api)
    assert _save(api, did, base_version=-1).status_code == 422


def test_udgivelse_efter_en_tilbagerulning_giver_409_uden_at_gemme(api):
    did = _new(api)                                                 # v1 udgivet
    assert _save(api, did, activate=True).status_code == 201        # v2 udgivet
    assert api.patch(f"/api/drawings/{did}", json={"active_version": 1}).status_code == 200   # "en anden" ruller tilbage til v1
    # min fane startede da v2 var udgivet og v2 nyeste: kun den udgivne version er skiftet
    r = _save(api, did, activate=True, base_version=2, base_active=2)
    assert r.status_code == 409
    body = r.json()
    assert body["conflict"] is True and body["kind"] == "active" and body["active_version"] == 1
    assert body["latest_by"] == "admin" and "udgivne version" in body["error"]
    assert _versions(api, did) == [2, 1]
    assert api.get(f"/api/drawings/{did}").json()["active_version"] == 1
    # gem som kladde (activate=false) ignorerer base_active: det rører ikke den udgivne version
    assert _save(api, did, activate=False, base_version=2, base_active=2).status_code == 201
    # uændret udgivet version: udgivelsen går igennem
    assert _save(api, did, activate=True, base_version=3, base_active=1).status_code == 201
    assert api.get(f"/api/drawings/{did}").json()["active_version"] == 4


def test_konflikttekst_uden_navn_og_tidspunkt(api):
    """latest_by None (audit-loggen har ingen post for versionen) og intet tidspunkt: teksten er stadig brugbar."""
    from app.services.errors import ServiceError
    from app.storage.db import VersionConflict

    did = _new(api)
    svc = api.app.state.drawing_service
    err = svc._conflict(did, VersionConflict(7, None))
    assert isinstance(err, ServiceError) and err.status == 409
    assert err.extra["latest_by"] is None and err.extra["latest_at"] is None and err.extra["kind"] == "version"
    assert " af " not in err.message and " kl. " not in err.message and "version 7 findes nu" in err.message
    err2 = svc._conflict(did, VersionConflict(7, None, kind="active", active=3))
    assert err2.extra["active_version"] == 3 and err2.extra["latest_by"] is None and "version 3 er nu udgivet" in err2.message
