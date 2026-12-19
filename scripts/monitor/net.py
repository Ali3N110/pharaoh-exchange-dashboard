"""HTTP and JSON-RPC helpers: timeouts, retries with exponential backoff, no third-party deps."""
import json
import os
import random
import time
import urllib.error
import urllib.request

UA = "Mozilla/5.0 (compatible; pharaoh-exchange-dashboard; +https://github.com/Ali3N110/pharaoh-exchange-dashboard)"
RETRY_STATUS = {408, 425, 429, 500, 502, 503, 504, 520, 522, 524}


class FetchError(RuntimeError):
    pass


def http_json(url, body=None, tries=5, timeout=60, headers=None, base_delay=2.0):
    """GET (or POST when body is given) and parse JSON. Retries network errors and retryable statuses."""
    data = json.dumps(body).encode() if body is not None else None
    h = {"User-Agent": UA, "Accept": "application/json"}
    if data is not None:
        h["Content-Type"] = "application/json"
    if headers:
        h.update(headers)
    last = None
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, data=data, headers=h)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}"
            if e.code not in RETRY_STATUS:
                break
            retry_after = e.headers.get("Retry-After") if e.headers else None
            if retry_after and retry_after.isdigit():
                time.sleep(min(int(retry_after), 60))
                continue
        except Exception as e:  # noqa: BLE001 (network, timeout, bad JSON)
            last = f"{type(e).__name__}: {e}"
        time.sleep(base_delay * (2 ** attempt) + random.random())
    raise FetchError(f"{_redact(url)}: {last}")


def _redact(url):
    """Never print API keys: strip query strings that carry them."""
    for k in ("api_key", "apikey", "x-api-key", "key="):
        if k in url.lower():
            return url.split("?")[0] + "?<redacted>"
    return url


def rpc(url, method, params=None, tries=5):
    j = http_json(url, {"jsonrpc": "2.0", "id": 1, "method": method,
                        "params": params if params is not None else {}}, tries=tries)
    if "error" in j:
        raise FetchError(f"{method}: {j['error']}")
    return j["result"]


def env_key(name):
    """Optional API key from the environment (GitHub Actions secret). Returns None when absent."""
    v = os.environ.get(name, "").strip()
    return v or None
