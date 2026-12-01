import asyncio
import pathlib

import pytest

from app.aio import wait_for


def test_cancel_is_not_lost_when_the_wait_finishes_at_the_same_time():
    """Det ventede bliver færdigt i samme øjeblik som annulleringen: løkken skal stoppe (ellers hænger nedlukningen)."""
    async def go():
        fut = asyncio.get_running_loop().create_future()
        rounds = {"n": 0}

        async def loop():
            while True:
                rounds["n"] += 1
                await wait_for(fut if rounds["n"] == 1 else asyncio.sleep(10), timeout=10)

        task = asyncio.create_task(loop())
        await asyncio.sleep(0)
        fut.set_result(1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 2)
        assert rounds["n"] == 1

    asyncio.run(go())


def test_timeout_raises_timeout_error():
    async def go():
        with pytest.raises(asyncio.TimeoutError):
            await wait_for(asyncio.sleep(1), 0.01)
        assert await wait_for(asyncio.sleep(0, result=5), 1) == 5

    asyncio.run(go())


def test_app_does_not_use_asyncio_wait_for():
    app = pathlib.Path(__file__).resolve().parents[1] / "app"
    hits = [f"{p.name}:{i}" for p in app.rglob("*.py") if p.name != "aio.py"
            for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1) if "asyncio.wait_for(" in line]
    assert hits == [], hits
