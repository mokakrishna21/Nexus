import json
import subprocess
import sys
import unittest
from dataclasses import replace

from nexus_router import CacheObservation, CacheScope, Candidate, Request, choose_model


class RouterTests(unittest.TestCase):
    def setUp(self):
        self.request = Request("session-1", 500, True, 1, 150)
        self.scope = CacheScope("session-1", "mock-a", "balanced-v1", "cache-v1", "prefix")
        self.cheap = Candidate("cheap", 1, 1024, True, 90)
        self.balanced = Candidate("balanced", 2, 2048, True, 120, 60, self.scope)
        self.observation = CacheObservation(self.scope, observed_at=10, expires_at=30)
        self.candidates = [self.cheap, self.balanced]

    def test_uses_cold_cost_without_observation(self):
        result = choose_model(self.request, self.candidates, now=20)
        self.assertEqual(result.model, "cheap")
        self.assertFalse(result.used_cache_estimate)

    def test_warm_model_can_beat_cheaper_cold_model(self):
        result = choose_model(self.request, self.candidates, now=20, observations=[self.observation])
        self.assertEqual(result.model, "balanced")
        self.assertEqual(result.estimated_cost_micros, 60)
        self.assertEqual(result.required_budget_micros, 120)
        self.assertTrue(result.used_cache_estimate)

    def test_expired_and_future_observations_do_not_discount(self):
        for now in (9, 30, 31):
            with self.subTest(now=now):
                result = choose_model(self.request, self.candidates, now=now, observations=[self.observation])
                self.assertEqual(result.model, "cheap")

    def test_scope_requires_exact_match(self):
        mismatches = {
            "session_id": "session-2",
            "provider_namespace": "mock-b",
            "model_version": "balanced-v2",
            "cache_configuration": "cache-v2",
            "prefix_id": "other-prefix",
        }
        for field, value in mismatches.items():
            with self.subTest(field=field):
                scope = replace(self.scope, **{field: value})
                observation = replace(self.observation, scope=scope)
                result = choose_model(self.request, self.candidates, now=20, observations=[observation])
                self.assertEqual(result.model, "cheap")

    def test_cold_cost_is_required_even_with_warm_evidence(self):
        request = replace(self.request, remaining_budget_micros=100)
        result = choose_model(request, self.candidates, now=20, observations=[self.observation])
        self.assertEqual(result.model, "cheap")

    def test_tool_context_and_quality_requirements_filter_warm_candidates(self):
        changes = (
            {"supports_tools": False},
            {"context_limit": 499},
            {"quality_tier": 0},
        )
        for fields in changes:
            with self.subTest(fields=fields):
                candidates = [self.cheap, replace(self.balanced, **fields)]
                result = choose_model(self.request, candidates, now=20, observations=[self.observation])
                self.assertEqual(result.model, "cheap")

    def test_eligible_pin_is_retained(self):
        result = choose_model(
            self.request, self.candidates, now=20, observations=[self.observation], pinned_alias="cheap"
        )
        self.assertEqual((result.model, result.reason), ("cheap", "session_pin"))

    def test_ineligible_pin_requires_an_explicit_new_decision(self):
        result = choose_model(self.request, self.candidates, now=20, pinned_alias="missing")
        self.assertIsNone(result.model)
        self.assertEqual(result.reason, "pinned_model_ineligible")

    def test_no_eligible_candidate_returns_structured_reason(self):
        result = choose_model(replace(self.request, remaining_budget_micros=10), self.candidates, now=20)
        self.assertIsNone(result.model)
        self.assertEqual(result.reason, "no_eligible_model")

    def test_ties_use_quality_tier_then_alias(self):
        equal_cost = replace(self.balanced, cold_cost_micros=90)
        candidates = [replace(equal_cost, alias="z"), self.cheap, equal_cost]
        for order in (candidates, list(reversed(candidates))):
            with self.subTest(order=order):
                self.assertEqual(choose_model(self.request, order, now=20).model, "balanced")

    def test_invalid_cost_and_duplicate_aliases_are_rejected(self):
        with self.assertRaises(ValueError):
            replace(self.cheap, cold_cost_micros=-1)
        with self.assertRaises(ValueError):
            replace(self.cheap, warm_cost_micros=50)
        with self.assertRaises(ValueError):
            choose_model(self.request, [self.cheap, self.cheap], now=20)

    def test_demo_prints_three_decisions(self):
        output = subprocess.check_output([sys.executable, "-B", "nexus_router.py"], text=True)
        outcomes = {row["scenario"]: row["model"] for row in map(json.loads, output.splitlines())}
        self.assertEqual(outcomes, {"cold": "cheap", "warm": "balanced", "pinned": "cheap"})


if __name__ == "__main__":
    unittest.main()
