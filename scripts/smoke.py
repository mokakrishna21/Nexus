"""Probe the local gateway. Only --send can trigger a billable request."""

import argparse
import json
import os
import sys
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import uuid4


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--send", action="store_true", help="Send a billable test completion")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    token = os.environ.get("NEXUS_CLIENT_TOKEN")
    if not token:
        sys.exit("Set NEXUS_CLIENT_TOKEN to a configured gateway client token.")
    base = f"http://127.0.0.1:{args.port}"
    client = build_opener(ProxyHandler({}), NoRedirect())
    headers = {
        "Authorization": "Bearer " + token,
        "Content-Type": "application/json",
        "x-nexus-request-id": uuid4().hex,
    }
    data = json.dumps(
        {
            "model": "nexus-auto",
            "max_completion_tokens": 32,
            "messages": [{"role": "user", "content": "Reply with OK."}],
        }
    ).encode()
    try:
        with client.open(base + "/ready", timeout=5) as ready:
            if json.load(ready).get("status") != "ready":
                sys.exit("Gateway is not ready.")
        req = Request(base + "/v1/routing/predict", data, headers)
        with client.open(req, timeout=10) as response:
            prediction = json.load(response)
        if "reserved_micros" not in prediction:
            sys.exit("Expected the live gateway.")
        print("Preview", prediction["alias"], prediction["reserved_micros"], "microdollars")
        if args.send:
            req = Request(base + "/v1/chat/completions", data, headers)
            with client.open(req, timeout=200) as response:
                body = json.load(response)
                print("Trace", response.headers["x-nexus-trace-id"])
                print("Settled", body["nexus"]["charged_micros"], "microdollars")
    except HTTPError as exc:
        sys.exit(f"Gateway returned HTTP {exc.code}. Check the gateway logs.")
    except (URLError, TimeoutError):
        sys.exit("Gateway connection failed. Verify the ledger before repeating a paid call.")


if __name__ == "__main__":
    main()
