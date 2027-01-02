import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from unittest.mock import patch

from fastapi.testclient import TestClient

import nexus_gateway as gateway
from nexus_session import Session, route

CHAT = "/v1/chat/completions"
PREVIEW = "/v1/routing/predict"


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.client = self.enterContext(TestClient(gateway.app))
        self.enterContext(patch.object(gateway, "_sessions", {}))
        self.clock = self.enterContext(patch.object(gateway, "monotonic", return_value=10))

    def post(
        self,
        text="hello",
        *,
        session="abc",
        policy=None,
        prefix="guide",
        rid=None,
        model="nexus-auto",
        url=CHAT,
    ):
        headers = {
            "x-nexus-session-id": session,
            "x-nexus-request-id": rid,
            "x-nexus-policy": policy,
        }
        messages = [{"role": "user", "content": text}]
        if prefix is not None:
            messages.insert(0, {"role": "system", "content": prefix})
        return self.client.post(
            url,
            json={"model": model, "messages": messages},
            headers={k: v for k, v in headers.items() if v is not None},
        )

    def test_pin_escalates_once_and_retains_even_without_warmth(self):
        first = self.post().json()
        self.assertEqual(first["model"], "mock-cheap")
        self.assertEqual(self.post("x" * 1200).json()["nexus"]["reason"], "tier_escalation")
        last = self.post(prefix="new").json()["nexus"]
        self.assertEqual(
            (last["model"], last["reason"], last["charged_micros"]),
            ("mock-balanced", "session_pin", 120),
        )
        self.assertTrue(gateway._sessions["abc"].state.switched)

    def test_prediction_does_not_create_pin_or_spend(self):
        self.assertEqual(self.post("x" * 1200, url=PREVIEW).json()["model"], "mock-balanced")
        self.assertFalse(gateway._sessions)
        self.post()
        before = gateway._sessions["abc"]
        preview = self.post("x" * 1200, url=PREVIEW).json()
        self.assertEqual(preview["remaining_before_micros"], 510)
        self.assertIs(gateway._sessions["abc"], before)
        self.assertEqual(self.post().json()["model"], "mock-cheap")

    def test_r1_scoped_prefix_ignores_changing_user_text_and_expires(self):
        self.post("x" * 1200, policy="r1")
        for kwargs in (
            {"prefix": "Guide"},
            {"prefix": None},
            {"session": "different"},
            {"session": None},
        ):
            with self.subTest(kwargs=kwargs):
                result = self.post(policy="r1", url=PREVIEW, **kwargs).json()
                self.assertEqual(result["model"], "mock-cheap")
        self.clock.return_value = 69
        result = self.post("changed", policy="r1", url=PREVIEW).json()
        self.assertTrue(result["used_cache_estimate"])
        self.assertEqual(
            (result["estimated_cost_micros"], result["required_budget_micros"]), (60, 120)
        )
        self.clock.return_value = 70
        self.assertEqual(self.post(policy="r1").json()["model"], "mock-cheap")

    def test_blind_policy_changes_ranking_only(self):
        self.post("x" * 1100, policy="r0")
        self.assertEqual(self.post(policy="r0").json()["model"], "mock-cheap")
        forced = self.post("x" * 1100, policy="r0").json()["nexus"]
        self.assertEqual((forced["estimated_cost_micros"], forced["charged_micros"]), (120, 60))

    def test_warm_cost_cannot_bypass_budget_or_break_pin(self):
        step = route(Session("s1"), session_id="x", context_units=2000, prefix_id="p", now=1)
        state = replace(step.after, remaining=100)
        step = route(state, session_id="x", context_units=5, prefix_id="p", now=2)
        self.assertIsNone(step.decision.model)
        self.assertEqual(step.after, state)
        self.assertEqual(step.charged_micros, 0)

    def test_session_expiry_resets_pin_and_replay(self):
        first = self.post("x" * 1200, rid="once").json()
        self.clock.return_value += gateway.SESSION_TTL
        fresh = self.post(rid="once").json()
        self.assertNotEqual(first["id"], fresh["id"])
        self.assertEqual(fresh["nexus"]["remaining_before_micros"], 600)
        self.assertEqual(fresh["model"], "mock-cheap")

    def test_request_conflict_does_not_mutate_or_store_text(self):
        first = self.post("private-text", prefix="secret", rid="1")
        self.assertEqual(self.post("different", rid="1").status_code, 409)
        self.assertEqual(self.post("private-text", prefix="secret", rid="1").json(), first.json())
        self.assertNotIn("private-text", repr(gateway._sessions))
        self.assertNotIn("secret", repr(gateway._sessions))
        self.assertEqual(self.post(url=PREVIEW).json()["remaining_before_micros"], 510)

    def test_concurrent_retries_charge_once(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            ids = list(pool.map(lambda _: self.post(rid="unique").json()["id"], range(16)))
        self.assertEqual(len(set(ids)), 1)
        self.assertEqual(gateway._sessions["abc"].state.remaining, 510)

    def test_concurrent_budget_exhaustion(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            statuses = list(pool.map(lambda _: self.post().status_code, range(12)))
        self.assertEqual(statuses.count(200), 6)
        self.assertEqual(statuses.count(400), 6)
        self.assertEqual(gateway._sessions["abc"].state.remaining, 60)

    def test_fixed_aliases_cannot_bypass_eligibility(self):
        names = {row["id"] for row in self.client.get("/v1/models").json()["data"]}
        self.assertEqual(names, {"nexus-auto", "mock-cheap", "mock-balanced"})
        self.assertEqual(self.post("x" * 1200, model="mock-cheap").status_code, 400)
        self.assertEqual(self.post(model="mock-balanced").json()["nexus"]["reason"], "fixed_alias")
        self.assertEqual(self.post().status_code, 409)
        self.assertEqual(self.post(model="mock-balanced", policy="r1").status_code, 400)

    def test_bounded_store_does_not_evict_active_sessions(self):
        with patch.object(gateway, "MAX_SESSIONS", 1):
            self.post()
            self.assertEqual(self.post(session="other").status_code, 503)
            self.clock.return_value += gateway.SESSION_TTL
            self.assertEqual(self.post(session="other").status_code, 200)
            self.assertEqual(list(gateway._sessions), ["other"])

    def test_bad_headers_fail_and_ephemeral_calls_do_not_replay(self):
        self.assertEqual(self.post(session="bad id").status_code, 400)
        self.assertEqual(self.post(policy="unknown").status_code, 400)
        self.assertEqual(self.post(rid="x" * 97).status_code, 400)
        first = self.post(rid="1", session=None).json()
        self.assertNotEqual(self.post(rid="1", session=None).json()["id"], first["id"])
        self.assertFalse(gateway._sessions)

    def test_preview_reports_hard_constraints(self):
        result = self.post("x" * 1100, url=PREVIEW).json()
        self.assertEqual(result["rejected_by"], {"mock-cheap": ["context"], "mock-balanced": []})

    def test_ambiguous_session_header_cannot_select_a_session(self):
        response = self.client.post(
            CHAT,
            headers=[("x-nexus-session-id", "one"), ("x-nexus-session-id", "two")],
            json={"model": "nexus-auto", "messages": [{"role": "user", "content": "x"}]},
        )
        self.assertEqual(response.json()["error"]["code"], "duplicate_header")
        self.assertFalse(gateway._sessions)

    def test_no_budget_left_still_allows_exact_replay(self):
        first = self.post(rid="once").json()
        for _ in range(5):
            self.assertEqual(self.post().status_code, 200)
        self.assertEqual(self.post().json()["error"]["code"], "budget_exhausted")
        self.assertEqual(self.post(rid="once").json(), first)

    def test_non_integer_costs_fail_closed(self):
        from nexus_router import Candidate, Request

        for invalid in (True, float("nan"), 0.5):
            with self.assertRaises(ValueError):
                Candidate("bad", 1, 1, False, invalid)
            with self.assertRaises(ValueError):
                Request("session", 1, False, 1, invalid)
