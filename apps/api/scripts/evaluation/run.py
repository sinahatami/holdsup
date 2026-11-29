"""Run benchmark texts through the real pipeline, one at a time, and score each.

One at a time on purpose: the providers are rate-limited, and a model call is attributed to
the step that was running. The ledger (the answer cache) is not used: every text is checked
from scratch, so the figures describe the pipeline, not what happens to be cached.
"""

import asyncio
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx
from pydantic import BaseModel

from holdsup.adapters.cache import CachedFetcher, InMemorySeriesCacheStore
from holdsup.adapters.registry import build_adapters
from holdsup.catalog.embed import default_embedder
from holdsup.catalog.index import InMemoryIndex
from holdsup.catalog.schema import Catalog
from holdsup.catalog.search import CatalogSearch, vector_search
from holdsup.config import get_settings
from holdsup.ml.confidence import load_confidence
from holdsup.ml.reranker import load_reranker
from holdsup.pipeline.result import PipelineOutput
from holdsup.pipeline.run import Pipeline
from holdsup.router import RouterConfig, RouterError, Use
from holdsup.router.client import OpenAICompatibleClient, SupportsChat
from holdsup.verdict import Tolerances
from scripts.evaluation.benchmark import BenchmarkText
from scripts.evaluation.meter import (
    Call,
    CountingAdapter,
    CountingFetcher,
    Meter,
    MeteredClient,
)
from scripts.evaluation.patient import ERROR_RETRIES, PatientRouter
from scripts.evaluation.score import TOP_K, TextOutcome, not_run, score_text


def only_provider(config: RouterConfig, name: str) -> RouterConfig:
    """The same config with every step served by `name` alone: a per-provider run measures
    that provider's models, with no failing over to a better one. Raises KeyError if the
    provider is unknown."""
    config.provider(name)
    return config.model_copy(update={"steps": {step: (name,) for step in config.steps}})


def first_choices(config: RouterConfig, use: Use) -> RouterConfig:
    """The same config with each step served by its first choice alone: the first provider in
    its list that serves `use`, the model the site asks first. A gate or baseline run measures
    those models, and a free tier's per-minute limits used to turn them away within a few texts,
    so fallback models answered and the run could not be judged. With no fallback, a rate limit
    reaches the PatientRouter, which waits it out and asks the same model again. A step that no
    provider serves keeps its list (the router refuses it as before)."""
    steps: dict[str, tuple[str, ...]] = {}
    for step, names in config.steps.items():
        served = [n for n in names if config.provider(n).serves(use)]
        steps[step] = tuple(served[:1]) or names
    return config.model_copy(update={"steps": steps})


def has_fallbacks(config: RouterConfig) -> bool:
    """Whether some step can fail over to another provider (an ordinary run), or none can (the
    gate's first choices, or one provider for every step)."""
    return any(len(names) > 1 for names in config.steps.values())


# Wraps the providers' client before the meter does (replay.py: answer from saved replies).
ClientWrap = Callable[[SupportsChat], SupportsChat]


def unwrapped(client: SupportsChat) -> SupportsChat:
    return client


@dataclass
class Rig:
    """Everything a run needs, built once."""

    pipeline: Pipeline
    search: CatalogSearch
    meter: Meter


@asynccontextmanager
async def live_rig(
    catalog: Catalog,
    config: RouterConfig,
    tolerances: Tolerances,
    use: Use,
    wrap: ClientWrap = unwrapped,
) -> AsyncIterator[Rig]:  # pragma: no cover (live providers, live sources, the embedding model)
    """The real pipeline: live providers, live sources (cached in memory for the run) and the
    catalog in an in-memory index, so a run needs no database. The pinned reranker is
    required (`make reranker-fetch`): without it a run would measure another pipeline."""
    embedder = default_embedder(get_settings().fastembed_cache_path)
    reranker = load_reranker(get_settings().reranker_dir)
    meter = Meter()
    async with httpx.AsyncClient(timeout=30.0) as http:
        adapters = {
            name: CountingAdapter(adapter, meter) for name, adapter in build_adapters(http).items()
        }
        fetcher = CountingFetcher(CachedFetcher(adapters, InMemorySeriesCacheStore()), meter)
        search = vector_search(InMemoryIndex.build(catalog.indicators, embedder).search, embedder)
        pipeline = Pipeline(
            router=PatientRouter(
                config,
                MeteredClient(wrap(OpenAICompatibleClient()), meter),
                error_retries=0 if has_fallbacks(config) else ERROR_RETRIES,
                progress=lambda line: print(line, file=sys.stderr),
            ),
            catalog=catalog,
            search=search,
            fetcher=fetcher,
            tolerances=tolerances,
            use=use,
            reranker=reranker,
            confidence=load_confidence(),
        )
        yield Rig(pipeline, search, meter)


class TextRun(BaseModel):
    """One text's outcome and what checking it spent: what a stopped run keeps (checkpoint.py)."""

    outcome: TextOutcome
    calls: list[Call]  # the model calls made for this text, failed ones too
    series_requests: int = 0
    series_fetches: int = 0


Progress = Callable[[str], None]
Sleep = Callable[[float], Awaitable[None]]
OnText = Callable[[TextRun], None]

# The PatientRouter already waits out a rate limit at the step that hit it. What reaches here is
# a limit it gave up on (a long wait, or the run's waiting budget spent), so one more try of the
# whole text is all that is worth making: it re-runs the steps that had worked.
DEFAULT_RETRIES = 1
MAX_WAIT_S = 90.0


async def _run_text(
    rig: Rig, text: str, retries: int, max_wait_s: float, sleep: Sleep, progress: Progress
) -> PipelineOutput:
    """Run one text, waiting out the router's "retry in ~Ns" up to `retries` times. Raises the
    last RouterError when the router gives no wait, the wait is over `max_wait_s`, or the
    retries are spent."""
    for attempt in range(retries + 1):
        try:
            return await rig.pipeline.run(text, rig.meter.on_event)
        except RouterError as exc:
            wait = exc.retry_after_s
            if attempt == retries or wait is None or wait > max_wait_s:
                raise
            progress(
                f"  router busy at {exc.step!r}; waiting {wait + 1:.0f}s ({attempt + 1}/{retries})"
            )
            await sleep(wait + 1)
    raise AssertionError("unreachable")  # pragma: no cover


async def evaluate(
    rig: Rig,
    texts: Sequence[BenchmarkText],
    progress: Progress = lambda _: None,
    *,
    retries: int = 0,
    max_wait_s: float = MAX_WAIT_S,
    sleep: Sleep = asyncio.sleep,
    on_text: OnText = lambda _: None,
) -> list[TextOutcome]:
    """Check every text and score it. A text the router cannot serve is retried after the wait
    the router asks for (`retries` times, none by default), then recorded as `not_run`; any
    other error is a bug and stops the run. Each text, once scored, goes to `on_text` with the
    calls and series requests it made."""
    out: list[TextOutcome] = []
    for n, item in enumerate(texts, 1):
        calls_before = len(rig.meter.calls)
        requests_before, fetches_before = rig.meter.series_requests, rig.meter.series_fetches
        started = time.monotonic()
        try:
            output = await _run_text(rig, item.text, retries, max_wait_s, sleep, progress)
        except RouterError as exc:
            outcome = not_run(
                item,
                f"router: {exc}",
                round(time.monotonic() - started, 2),
                len(rig.meter.calls) - calls_before,
            )
        else:
            # Retrieval alone, as the matcher's first search sees it: the extracted phrase.
            retrieval = {
                c.index: [h.id for h in await rig.search(c.claim.indicator_phrase, TOP_K)]
                for c in output.claims
            }
            outcome = score_text(
                item,
                output,
                retrieval,
                seconds=round(time.monotonic() - started, 2),
                model_calls=len(rig.meter.calls) - calls_before,
            )
        out.append(outcome)
        on_text(
            TextRun(
                outcome=outcome,
                calls=rig.meter.calls[calls_before:],
                series_requests=rig.meter.series_requests - requests_before,
                series_fetches=rig.meter.series_fetches - fetches_before,
            )
        )
        progress(_line(n, len(texts), outcome))
    return out


def _line(n: int, total: int, outcome: TextOutcome) -> str:
    if outcome.error is not None:
        return f"[{n}/{total}] {outcome.id}: not run ({outcome.error})"
    right = sum(o.verdict_ok is True for o in outcome.outcomes)
    return (
        f"[{n}/{total}] {outcome.id}: {right}/{outcome.labelled} verdicts right, "
        f"{outcome.model_calls} model calls, {outcome.seconds:.1f}s"
    )
