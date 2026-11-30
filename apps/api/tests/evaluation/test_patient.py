"""PatientRouter: a rate-limited call waits and is retried by itself, the rest of the run is
untouched, and the waits are bounded."""

import pytest
from pydantic import BaseModel
from scripts.evaluation.patient import ERROR_WAIT_S, PatientRouter, limited

from holdsup.router import RouterError, Use
from holdsup.router.errors import ProviderRejected, RateLimited
from tests.router.fakes import FakeClient, FakeClock, config, provider

MSG = [{"role": "user", "content": "x"}]


class Out(BaseModel):
    ok: bool


def make(
    **kw: float,
) -> tuple[PatientRouter, FakeClient, FakeClock, list[float]]:
    client, clock, waits = FakeClient(), FakeClock(), []

    async def wait(seconds: float) -> None:
        waits.append(seconds)
        clock.advance(seconds)

    router = PatientRouter(config(provider("a")), client, clock=clock, wait=wait, **kw)  # type: ignore[arg-type]
    return router, client, clock, waits


async def test_a_rate_limited_call_waits_and_is_retried() -> None:
    router, client, _, waits = make()
    client.script("a", [RateLimited(retry_after_s=5)])

    result = await router.complete("extract", MSG, use=Use.LIVE, schema=Out)  # type: ignore[arg-type]

    assert result.provider == "a" and client.called() == ["a", "a"]
    assert waits == [6.0]


async def test_a_wait_over_the_cap_is_not_waited_for() -> None:
    router, client, _, waits = make(max_wait_s=90)
    client.script("a", [RateLimited(retry_after_s=3600, daily=True)])

    with pytest.raises(RouterError):
        await router.complete("extract", MSG, use=Use.LIVE, schema=Out)  # type: ignore[arg-type]

    assert waits == [] and client.called() == ["a"]


async def test_the_run_waits_no_longer_than_its_budget() -> None:
    router, client, _, waits = make(budget_s=10)
    client.script("a", [RateLimited(retry_after_s=5)] * 5)

    with pytest.raises(RouterError):
        await router.complete("extract", MSG, use=Use.LIVE, schema=Out)  # type: ignore[arg-type]

    assert waits == [6.0] and router.budget_left_s == 4.0


async def test_a_call_gives_up_after_its_retries() -> None:
    router, client, _, waits = make(call_retries=2)
    client.script("a", [RateLimited(retry_after_s=1)] * 9)

    with pytest.raises(RouterError):
        await router.complete("extract", MSG, use=Use.LIVE, schema=Out)  # type: ignore[arg-type]

    assert len(waits) == 2


async def test_without_a_fallback_an_error_is_asked_of_the_same_model_again() -> None:
    """A rejected request names no wait; in a run with no fallback it is tried again shortly."""
    router, client, _, waits = make(error_retries=2)
    client.script("a", [ProviderRejected("HTTP 400: tool_use_failed")])

    result = await router.complete("extract", MSG, use=Use.LIVE, schema=Out)  # type: ignore[arg-type]

    assert result.provider == "a" and client.called() == ["a", "a"]
    assert waits == [ERROR_WAIT_S]


async def test_error_retries_are_capped_and_off_by_default() -> None:
    router, client, _, waits = make(error_retries=2)
    client.script("a", [ProviderRejected("HTTP 400")] * 9)
    with pytest.raises(RouterError):
        await router.complete("extract", MSG, use=Use.LIVE, schema=Out)  # type: ignore[arg-type]
    assert client.called() == ["a", "a", "a"] and waits == [ERROR_WAIT_S] * 2

    router, client, _, waits = make()  # a run with fallbacks: the router already moved on
    client.script("a", [ProviderRejected("HTTP 400")])
    with pytest.raises(RouterError):
        await router.complete("extract", MSG, use=Use.LIVE, schema=Out)  # type: ignore[arg-type]
    assert client.called() == ["a"] and waits == []


async def test_the_breaker_a_rejected_request_opens_is_not_waited_out() -> None:
    """A third rejection opens the breaker for a minute and the router names that wait; it is
    the request that fails, so the run moves on instead of asking again every minute."""
    router, client, _, waits = make(error_retries=2)
    client.script("a", [ProviderRejected("HTTP 400: attempted to call tool 'JSON'")] * 9)

    with pytest.raises(RouterError) as raised:
        await router.complete("extract", MSG, use=Use.LIVE, schema=Out)  # type: ignore[arg-type]

    assert raised.value.retry_after_s is not None and raised.value.attempts == ["a:rejected"]
    assert client.called() == ["a", "a", "a"] and waits == [ERROR_WAIT_S] * 2
    assert router.budget_left_s == 600.0 - 2 * ERROR_WAIT_S


@pytest.mark.parametrize(
    ("attempts", "wait", "expected"),
    [
        (["a:rate_limited"], 5.0, True),
        ([], 30.0, True),  # every provider cooling down: none was asked
        (["a:rate_limited", "b:rejected"], 5.0, True),
        (["a:rejected"], 60.0, False),  # the breaker's wait
        (["a:timeout"], 60.0, False),
        (["a:rate_limited"], None, False),
    ],
)
def test_only_a_rate_limit_is_worth_waiting_for(
    attempts: list[str], wait: float | None, expected: bool
) -> None:
    assert limited(RouterError(step="x", attempts=attempts, retry_after_s=wait)) is expected
