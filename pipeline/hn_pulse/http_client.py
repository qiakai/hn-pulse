import http.client
import json
import logging
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

logger = logging.getLogger(__name__)


class HttpFetchError(Exception):
    def __init__(self, url: str, message: str, status: int | None = None):
        super().__init__(f"{url}: {message}")
        self.url = url
        self.status = status


class HttpClient:
    def __init__(
        self,
        user_agent: str = "hn-pulse/1.0",
        timeout_sec: float = 10.0,
        max_retries: int = 3,
        retry_backoff_sec: float = 1.0,
    ):
        self.user_agent = user_agent
        self.timeout_sec = timeout_sec
        self.max_retries = max_retries
        self.retry_backoff_sec = retry_backoff_sec
        self._lock = threading.Lock()
        self.stats = {
            "requests_total": 0,
            "requests_failed": 0,
            "retries_total": 0,
            "status_counts": {},
        }

    def _record(self, status: int | str | None, failed: bool = False, retried: bool = False, started: bool = False):
        with self._lock:
            if started:
                self.stats["requests_total"] += 1
            if status is not None:
                key = str(status)
                self.stats["status_counts"][key] = self.stats["status_counts"].get(key, 0) + 1
            if failed:
                self.stats["requests_failed"] += 1
            if retried:
                self.stats["retries_total"] += 1

    def get_json(self, base_url: str, params: dict | None = None, timeout_sec: float | None = None):
        url = base_url
        if params:
            qs = urllib.parse.urlencode(params, doseq=True)
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}{qs}"
        timeout = timeout_sec if timeout_sec is not None else self.timeout_sec

        last_err: Exception | None = None
        for attempt in range(self.max_retries + 1):
            self._record(None, started=True)
            try:
                req = urllib.request.Request(url, headers={"User-Agent": self.user_agent, "Accept": "application/json"})
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    status = getattr(resp, "status", 200)
                    raw = resp.read()
                self._record(status)
                if not raw:
                    return None
                return json.loads(raw.decode("utf-8"))
            except urllib.error.HTTPError as e:
                code = e.code
                last_err = e
                if code not in (429, 500, 502, 503, 504):
                    self._record(code, failed=True)
                    raise HttpFetchError(url, f"HTTP {code}", status=code) from e
                retry_after = e.headers.get("Retry-After") if e.headers else None
                delay = self.retry_backoff_sec * (2 ** attempt)
                if retry_after and retry_after.isdigit():
                    delay = max(delay, min(float(retry_after), 30.0))
            except (urllib.error.URLError, TimeoutError, ssl.SSLError, http.client.HTTPException, OSError) as e:
                last_err = e

            if attempt < self.max_retries:
                self._record("retry", failed=False, retried=True)
                delay = self.retry_backoff_sec * (2 ** attempt)
                logger.warning("request failed (attempt %d/%d), retrying in %.1fs: %s", attempt + 1, self.max_retries + 1, delay, url)
                time.sleep(delay)

        self._record("network_error", failed=True)
        raise HttpFetchError(url, f"request failed after {self.max_retries + 1} attempts: {last_err}")
