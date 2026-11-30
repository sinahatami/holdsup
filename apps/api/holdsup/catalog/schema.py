"""Catalog entry schema and validator. One YAML file per indicator: `<id>.yaml`."""

from enum import StrEnum
from pathlib import Path
from typing import Annotated, Self

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    model_validator,
)

Slug = Annotated[str, StringConstraints(pattern=r"^[a-z0-9]+(?:_[a-z0-9]+)*$", max_length=100)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class Source(StrEnum):
    EUROSTAT = "eurostat"
    WORLDBANK = "worldbank"
    OWID = "owid"
    DATACOMMONS = "datacommons"

    @property
    def label(self) -> str:
        """The source's name for a reader."""
        return _SOURCE_LABELS[self]


_SOURCE_LABELS = {
    Source.EUROSTAT: "Eurostat",
    Source.WORLDBANK: "the World Bank",
    Source.OWID: "Our World in Data",
    Source.DATACOMMONS: "Data Commons",
}


class Theme(StrEnum):
    """The topic an indicator is listed under on the /indicators page, in display order."""

    POPULATION = "population"
    ECONOMY = "economy"
    WORK = "work"
    PRICES = "prices"
    POVERTY = "poverty"
    HEALTH = "health"
    EDUCATION = "education"
    ENVIRONMENT = "environment"
    SAFETY = "safety"


class Frequency(StrEnum):
    ANNUAL = "annual"
    SEMIANNUAL = "semiannual"  # two a year, written 2024-S1 (January to June) and 2024-S2
    QUARTERLY = "quarterly"
    MONTHLY = "monthly"


# Typical months from the end of a period to its first release, when an entry does not say.
DEFAULT_LAG = {
    Frequency.MONTHLY: 1,
    Frequency.QUARTERLY: 4,
    Frequency.SEMIANNUAL: 4,
    Frequency.ANNUAL: 12,
}


class AnnualValue(StrEnum):
    """How a year's value is made from a monthly, quarterly or half-yearly series."""

    MEAN = "mean"  # the average of the year's periods (rates, shares, yoy growth)
    END = "end"  # the last period of the year (stocks such as debt to GDP)


class IndicatorSpec(BaseModel):
    """One curated indicator. Field meanings: packages/catalog/README.md "Entry format"."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: Slug
    source: Source
    source_code: Text
    name: Text
    theme: Theme
    aliases: list[Text] = Field(min_length=3, max_length=5)
    definition: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=10, max_length=500)
    ]
    unit: Text
    frequency: Frequency
    geo_coverage: list[Text] = Field(min_length=1)
    first_year: int = Field(ge=1700, le=2100)
    last_year: int | None = Field(default=None, ge=1700, le=2100)  # null = still updated
    related: list[Slug] = Field(default_factory=list)
    # Fixed query filters for the adapter (not geo/time), e.g. Eurostat {sex: T, unit: PC_ACT}.
    filters: dict[str, str | list[str]] = Field(default_factory=dict)
    # Series finer than annual only: how code makes a year's value for a claim about a whole
    # year. Null means no yearly value can be made (e.g. growth on the previous quarter).
    annual_value: AnnualValue | None = None
    # Months from the end of a period to its first release, for checking a dated claim against
    # what was published by its date. Null uses the default for the frequency (DEFAULT_LAG).
    release_lag_months: int | None = Field(default=None, ge=0, le=36)
    # An amount of money at current prices. The real-terms check (P3.4) adjusts it for
    # inflation: with `real_version`, the same quantity at constant prices (one of `related`),
    # when the catalog has it; otherwise with consumer prices.
    nominal: bool = False
    real_version: Slug | None = None
    # Entries of `related` that measure the same thing from another source: same definition,
    # same unit. A claim this entry's series has no figures for (its place, or its years) is
    # checked with the first of them that has. Each must list this entry back.
    same_measure: list[Slug] = Field(default_factory=list)

    @property
    def lag_months(self) -> int:
        if self.release_lag_months is not None:
            return self.release_lag_months
        return DEFAULT_LAG[self.frequency]

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.last_year is not None and self.last_year < self.first_year:
            raise ValueError("last_year is before first_year")
        if self.frequency is Frequency.ANNUAL and self.annual_value is not None:
            raise ValueError("annual_value is only for monthly, quarterly or half-yearly series")
        lowered = [a.lower() for a in self.aliases]
        if len(set(lowered)) != len(lowered):
            raise ValueError("aliases contain duplicates")
        if self.name.lower() in lowered:
            raise ValueError("an alias repeats the name")
        if self.id in self.related:
            raise ValueError("an indicator cannot be related to itself")
        if self.real_version is not None and not self.nominal:
            raise ValueError("real_version is only for a nominal entry")
        if self.real_version is not None and self.real_version not in self.related:
            raise ValueError("real_version must be one of related")
        if not set(self.same_measure) <= set(self.related):
            raise ValueError("every same_measure entry must be one of related")
        if len(set(self.same_measure)) != len(self.same_measure):
            raise ValueError("same_measure contains duplicates")
        return self

    def embedding_text(self) -> str:
        """What gets embedded for search: name, aliases, definition."""
        return f"{self.name}. Also called: {'; '.join(self.aliases)}. {self.definition}"

    def rerank_text(self) -> str:
        """What the reranker reads beside a claim (ml/reranker trains on it, serving uses it):
        the unit too, which tells "debt in euros" from "debt as a share of GDP"."""
        return (
            f"{self.name} ({self.unit}). Also called: {'; '.join(self.aliases)}. {self.definition}"
        )


class CatalogError(Exception):
    def __init__(self, problems: list[str]) -> None:
        self.problems = problems
        super().__init__("catalog is invalid:\n" + "\n".join(f"  - {p}" for p in problems))


class Catalog(BaseModel):
    model_config = ConfigDict(frozen=True)

    version: str
    indicators: tuple[IndicatorSpec, ...]

    def get(self, indicator_id: str) -> IndicatorSpec:
        for spec in self.indicators:
            if spec.id == indicator_id:
                return spec
        raise KeyError(indicator_id)

    def knows(self, indicator_id: str) -> bool:
        return any(spec.id == indicator_id for spec in self.indicators)


def load_catalog(root: Path) -> Catalog:
    """Validate every `indicators/*.yaml` under `root`; report all problems at once."""
    version_file = root / "VERSION"
    problems: list[str] = []
    version = version_file.read_text().strip() if version_file.exists() else ""
    if not version:
        problems.append(f"{version_file}: missing or empty")

    specs: list[IndicatorSpec] = []
    for path in sorted((root / "indicators").glob("*.yaml")):
        try:
            with path.open(encoding="utf-8") as f:
                spec = IndicatorSpec.model_validate(yaml.safe_load(f))
        except (yaml.YAMLError, ValidationError) as exc:
            problems.append(f"{path.name}: {exc}")
            continue
        if path.stem != spec.id:
            problems.append(f"{path.name}: file name must be {spec.id}.yaml")
        specs.append(spec)

    ids = [s.id for s in specs]
    for dup in sorted({i for i in ids if ids.count(i) > 1}):
        problems.append(f"duplicate id {dup}")
    by_id = {s.id: s for s in specs}
    for spec in specs:
        for rel in spec.related:
            if rel not in by_id:
                problems.append(f"{spec.id}: related indicator {rel!r} does not exist")
        real = by_id.get(spec.real_version or "")
        if real is not None and (real.nominal or real.frequency is not spec.frequency):
            problems.append(
                f"{spec.id}: real_version {real.id!r} must not be nominal, and must be "
                f"{spec.frequency} too"
            )
        for other in spec.same_measure:
            twin = by_id.get(other)
            if twin is not None and spec.id not in twin.same_measure:
                problems.append(f"{spec.id}: same_measure {other!r} must list {spec.id!r} back")
    keys = [(s.source, s.source_code, tuple(sorted(s.filters.items(), key=str))) for s in specs]
    if len(set(map(str, keys))) != len(keys):
        problems.append("two entries point at the same source series and filters")

    if problems:
        raise CatalogError(problems)
    return Catalog(version=version, indicators=tuple(specs))
