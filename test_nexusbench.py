import json
import subprocess
import sys
import unittest
from dataclasses import replace

from nexusbench import Revision, ServiceRequestSandbox, load_fixture, run_fixture, score


class DurationRevisionTests(unittest.TestCase):
    def setUp(self):
        self.fixture = load_fixture()
        self.sandbox = ServiceRequestSandbox(self.fixture.initial)

    def test_fixture_starts_at_three_vehicles_for_twelve_months(self):
        initial = self.sandbox.snapshot()
        self.assertEqual(initial.request.vehicle_count, 3)
        self.assertEqual(initial.request.duration_months, 12)
        self.assertEqual(initial.request.vehicle_months, 36)
        self.assertEqual(initial.revision_effects, 0)

    def test_passing_trajectory_includes_one_effect_despite_retry(self):
        self.assertEqual(self.fixture.revisions[0], self.fixture.revisions[1])
        final = run_fixture(self.fixture)
        self.assertEqual(final.request.vehicle_count, 3)
        self.assertEqual(final.request.duration_months, 24)
        self.assertEqual(final.request.vehicle_months, 72)
        self.assertEqual(final.revision_effects, 1)
        self.assertTrue(all(score(final, self.fixture.expected).values()))

    def test_stale_total_fails_its_check(self):
        final = run_fixture(self.fixture)
        stale_request = replace(final.request, vehicle_months=self.fixture.initial.vehicle_months)
        checks = score(replace(final, request=stale_request), self.fixture.expected)
        self.assertEqual([name for name, passed in checks.items() if not passed], ["vehicle_months"])

    def test_duplicate_effect_fails_even_with_correct_total(self):
        self.sandbox.revise_duration(self.fixture.revisions[0])
        final = self.sandbox.revise_duration(Revision("second-write", 24))
        self.assertEqual(final.revision_effects, 2)
        checks = score(final, self.fixture.expected)
        self.assertEqual([name for name, passed in checks.items() if not passed], ["revision_effects"])

    def test_conflicting_retry_leaves_the_state_intact(self):
        revision = self.fixture.revisions[0]
        expected = self.sandbox.revise_duration(revision)
        with self.assertRaisesRegex(ValueError, "already used"):
            self.sandbox.revise_duration(replace(revision, duration_months=18))
        self.assertEqual(self.sandbox.snapshot(), expected)

    def test_invalid_revision_leaves_state_intact(self):
        before = self.sandbox.snapshot()
        with self.assertRaises(ValueError):
            self.sandbox.revise_duration(Revision("invalid", 0))
        self.assertEqual(self.sandbox.snapshot(), before)

    def test_invalid_operation_keys_never_mutate_state(self):
        before = self.sandbox.snapshot()
        for key in (True, 1, [], " ", ""):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.sandbox.revise_duration(Revision(key, 24))
            self.assertEqual(self.sandbox.snapshot(), before)

    def test_boolean_is_not_a_revision_count(self):
        malformed = replace(self.fixture.expected, revision_effects=True)
        self.assertFalse(score(malformed, self.fixture.expected)["revision_effects"])

    def test_reset_restores_the_initial_request_and_clears_idempotency(self):
        revision = self.fixture.revisions[0]
        completed = self.sandbox.revise_duration(revision)
        self.sandbox.reset()
        self.assertEqual(self.sandbox.snapshot().request, self.fixture.initial)
        self.assertEqual(self.sandbox.snapshot().revision_effects, 0)
        self.assertEqual(self.sandbox.revise_duration(revision), completed)

    def test_cli_reports_pass_with_a_single_revision_effect(self):
        output = subprocess.check_output([sys.executable, "-B", "nexusbench.py"], text=True)
        result = json.loads(output)
        self.assertEqual(result["fixture"], self.fixture.id)
        self.assertTrue(result["passed"])
        self.assertEqual(result["final"]["revision_effects"], 1)


if __name__ == "__main__":
    unittest.main()
