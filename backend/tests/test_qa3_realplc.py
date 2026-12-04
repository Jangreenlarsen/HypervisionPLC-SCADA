"""QA-3: røgtest mod en RIGTIG PLC (fx demo-PLC'en) — udelukkende læsning, kun gennem PLC-klienten (app/plc).

Udeladt som standard (addopts `-m "not realplc"` i pytest.ini) og springes over uden miljøvariablerne:
    SCADA_REALPLC_URL    fx http://10.1.1.34
    SCADA_REALPLC_TOKEN  Bearer-token til en eksisterende session på PLC'en
Valgfrit (kun hvis tokenet er udløbet, så klienten kan logge ind igen): SCADA_REALPLC_USER og SCADA_REALPLC_PASSWORD.
Kør:  cd backend && PYTHONIOENCODING=utf-8 SCADA_REALPLC_URL=... SCADA_REALPLC_TOKEN=... .venv/Scripts/python.exe -m pytest -m realplc -n0

Sikkerhed: en vagt i testen fejler, hvis klienten sender andet end GET (ingen skrivninger, ingen logout — logout ville
tilbagekalde tokenet). Tokenet skrives aldrig ud i testens output.
"""

import os

import pytest

from app.plc.client import PlcClient
from app.plc.errors import PlcError

URL = os.environ.get("SCADA_REALPLC_URL", "").strip()
TOKEN = os.environ.get("SCADA_REALPLC_TOKEN", "").strip()

pytestmark = [
    pytest.mark.realplc,
    pytest.mark.anyio,
    pytest.mark.skipif(not (URL and TOKEN), reason="SCADA_REALPLC_URL og SCADA_REALPLC_TOKEN er ikke sat"),
]


@pytest.fixture
async def plc():
    client = PlcClient(URL, os.environ.get("SCADA_REALPLC_USER", "unused"), os.environ.get("SCADA_REALPLC_PASSWORD", "unused"),
                       rate=2, burst=2, timeout=10.0, verify_tls=False, name="realplc")
    client._token = TOKEN              # genbrug den eksisterende session i stedet for et nyt login
    methods: list[str] = []
    original = client._send

    async def guarded(method, path, **kw):
        methods.append(method)
        assert method == "GET", f"realplc-testen må kun læse, men sendte {method} {path}"
        return await original(method, path, **kw)

    client._send = guarded             # type: ignore[method-assign]
    client.sent_methods = methods      # type: ignore[attr-defined]
    try:
        yield client
    finally:
        await client.close()           # bevidst IKKE logout


async def test_read_holding_registers(plc):
    values = await plc.read_bulk("hr", 0, 10)
    assert len(values) == 10 and sorted(values) == list(range(10))
    assert all(isinstance(v, int) for v in values.values())


async def test_read_coils_and_discrete_inputs(plc):
    coils = await plc.read_bulk("coil", 0, 8)
    di = await plc.read_bulk("di", 0, 8)
    assert set(coils.values()) <= {0, 1} and set(di.values()) <= {0, 1}
    assert len(coils) == 8 and len(di) == 8


async def test_ntp_status_and_sse_info(plc):
    ntp = await plc.get_ntp()
    assert ntp is not None
    info = await plc.sse_status()
    assert "sse_enabled" in info


async def test_logic_programs_and_bindings_are_lists(plc):
    assert isinstance(await plc.logic_programs(), list)
    assert isinstance(await plc.logic_globals(), list)
    assert isinstance(await plc.bindings(), list)


async def test_bad_range_is_rejected_locally_without_a_request(plc):
    with pytest.raises(ValueError):
        await plc.read_bulk("hr", 0, 100000)
    assert plc.sent_methods == []      # afvist af klienten, intet sendt til PLC'en


async def test_unknown_path_gives_plc_error_not_crash(plc):
    with pytest.raises(PlcError):
        await plc.request("GET", "/api/denne-sti-findes-ikke")
    assert set(plc.sent_methods) == {"GET"}
