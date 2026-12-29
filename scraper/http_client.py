"""Rate-limited HTTP client helpers shared across UK retailer scrapers and spec lookups.

Provides a process-wide :class:`HostRateLimiter` that caps concurrent requests per host
and enforces a minimum interval + ``Retry-After`` backoff on 429/503 responses.

Workaround notes:
    - Strict Shopify/manufacturer hosts (``computerorbit.com``, ``siliconpoweruk.com``,
      ``www.corsair.com``, ``www.gskill.com``, etc.) receive dedicated ``(1, 1.0–2.5s)``
      ceilings in ``_HOST_LIMIT_OVERRIDES`` so burst scans do not trigger edge bans.
    - Pacing sleeps occur only while holding the target hostname's lock inside
      :meth:`HostRateLimiter.acquire_slot`, preventing a throttled domain from blocking other stores.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Dict, Optional
from urllib.parse import urlparse

import requests

from .shm_cache import shm_load_json, shm_save_json


DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-GB,en;q=0.9",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}


# Conservative per-domain overrides for storefronts with strict anti-burst/429 limits:
# (max_concurrent_requests, min_interval_seconds)
_HOST_LIMIT_OVERRIDES: Dict[str, tuple[int, float]] = {
    "computerorbit.com": (1, 2.5),
    "www.computerorbit.com": (1, 2.5),
    "siliconpoweruk.com": (1, 2.5),
    "www.siliconpoweruk.com": (1, 2.5),
    "mcp.shop.com": (1, 0.6),
    "www.corsair.com": (1, 1.0),
    "www.gskill.com": (1, 1.0),
    "www.kingston.com": (1, 1.0),
    "www.teamgroupinc.com": (1, 1.0),
    "pcpartsuk.co.uk": (1, 0.8),
    "www.pcpartsuk.co.uk": (1, 0.8),
    "backtotheoffice.co.uk": (1, 0.8),
    "www.backtotheoffice.co.uk": (1, 0.8),
}


class HostRateLimiter:
    """Thread-safe per-domain concurrency cap, request spacing, and 429/503 backoff."""

    def __init__(self, max_per_host: int = 2, min_interval_s: float = 0.4, *, persist_shm: bool = False) -> None:
        """Initialize per-host concurrency and pacing limits."""
        self.max_per_host = max(1, max_per_host)
        self.min_interval_s = max(0.0, min_interval_s)
        self._persist_shm = persist_shm
        self._guard = threading.Lock()
        self._semaphores: Dict[str, threading.Semaphore] = {}
        self._host_locks: Dict[str, threading.Lock] = {}
        self._next_allowed: Dict[str, float] = {}
        self._backoff_wall: Dict[str, float] = {}
        if self._persist_shm:
            self._load_shm_backoffs()

    def _load_shm_backoffs(self) -> None:
        """Hydrate still-active 429/503 backoff deadlines from volatile ``/dev/shm``."""
        raw = shm_load_json("host_backoffs.json")
        if not raw or not isinstance(raw.get("hosts"), dict):
            return
        now_wall = time.time()
        now_mono = time.monotonic()
        for host, deadline_wall in raw["hosts"].items():
            try:
                rem = float(deadline_wall) - now_wall
            except (TypeError, ValueError):
                continue
            if 0.0 < rem <= 20.0:
                _, hlock = self._get_host_controls(str(host))
                with hlock:
                    self._next_allowed[str(host)] = max(self._next_allowed.get(str(host), 0.0), now_mono + rem)
                    self._backoff_wall[str(host)] = float(deadline_wall)

    def _save_shm_backoffs(self) -> None:
        """Persist active future backoff deadlines to volatile ``/dev/shm``."""
        if not self._persist_shm:
            return
        now_wall = time.time()
        with self._guard:
            active = {h: dl for h, dl in self._backoff_wall.items() if dl > now_wall}
            self._backoff_wall = active
        shm_save_json("host_backoffs.json", {"hosts": active})

    def _get_host_controls(self, host: str) -> tuple[threading.Semaphore, threading.Lock]:
        """Lazily create semaphore and spacing lock for a hostname."""
        with self._guard:
            if host not in self._semaphores:
                cap, _ = _HOST_LIMIT_OVERRIDES.get(host, (self.max_per_host, self.min_interval_s))
                self._semaphores[host] = threading.Semaphore(max(1, cap))
                self._host_locks[host] = threading.Lock()
                self._next_allowed[host] = 0.0
            return self._semaphores[host], self._host_locks[host]

    def acquire_slot(self, url: str) -> tuple[str, threading.Semaphore]:
        """Acquire a per-host concurrency slot and wait out the host's pacing window.

        Sleeps while holding only the host's own ``hlock`` so unrelated retailer hosts
        proceed concurrently without interference. Caller must release the returned semaphore.
        """
        host = urlparse(url).netloc.lower() or "default"
        _, interval = _HOST_LIMIT_OVERRIDES.get(host, (self.max_per_host, self.min_interval_s))
        sem, hlock = self._get_host_controls(host)
        sem.acquire()
        try:
            with hlock:
                now = time.monotonic()
                wait_for = self._next_allowed.get(host, 0.0) - now
                if wait_for > 0:
                    time.sleep(wait_for)
                    now = time.monotonic()
                self._next_allowed[host] = now + max(0.0, interval)
        except Exception:
            sem.release()
            raise
        return host, sem

    def apply_backoff(self, host: str, delay_s: float) -> None:
        """Push the host's next allowed request time forward after a 429/503 response."""
        _, hlock = self._get_host_controls(host)
        clamped = max(0.5, min(delay_s, 20.0))
        with hlock:
            target = time.monotonic() + clamped
            if target > self._next_allowed.get(host, 0.0):
                self._next_allowed[host] = target
            if self._persist_shm:
                with self._guard:
                    self._backoff_wall[host] = time.time() + clamped
        if self._persist_shm:
            self._save_shm_backoffs()


_GLOBAL_LIMITER = HostRateLimiter(max_per_host=2, min_interval_s=0.4, persist_shm=True)


def _parse_retry_after(resp: requests.Response, attempt: int) -> float:
    """Parse numeric ``Retry-After`` seconds header or compute linear fallback backoff."""
    raw = resp.headers.get("Retry-After", "").strip()
    if raw:
        try:
            return float(raw)
        except ValueError:
            pass
    return 2.0 * (attempt + 1)


def _polite_request(
    method: str,
    url: str,
    *,
    headers: Optional[Dict[str, str]] = None,
    params: Optional[Dict[str, str]] = None,
    json_body: Optional[Any] = None,
    timeout: int = 12,
    max_retries: int = 2,
    limiter: Optional[HostRateLimiter] = None,
) -> requests.Response:
    """Perform an HTTP request respecting per-host rate limits and 429/503 Retry-After."""
    lim = limiter or _GLOBAL_LIMITER
    req_headers = headers or DEFAULT_HEADERS
    last_resp: Optional[requests.Response] = None

    for attempt in range(max_retries + 1):
        host, sem = lim.acquire_slot(url)
        try:
            req_kwargs: Dict[str, Any] = {
                "headers": req_headers,
                "params": params,
                "timeout": timeout,
                "allow_redirects": True,
            }
            if method == "POST":
                req_kwargs["json"] = json_body
                resp = requests.post(url, **req_kwargs)
            else:
                resp = requests.get(url, **req_kwargs)
        finally:
            sem.release()

        last_resp = resp
        if resp.status_code in (429, 503) and attempt < max_retries:
            delay = _parse_retry_after(resp, attempt)
            lim.apply_backoff(host, delay)
            continue
        return resp

    assert last_resp is not None
    return last_resp


def polite_get(
    url: str,
    *,
    headers: Optional[Dict[str, str]] = None,
    params: Optional[Dict[str, str]] = None,
    timeout: int = 12,
    max_retries: int = 2,
    limiter: Optional[HostRateLimiter] = None,
) -> requests.Response:
    """Perform an HTTP GET respecting per-host rate limits and 429/503 Retry-After."""
    return _polite_request(
        "GET",
        url,
        headers=headers,
        params=params,
        timeout=timeout,
        max_retries=max_retries,
        limiter=limiter,
    )


def polite_post(
    url: str,
    *,
    headers: Optional[Dict[str, str]] = None,
    params: Optional[Dict[str, str]] = None,
    json_body: Optional[Any] = None,
    timeout: int = 15,
    max_retries: int = 1,
    limiter: Optional[HostRateLimiter] = None,
) -> requests.Response:
    """Perform an HTTP POST respecting per-host rate limits and 429/503 Retry-After."""
    return _polite_request(
        "POST",
        url,
        headers=headers,
        params=params,
        json_body=json_body,
        timeout=timeout,
        max_retries=max_retries,
        limiter=limiter,
    )
