"""Single-host CPU inference for small deployments with a dedicated volume."""

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

VOLUME = Path("/var/lib/nexus")
MODEL = "SmolLM2-135M-Instruct"
URL = "http://127.0.0.1:8081"
stopping = False


def shutdown(*_):
    global stopping
    stopping = True


def configure():
    if not VOLUME.is_mount():
        raise RuntimeError(f"Attach a persistent volume at {VOLUME}")
    os.umask(0o077)
    data = VOLUME / "ledger"
    data.mkdir(mode=0o700, exist_ok=True)
    fd = os.open(data, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fchown(fd, 10001, 10001)
        os.fchmod(fd, 0o700)
    finally:
        os.close(fd)
    # Local quota units track tokens at a 1:1 ratio. No external API key or bill.
    model = {
        "model": MODEL,
        "tier": 1,
        "context": 1024,
        "input_rate": 1000000,
        "output_rate": 1000000,
    }
    os.environ.update(
        OPENAI_API_KEY="loopback-only",
        NEXUS_BASE_URL=URL + "/v1",
        NEXUS_DB=str(data / "gateway.sqlite3"),
        NEXUS_MODELS=json.dumps({"local": model}),
        NEXUS_CONCURRENCY="1",
        NEXUS_MAX_OUTPUT="64",
    )
    os.environ.setdefault("NEXUS_DAILY_MICROS", "10000")
    os.environ.setdefault("NEXUS_RPM", "6")


def stop(proc):
    if proc is not None and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=55)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def main():
    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    configure()
    port = int(os.environ["PORT"])
    if port == 8081 or not 1024 <= port <= 65535:
        raise RuntimeError("Use an unprivileged PORT other than 8081")
    # Neither child runs as root. The model cannot read the ledger or service secrets.
    server = subprocess.Popen(
        [
            "/opt/llama/llama-server",
            "-m",
            "/opt/model.gguf",
            "--alias",
            MODEL,
            "--host",
            "127.0.0.1",
            "--port",
            "8081",
            "--ctx-size",
            "1024",
            "--threads",
            "1",
            "--parallel",
            "1",
            "--temp",
            "0",
            "--no-warmup",
        ],
        user=10002,
        group=10002,
        extra_groups=[],
        env={"LD_LIBRARY_PATH": "/opt/llama", "HOME": "/tmp"},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.STDOUT,
    )
    gateway = None
    try:
        probe = build_opener(ProxyHandler({}))
        deadline = time.monotonic() + 80
        while not stopping:
            if server.poll() is not None or time.monotonic() >= deadline:
                raise RuntimeError("Local inference failed to start")
            try:
                with probe.open(URL + "/health", timeout=1) as reply:
                    if reply.status == 200:
                        break
            except OSError:
                pass
            time.sleep(0.25)
        if stopping:
            return
        gateway = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "nexus_live:create_app",
                "--factory",
                "--host",
                "0.0.0.0",
                "--port",
                str(port),
                "--no-access-log",
                "--no-proxy-headers",
                "--limit-concurrency",
                "16",
                "--timeout-graceful-shutdown",
                "50",
            ],
            user=10001,
            group=10001,
            extra_groups=[],
        )
        while not stopping:
            if gateway.poll() is not None or server.poll() is not None:
                raise RuntimeError("A required service stopped")
            time.sleep(0.25)
    finally:
        stop(gateway)
        stop(server)


if __name__ == "__main__":
    main()
