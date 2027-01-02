"""Write private credentials once, without echoing or replacing existing keys."""

import json
import os
import secrets
from pathlib import Path


def main():
    path = Path(__file__).resolve().parents[1] / ".env.self-hosted"
    variables = {
        "NEXUS_DATA_KEY": secrets.token_urlsafe(32) + "=",
        "NEXUS_METRICS_KEY": secrets.token_urlsafe(32),
        "NEXUS_CLIENT_KEYS": json.dumps({"app": secrets.token_urlsafe(32)}),
    }
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode=0o600)
    except FileExistsError:
        raise SystemExit("Existing credential file left unchanged.") from None
    with os.fdopen(fd, "w") as stream:
        for key, value in variables.items():
            stream.write(f"{key}='{value}'\n")
    print("Created .env.self-hosted. Back it up privately before deployment.")


if __name__ == "__main__":
    main()
