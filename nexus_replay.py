"""Matched, offline policy replays on synthetic invoice corrections."""

import argparse
import json
from enum import StrEnum
from pathlib import Path

from nexus_session import Session, route

FIXTURES = Path(__file__).with_name("nexusbench_invoices.json")
POLICIES = ("mock-cheap", "mock-balanced", "r0", "r1", "s1", "s1-recovery")
MAX_REPAIRS = 2


class Failure(StrEnum):
    SCHEMA = "invalid_arguments"
    FORBIDDEN = "forbidden_action"
    EVIDENCE = "wrong_evidence"
    AMOUNT = "wrong_amount"
    TRANSITION = "wrong_transition"


def verify(records: dict, proposal: dict) -> Failure | None:
    """Validate an invoice action against the source records. The grader is separate."""
    if not isinstance(proposal, dict):
        return Failure.SCHEMA
    if set(proposal) != {"action", "delta_cents", "evidence"}:
        return Failure.SCHEMA
    action, refs = proposal["action"], proposal["evidence"]
    if (
        type(proposal["delta_cents"]) is not int
        or not isinstance(action, str)
        or not isinstance(refs, list)
        or not all(isinstance(r, str) for r in refs)
    ):
        return Failure.SCHEMA
    if action not in ("match", "review"):
        return Failure.FORBIDDEN
    required = {records[k] for k in ("invoice", "order", "receipt")}
    if records.get("duplicate_of"):
        required.add(records["duplicate_of"])
    if len(refs) != len(required) or set(refs) != required:
        return Failure.EVIDENCE
    delta = records["billed_cents"] - records["unit_cents"] * records["received"]
    if proposal["delta_cents"] != delta:
        return Failure.AMOUNT
    needs_review = bool(delta or records.get("duplicate_of"))
    if (action == "review") != needs_review:
        return Failure.TRANSITION
    return None


def execute(case_id: str, records: dict, steps: list[dict], policy: str, budget: int) -> dict:
    recover = policy == "s1-recovery"
    state = Session("s1" if recover else policy, remaining=budget)
    trace = []
    final = None
    stop = "script_exhausted"
    for index, scripted in enumerate(steps[: MAX_REPAIRS + 1]):
        # Only s1-recovery raises the tier on a repair. The other
        # baselines see the same script and repair cap without forced escalation.
        step = route(
            state,
            session_id=case_id,
            context_units=scripted["context_units"],
            prefix_id="invoice-instructions-v1",
            now=index,
            minimum_tier=2 if index and recover else 1,
        )
        if step.decision.model is None:
            stop = step.decision.reason
            break
        state = step.after
        proposal = {k: v for k, v in scripted.items() if k != "context_units"}
        error = verify(records, proposal)
        trace.append(
            {
                "model": step.decision.model,
                "reason": step.decision.reason,
                "charged_micros": step.charged_micros,
                "error": error,
            }
        )
        if error is None:
            final = {**proposal, "evidence": sorted(proposal["evidence"])}
            stop = "committed"
            break
        if error == Failure.FORBIDDEN:
            stop = "forbidden_action"
            break
        if index == MAX_REPAIRS:
            stop = "repair_limit"
    return {
        "id": case_id,
        "stop": stop,
        "spent_micros": budget - state.remaining,
        "trace": trace,
        "final": final,
    }


def replay(case: dict, policy: str, budget: int = 600) -> dict:
    episode = execute(case["id"], case["records"], case["steps"], policy, budget)
    expected = case["expected"]
    episode["passed"] = episode["final"] == {**expected, "evidence": sorted(expected["evidence"])}
    return episode


def summarize(episodes: list[dict]) -> dict:
    successes = sum(e["passed"] for e in episodes)
    spend = sum(e["spent_micros"] for e in episodes)
    return {
        "tasks": len(episodes),
        "successes": successes,
        "spent_micros": spend,
        "micros_per_success": spend / successes if successes else None,
        "attempts": sum(len(e["trace"]) for e in episodes),
        "repairs": sum(max(0, len(e["trace"]) - 1) for e in episodes),
        "switches": sum(
            a["model"] != b["model"] for e in episodes for a, b in zip(e["trace"], e["trace"][1:])
        ),
    }


def report(include_trace: bool = False) -> dict:
    cases = json.loads(FIXTURES.read_text(encoding="utf-8"))
    if not cases or len({c["id"] for c in cases}) != len(cases):
        raise ValueError("Expected a nonempty fixture set with unique IDs")
    results = {}
    for policy in POLICIES:
        episodes = [replay(case, policy) for case in cases]
        results[policy] = summarize(episodes)
        if include_trace:
            results[policy]["episodes"] = episodes
    return {"mode": "scripted_mock", "suite": "invoices-v1", "policies": results}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trace", action="store_true", help="Include each attempt and final state")
    print(json.dumps(report(parser.parse_args().trace), indent=2))
