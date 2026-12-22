"""HTTP with retries and rate-limit handling. Error messages never include request headers."""
import time

RETRY_STATUS = {429, 500, 502, 503, 504}


class HttpError(Exception):
    pass


def _rate_limit_wait(r, now):
    if r.headers.get("Retry-After"):
        return float(r.headers["Retry-After"])
    if r.headers.get("X-RateLimit-Remaining") == "0" and r.headers.get("X-RateLimit-Reset"):
        return max(0.0, float(r.headers["X-RateLimit-Reset"]) - now) + 1
    return None


def request(session, method, url, retries=5, sleep=time.sleep, clock=time.time, max_wait=3700, **kw):
    kw.setdefault("timeout", 60)
    for attempt in range(retries + 1):
        try:
            r = session.request(method, url, **kw)
        except Exception as e:  # network error: retry with backoff
            if attempt == retries:
                raise HttpError(f"{method} {url}: {type(e).__name__}") from None
            sleep(min(2 ** attempt, 30))
            continue
        wait = _rate_limit_wait(r, clock()) if r.status_code in (403, 429) else None
        if r.status_code in RETRY_STATUS or wait is not None:
            if attempt == retries:
                raise HttpError(f"{method} {url}: HTTP {r.status_code} after {retries} retries")
            sleep(min(wait if wait is not None else 2 ** attempt, max_wait))
            continue
        if r.status_code >= 400:
            raise HttpError(f"{method} {url}: HTTP {r.status_code}")
        return r
    raise HttpError(f"{method} {url}: failed")
