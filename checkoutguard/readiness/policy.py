"""Declarative TOML policy loader and validator for the Release Readiness Engine."""

import tomllib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

DEFAULT_POLICY_PATH = Path(__file__).resolve().parent / "config" / "policy.toml"


class PolicyConfigError(ValueError):
    """Raised when ``policy.toml`` is missing, malformed, or fails validation."""


class TaxonomyPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    required_suites: tuple[str, ...]
    allowed_suites: tuple[str, ...]
    allowed_severities: tuple[str, ...]
    allowed_areas: tuple[str, ...]
    allowed_flows: tuple[str, ...]

    @model_validator(mode="after")
    def _check_required_subset(self) -> "TaxonomyPolicy":
        missing = set(self.required_suites) - set(self.allowed_suites)
        if missing:
            raise ValueError(
                f"required_suites contains suites not in allowed_suites: {sorted(missing)}"
            )
        return self


class WeightsPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    blocker_failure: float = Field(ge=0.0)
    critical_failure: float = Field(ge=0.0)
    major_failure: float = Field(ge=0.0)
    minor_failure: float = Field(ge=0.0)
    test_error: float = Field(ge=0.0)
    skipped_test: float = Field(ge=0.0)
    missing_metadata: float = Field(ge=0.0)
    genuine_flaky_test: float = Field(ge=0.0)
    escaped_fault: float = Field(ge=0.0)


class ThresholdsPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    go_min_score: float = Field(ge=0.0, le=100.0)
    warn_min_score: float = Field(ge=0.0, le=100.0)
    min_fault_detection_rate: float = Field(ge=0.0, le=1.0)
    max_major_failures_for_warn: int = Field(ge=0)
    max_minor_failures_for_warn: int = Field(ge=0)
    max_skipped_tests_for_warn: int = Field(ge=0)
    max_flaky_tests_for_warn: int = Field(ge=0)
    flaky_window_runs: int = Field(ge=2)
    max_score_drop_for_go: float = Field(ge=0.0)

    @model_validator(mode="after")
    def _check_score_ordering(self) -> "ThresholdsPolicy":
        if self.warn_min_score > self.go_min_score:
            raise ValueError("warn_min_score must be <= go_min_score.")
        return self


class ReadinessPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1]
    taxonomy: TaxonomyPolicy
    weights: WeightsPolicy
    thresholds: ThresholdsPolicy


def load_policy(policy_path: Path | None = None) -> ReadinessPolicy:
    """Load and validate ``ReadinessPolicy`` from ``policy_path`` (defaults to bundled TOML)."""
    target = policy_path if policy_path is not None else DEFAULT_POLICY_PATH
    if not target.is_file():
        raise PolicyConfigError(f"Policy file does not exist: {target}")
    try:
        raw_text = target.read_text(encoding="utf-8")
    except OSError as exc:
        raise PolicyConfigError(f"Unable to read policy file {target}: {exc}") from exc
    if not raw_text.strip():
        raise PolicyConfigError(f"Policy file is empty: {target}")
    try:
        parsed = tomllib.loads(raw_text)
    except tomllib.TOMLDecodeError as exc:
        raise PolicyConfigError(f"Invalid TOML syntax in {target}: {exc}") from exc
    try:
        return ReadinessPolicy.model_validate(parsed)
    except ValidationError as exc:
        raise PolicyConfigError(f"Invalid policy configuration in {target}: {exc}") from exc
