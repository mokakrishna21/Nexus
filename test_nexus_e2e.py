"""Loopback test of the live server, SDK wire protocol, SQLite restart and OTLP export."""

import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
from cryptography.fernet import Fernet
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
)

from test_nexus_live import CHAT, PAYLOAD, auth, completion


class LoopbackTests(unittest.TestCase):
    def test_live_http_restart_and_trace_export(self):
        traces = []
        calls = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                if self.path == "/v1/traces":
                    traces.append(ExportTraceServiceRequest.FromString(body))
                    content, kind = b"", "application/x-protobuf"
                elif self.path == CHAT:
                    calls.append((self.headers["Authorization"], json.loads(body)))
                    content, kind = json.dumps(completion()).encode(), "application/json"
                else:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)

        directory = self.enterContext(tempfile.TemporaryDirectory())
        upstream = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), Handler))
        thread = threading.Thread(target=upstream.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(upstream.shutdown)
        base = f"http://127.0.0.1:{upstream.server_port}/v1"
        env = {
            k: v for k, v in os.environ.items() if not k.startswith(("OPENAI_", "OTEL_", "NEXUS_"))
        }
        key = secrets.token_urlsafe(32)
        env.update(
            NEXUS_DB=str(Path(directory) / "live.db"),
            NEXUS_BASE_URL=base,
            OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=base + "/traces",
            NO_PROXY="127.0.0.1",
            no_proxy="127.0.0.1",
            OTEL_TRACES_SAMPLER="always_on",
            OPENAI_API_KEY="loopback-only",
            NEXUS_CLIENT_KEYS=json.dumps({"test": key}),
            NEXUS_DATA_KEY=Fernet.generate_key().decode(),
            NEXUS_METRICS_KEY=secrets.token_urlsafe(32),
            NEXUS_DAILY_MICROS="2000",
            NEXUS_MODELS=json.dumps(
                {
                    "fast": {
                        "model": "small",
                        "tier": 1,
                        "context": 4096,
                        "input_rate": 1000000,
                        "output_rate": 2000000,
                        "cached_rate": 250000,
                    }
                }
            ),
        )

        @contextmanager
        def running():
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "uvicorn",
                    "nexus_live:create_app",
                    "--factory",
                    "--no-access-log",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(port),
                ],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
            try:
                with httpx.Client(
                    base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=15
                ) as client:
                    for _ in range(300):
                        if proc.poll() is not None:
                            self.fail("Uvicorn stopped during startup")
                        try:
                            if client.get("/ready").status_code == 200:
                                break
                        except httpx.ConnectError:
                            pass
                        time.sleep(0.1)
                    else:
                        self.fail("Readiness timeout")
                    yield client
            finally:
                proc.terminate()
                try:
                    output = proc.communicate(timeout=15)[0]
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.communicate()
                    self.fail("Uvicorn shutdown timed out")
                for marker in [key, "private-prompt", "private-answer", "loopback-only"]:
                    self.assertNotIn(marker.encode(), output)

        headers = {**auth(key), "x-nexus-request-id": "restart-test"}
        with running() as first:
            port = str(first.base_url.port)
            smoke = subprocess.run(
                [sys.executable, "scripts/smoke.py", "--port", port],
                check=False,
                env={**env, "NEXUS_CLIENT_TOKEN": key},
                capture_output=True,
                timeout=15,
            )
            self.assertEqual(smoke.returncode, 0, smoke.stderr)
            self.assertIn(b"Preview fast", smoke.stdout)
            self.assertFalse(calls)
            response = first.post(CHAT, headers=headers, json=PAYLOAD)
            self.assertEqual(response.status_code, 200, response.text)
            trace = response.headers["x-nexus-trace-id"]
        with running() as second:
            replay = second.post(CHAT, headers=headers, json=PAYLOAD)
            self.assertEqual(response.json(), replay.json())
            self.assertEqual(replay.headers["x-nexus-replayed"], "true")
            metrics = second.get("/metrics", headers=auth(env["NEXUS_METRICS_KEY"])).text
            self.assertIn('nexus_daily_micros{state="done"} 12.0', metrics)
        self.assertEqual(
            calls,
            [
                (
                    "Bearer loopback-only",
                    {**PAYLOAD, "model": "small", "stream": False, "store": False},
                )
            ],
        )
        names = {
            s.name
            for t in traces
            for rs in t.resource_spans
            for ss in rs.scope_spans
            for s in ss.spans
            if s.trace_id.hex() == trace
        }
        self.assertEqual(names, {"nexus.chat", "nexus.select", "nexus.provider", "nexus.settle"})
