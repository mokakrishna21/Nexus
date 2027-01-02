"""Exercise the real SDK with an isolated HTTP transport. No external requests."""

import asyncio
import json
import os
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import httpx
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import SecretStr

from nexus_live import create_app
from nexus_provider import Chat, GatewayError, Settings
from nexus_store import DAY, Ledger

CHAT = "/v1/chat/completions"
PREVIEW = "/v1/routing/predict"
CLIENT = "test-client-" + "a" * 32
OTHER = "test-client-" + "b" * 32
METRICS = "test-metrics-" + "m" * 32
PAYLOAD = {
    "model": "nexus-auto",
    "messages": [{"role": "user", "content": "private-prompt"}],
    "max_completion_tokens": 16,
}


def auth(token=CLIENT):
    return {"Authorization": "Bearer " + token}


def completion():
    return {
        "id": "chatcmpl-test",
        "created": 1234,
        "model": "small",
        "object": "chat.completion",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": "private-answer"},
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": 12,
            "completion_tokens": 3,
            "total_tokens": 15,
            "prompt_tokens_details": {"cached_tokens": 8},
        },
    }


class LiveTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.db = Path(directory) / "test.sqlite3"
        self.secrets = {
            "OPENAI_API_KEY": "fake-provider-credential",
            "NEXUS_DB": str(self.db),
            "NEXUS_CLIENT_KEYS": json.dumps({"app": CLIENT, "other": OTHER}),
            "NEXUS_METRICS_KEY": METRICS,
            "NEXUS_DATA_KEY": Fernet.generate_key().decode(),
            "NEXUS_DAILY_MICROS": "1000",
            "NEXUS_MODELS": json.dumps(
                {
                    "fast": {
                        "model": "small",
                        "tier": 1,
                        "context": 128,
                        "input_rate": 1000000,
                        "cached_rate": 250000,
                        "output_rate": 2000000,
                    },
                    "large": {
                        "model": "big",
                        "tier": 2,
                        "context": 4096,
                        "input_rate": 2000000,
                        "output_rate": 3000000,
                    },
                }
            ),
        }
        self.enterContext(patch.dict(os.environ, self.secrets, clear=True))
        self.cfg = Settings.load()
        self.calls = []
        self.handler = lambda req: httpx.Response(200, json=completion())
        self.exporter = InMemorySpanExporter()
        self.client = self.start(self.cfg, self.exporter)

    def start(self, cfg, exporter=None):
        async def send(req):
            self.calls.append(req)
            result = self.handler(req)
            return await result if asyncio.iscoroutine(result) else result

        app = create_app(cfg, transport=httpx.MockTransport(send), exporter=exporter)
        return self.enterContext(TestClient(app))

    def post(
        self,
        rid="r1",
        *,
        sid="session",
        token=CLIENT,
        body=None,
        client=None,
        path=CHAT,
        extra=None,
    ):
        headers = auth(token)
        if sid:
            headers["x-nexus-session-id"] = sid
        if rid:
            headers["x-nexus-request-id"] = rid
        return (client or self.client).post(
            path, headers={**headers, **(extra or {})}, json=body or PAYLOAD
        )

    def rows(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            return db.execute("SELECT state, cost, reserved FROM calls").fetchall()

    def test_sdk_contract_and_usage(self):
        res = self.post()
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(len(self.calls), 1)
        req = self.calls[0]
        self.assertEqual(str(req.url), "https://api.openai.com/v1/chat/completions")
        self.assertEqual(req.headers["authorization"], "Bearer fake-provider-credential")
        self.assertNotIn("x-nexus-session-id", req.headers)
        self.assertEqual(
            json.loads(req.content), {**PAYLOAD, "model": "small", "stream": False, "store": False}
        )
        self.assertEqual(res.json()["nexus"]["charged_micros"], 12)
        self.assertEqual(self.rows(), [("done", 12, 94)])
        self.assertEqual(res.headers["cache-control"], "no-store")
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(
                db.execute("SELECT trace_id FROM calls").fetchone()[0],
                res.headers["x-nexus-trace-id"],
            )

    def test_authenticated_endpoints_and_metrics_separation(self):
        for path in ("/health", "/ready"):
            self.assertEqual(self.client.get(path).status_code, 200)
        self.assertEqual(self.client.get("/v1/models").status_code, 401)
        self.assertEqual(self.client.get("/metrics", headers=auth()).status_code, 401)
        self.assertEqual(self.post(token=METRICS).status_code, 401)
        self.assertEqual(
            self.client.post(
                CHAT, headers=[("authorization", "Bearer " + CLIENT)] * 2, json=PAYLOAD
            ).status_code,
            401,
        )
        self.assertEqual(
            self.client.get("/v1/models", headers=auth()).json()["data"][1]["id"], "fast"
        )
        self.assertFalse(self.calls)

    def test_config_rejects_missing_or_unsafe_values_without_leaking_keys(self):
        for k, v in [
            ("NEXUS_DB", ":memory:"),
            ("NEXUS_DATA_KEY", "invalid"),
            ("NEXUS_CLIENT_KEYS", "{}"),
            ("NEXUS_METRICS_KEY", CLIENT),
            ("NEXUS_BASE_URL", "http://example.com/v1"),
            ("NEXUS_MODELS", "{}"),
            ("NEXUS_DAILY_MICROS", "0"),
            ("OPENAI_API_KEY", ""),
        ]:
            with (
                self.subTest(key=k),
                patch.dict(os.environ, {k: v}),
                self.assertRaises(RuntimeError) as exc,
            ):
                Settings.load()
            self.assertNotIn(CLIENT, str(exc.exception))

    def test_preview_does_not_dispatch_or_persist(self):
        result = self.post(path=PREVIEW).json()
        self.assertEqual((result["alias"], result["reserved_micros"]), ("fast", 94))
        self.assertEqual(
            self.post(path=PREVIEW, body={**PAYLOAD, "model": "large"}).json()["alias"], "large"
        )
        self.assertFalse(self.calls)
        self.assertFalse(self.rows())

    def test_request_validation(self):
        for changes in (
            {"model": "unlisted"},
            {"stream": True},
            {"messages": []},
            {"tools": []},
            {"max_completion_tokens": 2048},
            {"max_completion_tokens": False},
        ):
            self.assertEqual(self.post(body={**PAYLOAD, **changes}).status_code, 400)
        self.assertEqual(self.post(extra={"x-nexus-policy": "invalid"}).status_code, 400)
        self.assertEqual(self.post(sid="bad id").status_code, 400)
        self.assertEqual(
            self.client.post(
                CHAT, content=b"x" * 262145, headers={**auth(), "Content-Type": "application/json"}
            ).status_code,
            413,
        )
        self.assertFalse(self.calls)

    def test_encrypted_replay_and_tenant_isolation_after_restart(self):
        first = self.post()
        restarted = self.start(self.cfg)
        second = self.post(client=restarted)
        self.assertEqual(second.json(), first.json())
        self.assertEqual(second.headers["x-nexus-replayed"], "true")
        self.assertEqual(self.post(client=restarted, sid="another").status_code, 409)
        self.assertEqual(
            self.post(client=restarted, body={**PAYLOAD, "max_completion_tokens": 15}).status_code,
            409,
        )
        self.assertEqual(self.post(client=restarted, token=OTHER).status_code, 200)
        self.assertEqual(len(self.calls), 2)
        for marker in ("private-prompt", "private-answer", CLIENT, "fake-provider-credential"):
            self.assertNotIn(marker.encode(), self.db.read_bytes())

    def test_pin_survives_restart_and_expires(self):
        large = {**PAYLOAD, "messages": [{"role": "user", "content": "x" * 140}]}
        self.assertEqual(self.post(body=large).json()["nexus"]["alias"], "large")
        client = self.start(self.cfg)
        self.assertEqual(self.post("r2", client=client).json()["nexus"]["alias"], "large")
        self.assertEqual(
            self.post("r3", client=client, extra={"x-nexus-policy": "r1"}).status_code, 409
        )
        db = client.app.state.ledger
        db.clock = lambda: 2_000_000_000 + DAY * 365
        self.assertEqual(self.post("r4", client=client).json()["nexus"]["alias"], "fast")

    def test_cold_budget_and_replay(self):
        client = self.start(self.cfg.model_copy(update={"daily_limit": 94}))
        self.assertEqual(self.post(client=client).status_code, 200)
        self.assertEqual(self.post("r2", client=client, sid=None).status_code, 429)
        self.assertEqual(self.post(client=client).status_code, 200)
        self.assertEqual(self.post(client=client, token=OTHER).status_code, 200)
        self.assertEqual(len(self.calls), 2)

    def test_rate_limit_and_day_rollover(self):
        client = self.start(self.cfg.model_copy(update={"rpm": 1, "daily_limit": 110}))
        db = client.app.state.ledger
        db.clock = lambda: DAY * 5
        self.assertEqual(self.post(client=client).status_code, 200)
        self.assertEqual(self.post("other", client=client).json()["error"]["code"], "rate_limited")
        db.clock = lambda: DAY * 6
        self.assertEqual(self.post(client=client).status_code, 200)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(len(self.rows()), 1)

    def test_failure_is_redacted_and_not_retried(self):
        for status, charged in [(401, 0), (429, 0), (500, 94)]:
            self.handler = lambda req, status=status: httpx.Response(
                status, text="private-upstream"
            )
            res = self.post(str(status))
            self.assertEqual(res.status_code, 429 if status == 429 else 502)
            self.assertNotIn("private-upstream", res.text)
            self.assertEqual(self.rows()[-1][1], charged)
            self.assertEqual(self.post(str(status)).status_code, 409)
        self.assertEqual(len(self.calls), 3)

    def test_missing_or_inconsistent_usage_preserves_reservation(self):
        for i, usage in enumerate(
            [
                None,
                {"total_tokens": 15},
                {**completion()["usage"], "total_tokens": 0},
                {**completion()["usage"], "prompt_tokens_details": {"cached_tokens": 20}},
            ]
        ):
            self.handler = lambda req, usage=usage: httpx.Response(
                200, json={**completion(), "usage": usage}
            )
            self.assertEqual(self.post(str(i)).status_code, 502)
        self.assertEqual(self.rows(), [("unknown", 94, 94)] * 4)

    def test_timeout_and_interrupted_dispatch_remain_reserved(self):
        def timeout(req):
            raise httpx.ReadTimeout("private-upstream", request=req)

        self.handler = timeout
        self.assertEqual(self.post().status_code, 504)
        self.assertEqual(self.rows(), [("unknown", 94, 94)])
        clock = [100]
        cfg = self.cfg.model_copy(update={"database": self.db.with_name("crash.db")})
        db = Ledger(cfg, lambda: clock[0])
        args = ("app", "session", "crash", Chat.model_validate(PAYLOAD), "s1", False)
        db.begin(*args)
        clock[0] += 100
        recovered = Ledger(cfg, lambda: clock[0])
        with self.assertRaisesRegex(GatewayError, "request_unknown"):
            recovered.begin(*args)
        self.assertEqual(recovered.totals(), {"unknown": (1, 94)})

    def test_atomic_reservation_across_app_instances(self):
        started, release = threading.Event(), threading.Event()

        async def blocked(req):
            started.set()
            await asyncio.to_thread(release.wait, 10)
            return httpx.Response(200, json=completion())

        self.handler = blocked
        client = self.start(self.cfg.model_copy(update={"daily_limit": 94}))
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(self.post)
            try:
                self.assertTrue(started.wait(5))
                for rid, sid, reason in [
                    ("r1", "session", "request_pending"),
                    ("r2", "session", "session_busy"),
                    ("r3", "other", "daily_budget_exhausted"),
                ]:
                    res = self.post(rid, sid=sid, client=client)
                    self.assertEqual(res.json()["error"]["code"], reason)
            finally:
                release.set()
            self.assertEqual(future.result().status_code, 200)
        self.assertEqual(len(self.calls), 1)

    def test_metrics_trace_and_logs_do_not_contain_payloads(self):
        with self.assertLogs("nexus.access") as capture:
            res = self.post("private-id")
            self.post("private-id")
        metrics = self.client.get("/metrics", headers=auth(METRICS)).text
        self.assertIn('nexus_daily_micros{state="done"} 12.0', metrics)
        self.assertIn('nexus_cost_micros_total{alias="fast"} 12.0', metrics)
        self.assertIn('nexus_events_total{outcome="replayed"} 1.0', metrics)
        self.client.app.state.telemetry.provider.force_flush()
        spans = self.exporter.get_finished_spans()
        self.assertTrue(
            any(
                s.name == "nexus.provider"
                and s.context.trace_id == int(res.headers["x-nexus-trace-id"], 16)
                for s in spans
            )
        )
        combined = metrics + str(capture.output) + str([span.to_json() for span in spans])
        for marker in (
            "private-prompt",
            "private-answer",
            "private-id",
            CLIENT,
            METRICS,
            "fake-provider-credential",
        ):
            self.assertNotIn(marker, combined)

    def test_key_change_fails_closed_and_readiness_checks_storage(self):
        with self.assertRaisesRegex(RuntimeError, "key mismatch"):
            Ledger(
                self.cfg.model_copy(update={"data_key": SecretStr(Fernet.generate_key().decode())})
            )
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("PRAGMA user_version=999")
        self.assertEqual(self.client.get("/ready").status_code, 503)
        self.assertEqual(self.client.get("/health").status_code, 200)
        self.assertEqual(self.post().status_code, 503)
        self.assertFalse(self.calls)

    def test_unexpected_cost_is_settled_and_next_call_denied(self):
        client = self.start(self.cfg.model_copy(update={"daily_limit": 100}))
        more = completion()
        more["usage"] = {"prompt_tokens": 100, "completion_tokens": 8, "total_tokens": 108}
        self.handler = lambda req: httpx.Response(200, json=more)
        self.assertEqual(self.post(client=client).status_code, 200)
        self.assertEqual(self.rows(), [("done", 116, 94)])
        self.assertEqual(self.post("second", client=client).status_code, 429)
        self.assertIn(
            'nexus_events_total{outcome="reservation_exceeded"} 1.0',
            client.get("/metrics", headers=auth(METRICS)).text,
        )

    def test_redirect_never_gets_credentials(self):
        self.handler = lambda req: httpx.Response(307, headers={"location": "https://example.org/"})
        self.assertEqual(self.post().status_code, 502)
        self.assertEqual(len(self.calls), 1)

    def test_session_pin_never_silently_changes_model(self):
        self.assertEqual(self.post().status_code, 200)
        different = self.cfg.models["fast"].model_copy(update={"model": "changed"})
        client = self.start(
            self.cfg.model_copy(update={"models": {**self.cfg.models, "fast": different}})
        )
        self.assertEqual(
            self.post("retry", client=client).json()["error"]["code"], "session_model_changed"
        )
        self.assertEqual(self.post("fresh", client=client, sid="other").status_code, 200)
