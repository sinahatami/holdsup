"""The command: what it refuses, what it writes, and the gate's exit codes end to end."""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from scripts.evaluation.cli import RigFactory, main
from scripts.evaluation.report import Report
from scripts.evaluation.run import ClientWrap, Rig

from holdsup.adapters.base import FetchedSeries, Filters
from holdsup.catalog.schema import Catalog
from holdsup.pipeline.run import Fetcher
from holdsup.router import RouterConfig, Use, load_router_config
from holdsup.verdict import Label, Tolerances
from tests.evaluation.helpers import FALL, fall_script, label, make_rig, text
from tests.pipeline.test_regressions import RecordedFetcher


def factory(
    config_seen: list[RouterConfig] | None = None, *, texts: int = 1, fetcher: Fetcher | None = None
) -> RigFactory:
    """A rig of fakes, freshly scripted for every run: the provider answers `texts` texts."""

    @asynccontextmanager
    async def build(
        catalog: Catalog,
        config: RouterConfig,
        tolerances: Tolerances,
        use: Use,
        wrap: ClientWrap,
    ) -> AsyncIterator[Rig]:
        if config_seen is not None:
            config_seen.append(config)
        rig, _, _ = make_rig(fall_script() * texts, fetcher=fetcher, wrap=wrap)
        yield rig

    return build


class StopsAfter:
    """Serves `fetches` recorded series, then fails: a run stopped part-way (by the OOM killer,
    say). Each text fetches one series, so `StopsAfter(1)` stops the run in its second text."""

    def __init__(self, fetches: int) -> None:
        self._left = fetches
        self._inner = RecordedFetcher()

    async def fetch_series(self, source: str, dataset: str, filters: Filters) -> FetchedSeries:
        if self._left == 0:
            raise RuntimeError("killed")
        self._left -= 1
        return await self._inner.fetch_series(source, dataset, filters)


def stopped_run(tmp_path: Path, claims: Path, *, after: int) -> Path:
    """Run until the run is stopped after `after` texts; the partial run it left."""
    with pytest.raises(RuntimeError, match="killed"):
        run(tmp_path, claims, fake=factory(texts=after + 1, fetcher=StopsAfter(after)))
    return tmp_path / "out" / "dev.partial.jsonl"


def benchmark(tmp_path: Path, *texts: dict[str, Any], version: str | None = "0.1.0") -> Path:
    claims = tmp_path / "claims.jsonl"
    claims.write_text("\n".join(json.dumps(t) for t in texts) + "\n", encoding="utf-8")
    if version is not None:
        (tmp_path / "VERSION").write_text(version + "\n", encoding="utf-8")
    return claims


def entry(
    id: str = "r001", *, expected: Label = Label.SUPPORTED, split: str | None = None
) -> dict[str, Any]:  # Any: one benchmark line as JSON, which the tests edit key by key
    item = text(id, FALL, label(expected=expected), split=split)
    return item.model_dump(mode="json", exclude_none=True)


def run(tmp_path: Path, claims: Path, *flags: str, fake: RigFactory | None = None) -> int:
    argv = ["--claims", str(claims), "--out-dir", str(tmp_path / "out"), *flags]
    return main(argv, fake or factory())


def test_a_run_writes_the_report_and_says_how_it_went(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = run(tmp_path, benchmark(tmp_path, entry()))

    out = capsys.readouterr()
    assert code == 0
    assert "1 claims in 1 texts: verdict accuracy 100%" in out.out
    assert "[1/1] r001: 1/1 verdicts right" in out.err  # progress goes to stderr
    report = Report.model_validate_json((tmp_path / "out" / "dev.json").read_text())
    assert (report.versions.eval, report.benchmark, report.split) == (
        "0.1.0",
        "claims.jsonl",
        "dev",
    )
    assert report.provider == "router" and report.metrics.verdict.accuracy.rate == 1.0
    assert (tmp_path / "out" / "dev.md").exists()
    assert not (tmp_path / "out" / "dev.partial.jsonl").exists()  # finished: nothing to resume


def test_the_held_out_split_is_refused_unless_the_run_is_final(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    claims = benchmark(tmp_path, entry(split="test"))

    assert run(tmp_path, claims, "--split", "test") == 2
    assert "held out for the final report" in capsys.readouterr().err
    assert run(tmp_path, claims, "--split", "all") == 2
    assert not (tmp_path / "out").exists()  # nothing ran

    assert run(tmp_path, claims, "--split", "test", "--final") == 0
    assert (tmp_path / "out" / "test.json").exists()


def test_the_dev_run_never_touches_a_test_text(tmp_path: Path) -> None:
    claims = benchmark(tmp_path, entry("dev1"), entry("held", split="test"))

    assert run(tmp_path, claims) == 0

    report = Report.model_validate_json((tmp_path / "out" / "dev.json").read_text())
    assert [t.id for t in report.texts] == ["dev1"]


def test_an_empty_split_is_an_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    claims = benchmark(tmp_path, entry(split="test"))

    assert run(tmp_path, claims) == 2
    assert "no texts in the dev split" in capsys.readouterr().err


def test_limit_runs_only_the_first_texts(tmp_path: Path) -> None:
    claims = benchmark(tmp_path, entry("a"), entry("b"))

    assert run(tmp_path, claims, "--limit", "1", "--name", "quick") == 0

    report = Report.model_validate_json((tmp_path / "out" / "quick.json").read_text())
    assert [t.id for t in report.texts] == ["a"]


def test_a_bad_benchmark_is_reported_and_nothing_runs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = entry()
    bad["claims"][0]["expected"] = "mostly_true"

    assert run(tmp_path, benchmark(tmp_path, bad)) == 2
    assert "claims.jsonl:1: claims.0.expected" in capsys.readouterr().err


def test_a_label_for_a_statistic_the_catalog_lacks_is_reported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    item = entry()
    item["claims"][0]["indicator"] = "no_such_indicator"

    assert run(tmp_path, benchmark(tmp_path, item)) == 2
    assert "indicator 'no_such_indicator' is not in the catalog" in capsys.readouterr().err


def test_a_benchmark_without_a_version_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(tmp_path, benchmark(tmp_path, entry(), version=None)) == 2
    assert "needs a version" in capsys.readouterr().err


def test_a_missing_benchmark_is_an_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(tmp_path, tmp_path / "nope.jsonl") == 2
    assert "nope.jsonl" in capsys.readouterr().err


def test_a_per_provider_run_forces_every_step_onto_that_provider(tmp_path: Path) -> None:
    seen: list[RouterConfig] = []

    code = run(
        tmp_path, benchmark(tmp_path, entry()), "--provider", "groq-gpt-oss-120b",
        fake=factory(seen),
    )  # fmt: skip

    assert code == 0
    assert {names for names in seen[0].steps.values()} == {("groq-gpt-oss-120b",)}
    report = Report.model_validate_json(
        (tmp_path / "out" / "dev.groq-gpt-oss-120b.json").read_text()
    )
    assert report.provider == "groq-gpt-oss-120b"
    assert set(report.steps["extract"]) == {"groq-gpt-oss-120b/openai/gpt-oss-120b"}


@pytest.mark.parametrize("flag", ["--gate", "--update-baseline"])
def test_the_gate_and_its_baseline_ask_only_each_steps_first_choice(
    tmp_path: Path, flag: str
) -> None:
    seen: list[RouterConfig] = []
    claims = benchmark(tmp_path, entry())

    run(tmp_path, claims, flag, fake=factory(seen))
    # The report names the one model each step asked, which is what the gate reads.
    report = Report.model_validate_json((tmp_path / "out" / "dev.json").read_text())
    assert report.steps["extract"] == ["groq-gpt-oss-20b/openai/gpt-oss-20b"]
    run(tmp_path, claims, fake=factory(seen))  # an ordinary run keeps every fallback

    full = load_router_config()
    gated, ordinary = seen
    assert gated.steps == {step: names[:1] for step, names in full.steps.items()}
    assert ordinary.steps == full.steps


def test_an_unknown_provider_is_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(tmp_path, benchmark(tmp_path, entry()), "--provider", "nope") == 2
    assert "unknown provider 'nope'; known: groq-gpt-oss-120b" in capsys.readouterr().err


def test_gemini_runs_only_when_the_run_says_it_is_offline(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    claims = benchmark(tmp_path, entry())

    assert run(tmp_path, claims, "--provider", "gemini-flash") == 2
    assert "may only run offline jobs: pass --use offline" in capsys.readouterr().err
    assert run(tmp_path, claims, "--provider", "gemini-flash", "--use", "offline") == 0


@pytest.mark.parametrize(
    "flags",
    [
        ("--gate", "--update-baseline"),
        ("--gate", "--limit", "1"),
        ("--update-baseline", "--provider", "groq-gpt-oss-120b"),
    ],
)
def test_the_gate_only_compares_whole_router_runs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], flags: tuple[str, ...]
) -> None:
    assert run(tmp_path, benchmark(tmp_path, entry()), *flags) == 2
    assert capsys.readouterr().err


def test_the_gate_from_no_baseline_to_a_regression(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    claims = benchmark(tmp_path, entry())

    # No baseline yet: the gate cannot judge, and says how to make one.
    assert run(tmp_path, claims, "--gate") == 3
    assert "No baseline" in capsys.readouterr().err

    # Accept this run. It writes baseline.json beside the claims, and does not gate.
    assert run(tmp_path, claims, "--update-baseline") == 0
    saved = json.loads((tmp_path / "baseline.json").read_text())
    assert (saved["verdict_accuracy"], saved["eval"], saved["benchmark"]) == (
        1.0,
        "0.1.0",
        "claims.jsonl",
    )
    assert saved["judged"] == {"r001#1": True}

    # The same run passes.
    assert run(tmp_path, claims, "--gate") == 0
    assert "no change" in capsys.readouterr().out

    # The same pipeline against a label it no longer meets: down 100 points.
    benchmark(tmp_path, entry(expected=Label.NOT_SUPPORTED))
    assert run(tmp_path, claims, "--gate") == 1
    err = capsys.readouterr().err
    assert "down 100.0 points" in err and "Right in the baseline, wrong now: r001#1." in err

    # A change to the benchmark without a new version cannot be compared either way.
    (tmp_path / "VERSION").write_text("0.2.0\n")
    assert run(tmp_path, claims, "--gate") == 3
    assert "--update-baseline" in capsys.readouterr().err


def test_a_baseline_cannot_come_from_a_run_that_judged_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    @asynccontextmanager
    async def no_keys(
        catalog: Catalog,
        config: RouterConfig,
        tolerances: Tolerances,
        use: Use,
        wrap: ClientWrap,
    ) -> AsyncIterator[Rig]:
        rig, _, _ = make_rig([], keys=set())
        yield rig

    assert run(tmp_path, benchmark(tmp_path, entry()), "--update-baseline", fake=no_keys) == 2
    assert "no judged claim" in capsys.readouterr().err
    assert not (tmp_path / "baseline.json").exists()


def test_a_stopped_run_keeps_the_texts_it_finished_and_writes_no_report(tmp_path: Path) -> None:
    claims = benchmark(tmp_path, entry("a"), entry("b"), entry("c"))

    partial = stopped_run(tmp_path, claims, after=1)

    assert not (tmp_path / "out" / "dev.json").exists()
    header, *finished = partial.read_text(encoding="utf-8").splitlines()
    assert json.loads(header)["split"] == "dev"
    assert [json.loads(line)["outcome"]["id"] for line in finished] == ["a"]


def test_resume_runs_only_what_is_left_and_reports_every_text(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    claims = benchmark(tmp_path, entry("a"), entry("b"), entry("c"))
    partial = stopped_run(tmp_path, claims, after=1)
    capsys.readouterr()

    assert run(tmp_path, claims, "--resume", fake=factory(texts=2)) == 0

    err = capsys.readouterr().err
    assert "resuming dev.partial.jsonl: 1 of 3 texts already ran" in err
    assert "[1/2] b: 1/1 verdicts right" in err and "[2/2] c: 1/1 verdicts right" in err
    assert " a: " not in err  # not run again
    report = Report.model_validate_json((tmp_path / "out" / "dev.json").read_text())
    assert [t.id for t in report.texts] == ["a", "b", "c"]
    assert report.metrics.verdict.accuracy.rate == 1.0
    assert report.metrics.cost.model_calls == 12  # a's 4 calls in the first run, 8 now
    assert not partial.exists()


def test_resume_with_no_partial_run_is_a_whole_run(tmp_path: Path) -> None:
    assert run(tmp_path, benchmark(tmp_path, entry()), "--resume") == 0
    assert (tmp_path / "out" / "dev.json").exists()


def test_without_resume_a_run_starts_over_and_says_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    claims = benchmark(tmp_path, entry("a"), entry("b"))
    stopped_run(tmp_path, claims, after=1)

    assert run(tmp_path, claims, fake=factory(texts=2)) == 0

    assert "starting over: replacing the partial run in dev.partial.jsonl" in (
        capsys.readouterr().err
    )
    report = Report.model_validate_json((tmp_path / "out" / "dev.json").read_text())
    assert report.metrics.cost.model_calls == 8  # both texts in this run


def test_a_partial_run_of_another_benchmark_version_is_not_resumed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    claims = benchmark(tmp_path, entry("a"), entry("b"))
    partial = stopped_run(tmp_path, claims, after=1)
    (tmp_path / "VERSION").write_text("0.2.0\n", encoding="utf-8")

    assert run(tmp_path, claims, "--resume") == 2

    err = capsys.readouterr().err
    assert "versions.eval '0.1.0' there, '0.2.0' now" in err
    assert "run without --resume to start over" in err
    assert partial.exists() and not (tmp_path / "out" / "dev.json").exists()
