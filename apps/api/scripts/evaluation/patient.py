"""A router that waits out a rate limit and retries the one call that hit it.

An evaluation run sends a few hundred calls through free-tier providers in minutes, so rate
limits are expected, not exceptional. The production router answers a limit by failing over and,
when every provider is cooling down, by raising RouterError with the shortest wait. Retrying the
whole text after that (the earlier fix) re-runs the steps that had already worked and spends the
per-minute budget again; waiting here resumes at the step that failed.

A wait over `max_wait_s` (a daily quota) is not waited for, and the run as a whole waits at most
`budget_s`: past that the error is raised and the text is recorded as not run.

A run with no fallback (the gate's first choices, or one provider) also gets `error_retries`:
an error that names no wait (a rejected request, such as a malformed tool call, or a timeout)
is asked again of the same model after `error_wait_s`. With fallbacks the router sends such a
call to the next model; with none, one bad reply would otherwise cost the whole text.

Only a rate limit is waited out past those retries. A model that keeps rejecting a request
(Groq's GPT-OSS 120B sometimes calls a tool named "JSON" that it was not given, several times
running) opens the router's breaker, and the breaker names a wait like a limit does; waiting
it out, as a limit, asked the same request again every minute and spent the run's whole budget
on one text.
"""

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from openai.types.chat import ChatCompletionMessageParam
from pydantic import BaseModel

from holdsup.router import Router, RouterError, RouterResult, Use
from holdsup.router.client import SupportsChat
from holdsup.router.config import RouterConfig

MAX_WAIT_S = 90.0
BUDGET_S = 600.0
CALL_RETRIES = 8
ERROR_RETRIES = 2  # for a run with no fallback
ERROR_WAIT_S = 5.0

Progress = Callable[[str], None]


class PatientRouter(Router):
    def __init__(
        self,
        config: RouterConfig,
        client: SupportsChat,
        *,
        max_wait_s: float = MAX_WAIT_S,
        budget_s: float = BUDGET_S,
        call_retries: int = CALL_RETRIES,
        error_retries: int = 0,
        error_wait_s: float = ERROR_WAIT_S,
        wait: Callable[[float], Awaitable[None]] = asyncio.sleep,
        progress: Progress = lambda _: None,
        **kwargs: Any,
    ) -> None:
        super().__init__(config, client, **kwargs)
        self._max_wait_s = max_wait_s
        self._call_retries = call_retries
        self._error_retries = error_retries
        self._error_wait_s = error_wait_s
        self._wait = wait
        self._progress = progress
        self.budget_left_s = budget_s

    async def complete(
        self,
        step: str,
        messages: Sequence[ChatCompletionMessageParam],
        *,
        use: Use,
        schema: type[BaseModel] | None = None,
        **kwargs: Any,
    ) -> RouterResult[Any]:
        errors = 0
        for attempt in range(self._call_retries + 1):
            try:
                return await super().complete(step, messages, use=use, schema=schema, **kwargs)
            except RouterError as exc:
                wait = exc.retry_after_s
                if wait is not None and wait > self._max_wait_s:
                    raise
                if not limited(exc):
                    if errors >= self._error_retries:
                        raise
                    errors += 1
                    seconds = self._error_wait_s if wait is None else wait + 1.0
                else:
                    seconds = (wait or 0.0) + 1.0
                if attempt == self._call_retries or seconds > self.budget_left_s:
                    raise
                self.budget_left_s -= seconds
                self._progress(f"  waiting {seconds:.0f}s at {step!r} ({attempt + 1})")
                await self._wait(seconds)
        raise AssertionError("unreachable")  # pragma: no cover


def limited(exc: RouterError) -> bool:
    """Whether a rate limit stopped the call, so waiting is worth it: a provider answered with
    one, or every provider was still cooling down and none was asked. A wait after rejections or
    timeouts alone is the breaker's."""
    if exc.retry_after_s is None:
        return False
    return not exc.attempts or any(a.endswith(":rate_limited") for a in exc.attempts)
