"""QA-3: token bucket (app/plc/ratelimit.py) — alle grene med falsk ur (ingen reel ventetid)."""

import asyncio
import types

import pytest

from app.plc import ratelimit

pytestmark = pytest.mark.anyio


class FakeClock:
    """Erstatter time.monotonic og asyncio.sleep i modulet: sleep rykker uret frem i stedet for at vente."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    async def sleep(self, delay: float) -> None:
        self.sleeps.append(delay)
        if len(self.sleeps) > 10_000:   # værn mod uendelig løkke i testen
            raise RuntimeError("for mange sleeps")
        self.now += max(delay, 1e-9)   # det rigtige ur rykker altid; undgår at et flydende-komma-rest hænger testen
        await asyncio.sleep(0)   # giv andre tasks chancen, som en rigtig sleep

    def install(self, monkeypatch) -> None:
        monkeypatch.setattr(ratelimit, "time", types.SimpleNamespace(monotonic=self.monotonic))
        monkeypatch.setattr(ratelimit, "asyncio", types.SimpleNamespace(Lock=asyncio.Lock, sleep=self.sleep))


@pytest.fixture
def clock(monkeypatch) -> FakeClock:
    c = FakeClock()
    c.install(monkeypatch)
    return c


@pytest.mark.parametrize("rate,burst", [(0, 1), (-1, 1), (5, 0), (5, -3), (0, 0)])
def test_invalid_parameters_rejected(rate, burst):
    with pytest.raises(ValueError):
        ratelimit.TokenBucket(rate, burst)


def test_minimal_valid_parameters_accepted():
    bucket = ratelimit.TokenBucket(0.001, 1)
    assert bucket.rate == 0.001 and bucket.burst == 1


async def test_burst_is_available_immediately(clock):
    bucket = ratelimit.TokenBucket(5, 3)
    for _ in range(3):
        await bucket.acquire()
    assert clock.sleeps == []          # hele burst uden ventetid
    assert clock.now == 0.0


async def test_exceeding_burst_waits_for_refill(clock):
    bucket = ratelimit.TokenBucket(5, 2)
    await bucket.acquire()
    await bucket.acquire()
    await bucket.acquire()             # tredje kræver 1 token = 0,2 s ved 5/s
    assert len(clock.sleeps) == 1
    assert clock.sleeps[0] == pytest.approx(0.2)
    assert clock.now == pytest.approx(0.2)


async def test_steady_state_rate_matches_configured_rate(clock):
    bucket = ratelimit.TokenBucket(8, 1)
    start = clock.now
    for _ in range(21):                # 1 gratis + 20 ventende → 20 / 8 = 2,5 s
        await bucket.acquire()
    assert clock.now - start == pytest.approx(2.5)


async def test_window_refill_over_time(clock):
    bucket = ratelimit.TokenBucket(4, 5)
    for _ in range(5):
        await bucket.acquire()
    clock.now += 0.5                   # 0,5 s * 4/s = 2 tokens
    await bucket.acquire()
    await bucket.acquire()
    assert clock.sleeps == []
    await bucket.acquire()             # tredje kræver ventetid
    assert len(clock.sleeps) == 1


async def test_tokens_never_exceed_burst_after_long_idle(clock):
    bucket = ratelimit.TokenBucket(4, 3)
    for _ in range(3):
        await bucket.acquire()
    clock.now += 4096                  # lang pause fylder kun op til burst, ikke 18000 tokens
    for _ in range(3):
        await bucket.acquire()
    assert clock.sleeps == []
    await bucket.acquire()
    assert len(clock.sleeps) == 1      # det fjerde efter pausen skal vente


async def test_partial_token_waits_only_for_the_missing_fraction(clock):
    bucket = ratelimit.TokenBucket(4, 1)
    await bucket.acquire()
    clock.now += 0.125                 # 0,5 token optjent; mangler 0,5 token = 0,125 s
    await bucket.acquire()
    assert clock.sleeps[0] == pytest.approx(0.125)


async def test_refill_does_not_run_backwards(clock):
    """Hvis uret står stille (to kald i samme øjeblik) tilføjes ingen tokens."""
    bucket = ratelimit.TokenBucket(5, 2)
    await bucket.acquire()
    await bucket.acquire()
    bucket._refill()
    assert bucket._tokens == pytest.approx(0.0)


async def test_concurrent_acquirers_are_serialised_and_all_served(clock):
    bucket = ratelimit.TokenBucket(8, 2)
    done: list[int] = []

    async def worker(i: int) -> None:
        await bucket.acquire()
        done.append(i)

    await asyncio.wait_for(asyncio.gather(*(worker(i) for i in range(12))), timeout=5)
    assert sorted(done) == list(range(12))            # ingen tabt, ingen dublet
    # 2 i burst + 10 ventende ved 8/s = 1,25 s virtuel tid
    assert clock.now == pytest.approx(1.25, abs=1e-6)


async def test_concurrent_acquirers_never_exceed_rate_window(clock):
    """Over ethvert tidsvindue t må antal tilladelser højst være burst + rate * t (ingen over-udlevering)."""
    bucket = ratelimit.TokenBucket(4, 3)
    stamps: list[float] = []

    async def worker() -> None:
        await bucket.acquire()
        stamps.append(clock.now)

    await asyncio.gather(*(worker() for _ in range(20)))
    for i, t0 in enumerate(stamps):
        window = [s for s in stamps if t0 <= s <= t0 + 1.0]
        assert len(window) <= 4 + 3 + 1e-9, (i, window)
    assert len(stamps) == 20


async def test_cancelled_waiter_releases_lock_and_does_not_consume_token(monkeypatch):
    """Et annulleret kald (fx timeout i klienten) må ikke blokere de næste, og må ikke æde et token."""
    gate = asyncio.Event()

    async def blocking_sleep(delay: float) -> None:
        await gate.wait()

    clock = FakeClock()
    monkeypatch.setattr(ratelimit, "time", types.SimpleNamespace(monotonic=clock.monotonic))
    monkeypatch.setattr(ratelimit, "asyncio", types.SimpleNamespace(Lock=asyncio.Lock, sleep=blocking_sleep))
    bucket = ratelimit.TokenBucket(1, 1)
    await bucket.acquire()                                  # tomt
    waiter = asyncio.create_task(bucket.acquire())
    await asyncio.sleep(0.01)
    assert not waiter.done()
    waiter.cancel()
    await asyncio.gather(waiter, return_exceptions=True)
    assert not bucket._lock.locked()                        # låsen frigivet ved annullering
    assert bucket._tokens == pytest.approx(0.0)             # intet token forbrugt af det annullerede kald
    clock.now += 1.0                                        # et token optjent → næste kald går straks igennem
    await asyncio.wait_for(bucket.acquire(), timeout=1)


async def test_real_clock_smoke():
    """Uden falsk ur: burst går straks, og næste kald venter reelt kun kort ved høj rate."""
    bucket = ratelimit.TokenBucket(200, 2)
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    for _ in range(3):
        await bucket.acquire()
    elapsed = loop.time() - t0
    assert 0.003 <= elapsed < 1.0
