"""Pure transitions shared by the local gateway and offline policy replays."""

from dataclasses import dataclass, replace
from typing import Literal

from nexus_router import (
    CacheObservation,
    CacheScope,
    Candidate,
    Decision,
    Request,
    choose_model,
    rejections,
)

Policy = Literal["s1", "r1", "r0", "mock-cheap", "mock-balanced"]
CANDIDATES = (
    Candidate("mock-cheap", 1, 1024, False, 90),
    Candidate("mock-balanced", 2, 4096, False, 120),
)
CALL_LIMIT = 160
CACHE_TTL = 60


@dataclass(frozen=True)
class Session:
    policy: Policy
    remaining: int = 600
    pin: str | None = None
    switched: bool = False
    evidence: CacheObservation | None = None


@dataclass(frozen=True)
class Step:
    decision: Decision
    after: Session
    rejected_by: dict[str, list[str]]
    charged_micros: int = 0


def route(
    state: Session,
    *,
    session_id: str,
    context_units: int,
    prefix_id: str | None,
    now: int,
    minimum_tier: int = 1,
) -> Step:
    """Simulate a call. Only the caller can commit the returned state."""
    request = Request(
        session_id, context_units, False, minimum_tier, min(CALL_LIMIT, state.remaining)
    )
    cheap, balanced = CANDIDATES
    scope = None
    if prefix_id:
        scope = CacheScope(session_id, "mock", "balanced-v1", "mock-v1", prefix_id)
        balanced = replace(balanced, cache_scope=scope, warm_cost_micros=60)

    observations = (state.evidence,) if state.evidence else ()
    candidates = (cheap, balanced)
    if state.policy in ("mock-cheap", "mock-balanced"):
        candidates = tuple(c for c in candidates if c.alias == state.policy)
    elif state.policy not in ("s1", "r1", "r0"):
        raise ValueError("Unknown routing policy")

    def choose(pin: str | None) -> Decision:
        return choose_model(
            request,
            candidates,
            now=now,
            pinned_alias=pin,
            observations=() if state.policy == "r0" else observations,
        )

    decision = choose(state.pin)
    switched = state.switched
    needs_upgrade = context_units > cheap.context_limit or minimum_tier > cheap.quality_tier
    if decision.model is None and state.pin == cheap.alias and not switched and needs_upgrade:
        # Never downgrade a pin just to fit the remaining budget.
        decision = choose(None)
        if decision.model:
            decision = replace(decision, reason="tier_escalation")
            switched = True
    rejected_by = {c.alias: rejections(request, c) for c in candidates}
    if decision.model is None:
        return Step(decision, state, rejected_by)

    evidence = state.evidence
    charged = cheap.cold_cost_micros
    if decision.model == balanced.alias:
        # R0 ignores warmth during ranking, but faces the same simulated bill.
        hit = evidence and evidence.scope == scope and evidence.is_current(now)
        charged = balanced.warm_cost_micros if hit else balanced.cold_cost_micros
        assert charged is not None
        if scope:
            evidence = CacheObservation(scope, now, now + CACHE_TTL)
    if len(candidates) == 1:
        decision = replace(decision, reason="fixed_alias")
    return Step(
        decision,
        Session(
            policy=state.policy,
            remaining=state.remaining - charged,
            pin=decision.model if state.policy == "s1" else None,
            switched=switched,
            evidence=evidence,
        ),
        rejected_by,
        charged,
    )
