from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

HOST = "stake.com"
USER_AGENT = "stake-api"


class StakeError(Exception):
    def __init__(self, message: str, *, status: int | None = None, errors: list | None = None):
        super().__init__(message)
        self.status = status
        self.errors = errors or []


class ChallengeRequired(StakeError):
    """Cloudflare rejected the request."""


class Http:
    def __init__(self, api_key: str, user_agent: str = "", cf_clearance: str = "", timeout: float = 60):
        self.timeout = timeout
        self.headers = {
            "content-type": "application/json",
            "user-agent": user_agent or USER_AGENT,
            "x-access-token": api_key,
        }
        if cf_clearance:
            self.headers["cookie"] = f"cf_clearance={cf_clearance}"

    def fetch(self, method: str, path: str, *, body=None, headers: dict | None = None, retries: int = 6) -> str:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(f"https://{HOST}{path}", data, self.headers | (headers or {}), method=method)
        for attempt in range(retries + 1):
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as r:
                    return r.read().decode()
            except urllib.error.HTTPError as e:
                if e.headers.get("cf-mitigated"):
                    raise ChallengeRequired("blocked by Cloudflare, a cf_clearance cookie is needed", status=e.code) from None
                if e.code != 429 or attempt == retries:
                    text = e.read().decode(errors="replace")[:200]
                    raise StakeError(f"{method} {path}: HTTP {e.code} {text}", status=e.code) from None
                wait = e.headers.get("retry-after", "")
                time.sleep(float(wait) if wait.isdigit() else min(60, 5 * 2**attempt))
