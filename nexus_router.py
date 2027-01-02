"""Deterministic model selection for the Nexus mock routing demo."""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class CacheScope:
    session_id: str
    provider_namespace: str
    model_version: str
    cache_configuration: str
    prefix_id: str


@dataclass(frozen=True)
class CacheObservation:
    """An observed cache read or write for an exact scope."""

    scope: CacheScope
    observed_at: int
    expires_at: int

    def is_current(self, now: int) -> bool:
        return self.observed_at <= now < self.expires_at


@dataclass(frozen=True)
class Candidate:
    alias: str
    quality_tier: int
    context_limit: int
    supports_tools: bool
    cold_cost_micros: int
    warm_cost_micros: int | None = None
    cache_scope: CacheScope | None = None

    def __post_init__(self) -> None:
        if type(self.cold_cost_micros) is not int or self.cold_cost_micros < 0:
            raise ValueError("Cold cost must be a nonnegative integer")
        if self.warm_cost_micros is not None:
            if self.cache_scope is None:
                raise ValueError("A warm quote requires a cache scope")
            if (
                type(self.warm_cost_micros) is not int
                or not 0 <= self.warm_cost_micros <= self.cold_cost_micros
            ):
                raise ValueError("Warm cost must be between zero and the cold cost")


@dataclass(frozen=True)
class Request:
    session_id: str
    context_tokens: int
    requires_tools: bool
    minimum_quality_tier: int
    remaining_budget_micros: int

    def __post_init__(self) -> None:
        if not self.session_id:
            raise ValueError("A session ID is required")
        limits = (self.context_tokens, self.remaining_budget_micros)
        if any(type(value) is not int or value < 0 for value in limits):
            raise ValueError("Context tokens and remaining budget must be nonnegative")


@dataclass(frozen=True)
class Decision:
    model: str | None
    reason: str
    estimated_cost_micros: int | None = None
    required_budget_micros: int | None = None
    used_cache_estimate: bool = False


def rejections(request: Request, candidate: Candidate) -> list[str]:
    """Hard constraints shared by the selector and routing preview."""
    reasons = []
    if candidate.quality_tier < request.minimum_quality_tier:
        reasons.append("quality")
    if candidate.context_limit < request.context_tokens:
        reasons.append("context")
    if request.requires_tools and not candidate.supports_tools:
        reasons.append("tools")
    if candidate.cold_cost_micros > request.remaining_budget_micros:
        reasons.append("budget")
    return reasons


def choose_model(
    request: Request,
    candidates: Iterable[Candidate],
    *,
    now: int,
    observations: Iterable[CacheObservation] = (),
    pinned_alias: str | None = None,
) -> Decision:
    """Choose from qualified models using scoped cache evidence and a cold budget bound."""
    available = tuple(candidates)
    if len({candidate.alias for candidate in available}) != len(available):
        raise ValueError("Candidate aliases must be unique")

    eligible = [candidate for candidate in available if not rejections(request, candidate)]
    if pinned_alias is not None:
        eligible = [candidate for candidate in eligible if candidate.alias == pinned_alias]
        if not eligible:
            return Decision(model=None, reason="pinned_model_ineligible")
    if not eligible:
        return Decision(model=None, reason="no_eligible_model")

    current_scopes = {
        observation.scope
        for observation in observations
        if observation.scope.session_id == request.session_id and observation.is_current(now)
    }

    def rank(candidate: Candidate) -> tuple[int, int, str]:
        estimated_cost = candidate.cold_cost_micros
        if candidate.warm_cost_micros is not None and candidate.cache_scope in current_scopes:
            estimated_cost = candidate.warm_cost_micros
        return estimated_cost, -candidate.quality_tier, candidate.alias

    selected = min(eligible, key=rank)
    estimated_cost, _, _ = rank(selected)
    return Decision(
        model=selected.alias,
        reason="session_pin" if pinned_alias is not None else "lowest_eligible_cost",
        estimated_cost_micros=estimated_cost,
        required_budget_micros=selected.cold_cost_micros,
        used_cache_estimate=estimated_cost < selected.cold_cost_micros,
    )


def main() -> None:
    request = Request(
        session_id="demo", context_tokens=1000, requires_tools=True,
        minimum_quality_tier=1, remaining_budget_micros=160,
    )
    scope = CacheScope("demo", "mock", "balanced-v1", "mock-v1", "demo-prefix")
    candidates = (
        Candidate("cheap", 1, 4096, True, 90),
        Candidate("balanced", 2, 8192, True, 120, 60, scope),
    )
    observation = CacheObservation(scope, observed_at=15, expires_at=30)
    scenarios = {
        "cold": choose_model(request, candidates, now=20),
        "warm": choose_model(request, candidates, now=20, observations=[observation]),
        "pinned": choose_model(
            request, candidates, now=20, observations=[observation], pinned_alias="cheap"
        ),
    }
    for scenario, result in scenarios.items():
        print(json.dumps({"scenario": scenario, **asdict(result)}, sort_keys=True))


if __name__ == "__main__":
    main()
