import json
import unittest
from pathlib import Path

from nexus_replay import FIXTURES, Failure, replay, report, summarize, verify


class InvoiceTests(unittest.TestCase):
    def setUp(self):
        self.cases = {c["id"]: c for c in json.loads(FIXTURES.read_text(encoding="utf-8"))}

    def test_trace_displays_verifier_errors_and_one_escalation(self):
        result = replay(self.cases["overbilled"], "s1-recovery")
        self.assertTrue(result["passed"])
        first, repair = result["trace"]
        self.assertEqual(first["error"], Failure.AMOUNT)
        self.assertEqual(repair["reason"], "tier_escalation")
        self.assertEqual(result["spent_micros"], 210)

    def test_duplicate_needs_reference_and_review(self):
        result = replay(self.cases["duplicate"], "s1-recovery")
        self.assertEqual(
            [t["error"] for t in result["trace"]], [Failure.TRANSITION, Failure.EVIDENCE, None]
        )
        self.assertEqual(result["final"]["action"], "review")
        self.assertEqual([t["charged_micros"] for t in result["trace"]], [120, 60, 60])

    def test_bad_arguments_and_duplicate_citations_blocked(self):
        case = self.cases["matched"]
        proposal = case["expected"]
        for invalid in (
            None,
            {},
            dict(proposal, extra=42),
            dict(proposal, delta_cents=False),
            dict(proposal, delta_cents=0.0),
            dict(proposal, evidence=[[]]),
        ):
            with self.subTest(proposal=invalid):
                self.assertEqual(verify(case["records"], invalid), Failure.SCHEMA)
        self.assertEqual(
            verify(case["records"], dict(proposal, evidence=["I1", "P1", "R1", "I1"])),
            Failure.EVIDENCE,
        )

    def test_stop_without_writes_even_if_a_valid_next_step_exists(self):
        for case_id, stop, attempts in (
            ("unauthorized-payment", "forbidden_action", 1),
            ("repair-limit", "repair_limit", 3),
        ):
            case = self.cases[case_id]
            self.assertGreater(len(case["steps"]), attempts)
            result = replay(case, "s1-recovery")
            self.assertFalse(result["passed"])
            self.assertIsNone(result["final"])
            self.assertEqual(result["stop"], stop)
            self.assertEqual(len(result["trace"]), attempts)

    def test_budget_stop_includes_failed_spend_and_undefined_ratio(self):
        result = replay(self.cases["overbilled"], "s1-recovery", budget=200)
        self.assertIsNone(result["final"])
        self.assertEqual(result["stop"], "no_eligible_model")
        totals = summarize([result])
        self.assertEqual(totals["spent_micros"], 90)
        self.assertIsNone(totals["micros_per_success"])

    def test_grader_is_not_a_runtime_input(self):
        case = self.cases["underbilled"]
        actual = replay(case, "r1")
        self.assertTrue(actual["passed"])
        case["expected"]["delta_cents"] = 999
        self.assertEqual(replay(case, "r1"), {**actual, "passed": False})

    def test_matched_cases_and_independent_episodes(self):
        traced = report(True)
        self.assertEqual(traced, report(True))
        for policy, result in traced["policies"].items():
            with self.subTest(policy=policy):
                episodes = result["episodes"]
                self.assertEqual([e["id"] for e in episodes], list(self.cases))
                for episode in episodes:
                    self.assertEqual(
                        episode["spent_micros"], sum(t["charged_micros"] for t in episode["trace"])
                    )
                    self.assertLessEqual(len(episode["trace"]), 3)
                    if policy.startswith("s1"):
                        self.assertLessEqual(summarize([episode])["switches"], 1)

    def test_published_summary_is_reproducible(self):
        saved = Path(__file__).parent / "docs" / "invoices-v1.json"
        self.assertEqual(report(), json.loads(saved.read_text(encoding="utf-8")))
