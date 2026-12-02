"""Ask GitHub to run the bhavcopy check once.

GitHub's own schedule has not been starting this repository. This runs from
this Mac every 15 minutes and starts the check only on weekday evenings.
The GitHub credential stays in the macOS keychain.
"""

from __future__ import annotations

import base64
import json
import subprocess
import urllib.error
import urllib.request
from datetime import datetime

from service import IST, in_window

DISPATCH_URL = "https://api.github.com/repos/prshntjjl/bhavcopy_update/actions/workflows/bhavcopy.yml/dispatches"


def github_credentials() -> tuple[str, str]:
    completed = subprocess.run(
        ["/usr/local/bin/git", "credential", "fill"],
        input="protocol=https\nhost=github.com\n\n",
        text=True,
        capture_output=True,
        timeout=20,
        check=False,
    )
    values: dict[str, str] = {}
    for line in completed.stdout.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            values[key] = value
    user = values.get("username", "")
    password = values.get("password", "")
    if completed.returncode != 0 or not user or not password:
        raise RuntimeError("GitHub credential is not available in the keychain")
    return user, password


def dispatch() -> int:
    user, password = github_credentials()
    request = urllib.request.Request(
        DISPATCH_URL,
        data=json.dumps({"ref": "main"}).encode(),
        headers={"Accept": "application/vnd.github+json", "Content-Type": "application/json", "User-Agent": "bhavcopy"},
        method="POST",
    )
    token = f"{user}:{password}"
    password = ""
    request.add_header("Authorization", "Basic " + base64.b64encode(token.encode()).decode())
    token = ""
    try:
        with urllib.request.urlopen(request, timeout=25) as response:
            return response.status
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:180]
        raise RuntimeError(f"GitHub did not start the check: HTTP {exc.code} {detail}") from None


def main() -> None:
    now = datetime.now(IST)
    if not in_window(now):
        print(f"{now.strftime('%d %b %H:%M IST')} outside the weekday evening window", flush=True)
        return
    status = dispatch()
    print(f"{now.strftime('%d %b %H:%M IST')} github check started {status}", flush=True)


if __name__ == "__main__":
    main()
