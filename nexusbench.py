"""Resettable synthetic service-request workflow and final-state scorer."""

import json
from dataclasses import asdict, dataclass, replace
from pathlib import Path

FIXTURE_PATH = Path(__file__).with_name("nexusbench_duration_revision.json")


@dataclass(frozen=True)
class ServiceRequest:
    request_id: str
    vehicle_count: int
    duration_months: int
    vehicle_months: int


@dataclass(frozen=True)
class Revision:
    operation_id: str
    duration_months: int


@dataclass(frozen=True)
class Snapshot:
    request: ServiceRequest
    revision_effects: int


@dataclass(frozen=True)
class Fixture:
    id: str
    initial: ServiceRequest
    revisions: tuple[Revision, ...]
    expected: Snapshot


class ServiceRequestSandbox:
    def __init__(self, initial: ServiceRequest) -> None:
        self._initial = initial
        self.reset()

    def reset(self) -> None:
        self._request = self._initial
        self._applied: dict[str, int] = {}

    def revise_duration(self, revision: Revision) -> Snapshot:
        duration = revision.duration_months
        if (
            not isinstance(revision.operation_id, str)
            or not revision.operation_id.strip()
            or type(duration) is not int
            or duration <= 0
        ):
            raise ValueError("A revision needs an operation ID and a positive integer duration")

        previous_duration = self._applied.get(revision.operation_id)
        if previous_duration is not None:
            if previous_duration != duration:
                raise ValueError("The operation ID was already used with a different duration")
            return self.snapshot()

        self._request = replace(
            self._request,
            duration_months=duration,
            vehicle_months=self._request.vehicle_count * duration,
        )
        self._applied[revision.operation_id] = duration
        return self.snapshot()

    def snapshot(self) -> Snapshot:
        return Snapshot(self._request, len(self._applied))


def load_fixture(path: Path = FIXTURE_PATH) -> Fixture:
    data = json.loads(path.read_text(encoding="utf-8"))
    expected = data["expected"]
    return Fixture(
        id=data["id"],
        initial=ServiceRequest(**data["initial"]),
        revisions=tuple(Revision(**revision) for revision in data["revisions"]),
        expected=Snapshot(
            request=ServiceRequest(**expected["request"]),
            revision_effects=expected["revision_effects"],
        ),
    )


def score(final: Snapshot, expected: Snapshot) -> dict[str, bool]:
    return {
        "request_identity": final.request.request_id == expected.request.request_id,
        "vehicle_count": final.request.vehicle_count == expected.request.vehicle_count,
        "duration_months": final.request.duration_months == expected.request.duration_months,
        "vehicle_months": final.request.vehicle_months == expected.request.vehicle_months,
        "revision_effects": type(final.revision_effects) is int
        and final.revision_effects == expected.revision_effects,
    }


def run_fixture(fixture: Fixture) -> Snapshot:
    sandbox = ServiceRequestSandbox(fixture.initial)
    for revision in fixture.revisions:
        sandbox.revise_duration(revision)
    return sandbox.snapshot()


def main() -> int:
    fixture = load_fixture()
    final = run_fixture(fixture)
    checks = score(final, fixture.expected)
    passed = all(checks.values())
    print(json.dumps({"fixture": fixture.id, "passed": passed, "checks": checks, "final": asdict(final)}))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
