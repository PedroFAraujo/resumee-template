"""Cliente HTTP resiliente com pool de conexões, semáforo por domínio, retry e cap de leitura."""

from __future__ import annotations

import datetime as dt
import email.utils
import json
import random
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

try:
    import httpx  # type: ignore
except ImportError:  # pragma: no cover
    httpx = None  # type: ignore[assignment]

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
)

RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


def parse_retry_after(raw_value: str | None, *, max_wait: float = 30.0) -> float | None:
    """Interpreta cabeçalho Retry-After em segundos ou data HTTP."""
    val = str(raw_value or "").strip()
    if not val:
        return None
    try:
        secs = float(val)
        return max(0.0, min(max_wait, secs))
    except ValueError:
        pass
    try:
        parsed_dt = email.utils.parsedate_to_datetime(val)
        if parsed_dt.tzinfo is None:
            parsed_dt = parsed_dt.replace(tzinfo=dt.timezone.utc)
        delta = (parsed_dt - dt.datetime.now(dt.timezone.utc)).total_seconds()
        return max(0.0, min(max_wait, delta))
    except (TypeError, ValueError):
        return None


class ResilientHttpClient:
    """Cliente HTTP thread-safe usando httpx quando disponível e urllib como fallback."""

    def __init__(
        self,
        *,
        per_domain_limit: int = 3,
        max_retries: int = 3,
        backoff_base: float = 0.8,
        backoff_cap: float = 30.0,
        sleep_fn: Callable[[float], None] = time.sleep,
        client: Any = None,
    ) -> None:
        self.per_domain_limit = max(1, int(per_domain_limit))
        self.max_retries = max(0, int(max_retries))
        self.backoff_base = float(backoff_base)
        self.backoff_cap = float(backoff_cap)
        self._sleep = sleep_fn
        self._sem_lock = threading.Lock()
        self._domain_semaphores: dict[str, threading.BoundedSemaphore] = {}
        self._external_client = client
        self._httpx_client = (
            client
            if client is not None
            else (
                httpx.Client(
                    follow_redirects=True,
                    limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
                )
                if httpx is not None
                else None
            )
        )

    def _get_semaphore(self, url: str) -> threading.BoundedSemaphore:
        host = urlsplit(url).netloc.lower() or "default"
        with self._sem_lock:
            sem = self._domain_semaphores.get(host)
            if sem is None:
                sem = threading.BoundedSemaphore(self.per_domain_limit)
                self._domain_semaphores[host] = sem
            return sem

    def _compute_delay(self, attempt: int, retry_after: str | None = None) -> float:
        ra = parse_retry_after(retry_after, max_wait=self.backoff_cap)
        if ra is not None:
            return ra
        base_delay = min(self.backoff_cap, self.backoff_base * (2**attempt))
        return float(base_delay + random.uniform(0.0, 0.25))

    @staticmethod
    def _default_headers(headers: dict[str, str] | None = None) -> dict[str, str]:
        hdrs = {
            "User-Agent": USER_AGENT,
            "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
        }
        if headers:
            hdrs.update(headers)
        return hdrs

    def _request_once_httpx(
        self,
        method: str,
        url: str,
        *,
        timeout: float,
        headers: dict[str, str],
        json_body: dict[str, Any] | None = None,
        max_bytes: int | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        assert self._httpx_client is not None
        if method == "GET" and max_bytes is not None:
            with self._httpx_client.stream(
                "GET",
                url,
                headers=headers,
                timeout=timeout,
            ) as resp:
                resp_headers = {str(k): str(v) for k, v in resp.headers.items()}
                if resp.status_code >= 400:
                    return int(resp.status_code), resp_headers, resp.read()
                buf = bytearray()
                for chunk in resp.iter_bytes(chunk_size=16384):
                    if not chunk:
                        continue
                    remaining = max_bytes - len(buf)
                    if remaining <= 0:
                        break
                    buf.extend(chunk[:remaining])
                    if len(buf) >= max_bytes:
                        break
                return int(resp.status_code), resp_headers, bytes(buf)

        if method == "POST":
            resp = self._httpx_client.post(url, json=json_body, headers=headers, timeout=timeout)
        else:
            resp = self._httpx_client.get(url, headers=headers, timeout=timeout)
        resp_headers = {str(k): str(v) for k, v in resp.headers.items()}
        raw_content = resp.content
        if max_bytes is not None and len(raw_content) > max_bytes:
            raw_content = raw_content[:max_bytes]
        return int(resp.status_code), resp_headers, raw_content

    def _request_once_urllib(
        self,
        method: str,
        url: str,
        *,
        timeout: float,
        headers: dict[str, str],
        json_body: dict[str, Any] | None = None,
        max_bytes: int | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        data = json.dumps(json_body).encode("utf-8") if json_body is not None else None
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                resp_headers = {str(k): str(v) for k, v in resp.headers.items()}
                status = int(getattr(resp, "status", 200))
                if max_bytes is None:
                    return status, resp_headers, resp.read()
                buf = bytearray()
                while len(buf) < max_bytes:
                    chunk = resp.read(min(16384, max_bytes - len(buf)))
                    if not chunk:
                        break
                    buf.extend(chunk)
                return status, resp_headers, bytes(buf)
        except urllib.error.HTTPError as exc:
            resp_headers = {str(k): str(v) for k, v in (exc.headers.items() if exc.headers else [])}
            code = int(exc.code)
            try:
                exc.close()
            except Exception:
                pass
            return code, resp_headers, b""

    def _execute_with_retry(
        self,
        method: str,
        url: str,
        *,
        timeout: float,
        headers: dict[str, str],
        json_body: dict[str, Any] | None = None,
        max_bytes: int | None = None,
    ) -> bytes:
        sem = self._get_semaphore(url)
        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            with sem:
                try:
                    if self._httpx_client is not None:
                        status, resp_hdrs, body = self._request_once_httpx(
                            method,
                            url,
                            timeout=timeout,
                            headers=headers,
                            json_body=json_body,
                            max_bytes=max_bytes,
                        )
                    else:
                        status, resp_hdrs, body = self._request_once_urllib(
                            method,
                            url,
                            timeout=timeout,
                            headers=headers,
                            json_body=json_body,
                            max_bytes=max_bytes,
                        )
                except Exception as exc:
                    last_exc = exc
                    if attempt < self.max_retries:
                        self._sleep(self._compute_delay(attempt))
                        continue
                    raise

            if status < 400:
                return body

            if status in RETRYABLE_STATUS_CODES and attempt < self.max_retries:
                ra = resp_hdrs.get("Retry-After") or resp_hdrs.get("retry-after")
                self._sleep(self._compute_delay(attempt, retry_after=ra))
                continue

            raise urllib.error.HTTPError(url, status, f"HTTP {status}", resp_hdrs, None)  # type: ignore[arg-type]

        if last_exc is not None:
            raise last_exc
        raise RuntimeError(f"Falha HTTP inesperada para {url}")

    def fetch_text(
        self,
        url: str,
        *,
        timeout: int | float = 18,
        headers: dict[str, str] | None = None,
        max_bytes: int | None = None,
    ) -> str:
        raw = self._execute_with_retry(
            "GET",
            url,
            timeout=float(timeout),
            headers=self._default_headers(headers),
            max_bytes=max_bytes,
        )
        return raw.decode("utf-8", errors="ignore")

    def post_json(
        self,
        url: str,
        payload: dict[str, Any],
        *,
        timeout: int | float = 18,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        hdrs = self._default_headers(headers)
        hdrs.setdefault("Content-Type", "application/json")
        hdrs.setdefault("Accept", "application/json")
        raw = self._execute_with_retry(
            "POST",
            url,
            timeout=float(timeout),
            headers=hdrs,
            json_body=payload,
        )
        return json.loads(raw.decode("utf-8", errors="ignore"))

    def close(self) -> None:
        if self._external_client is None and self._httpx_client is not None:
            try:
                self._httpx_client.close()
            except Exception:
                pass


_DEFAULT_CLIENT: ResilientHttpClient | None = None
_DEFAULT_LOCK = threading.Lock()


def get_default_http_client() -> ResilientHttpClient:
    """Retorna singleton thread-safe de ResilientHttpClient."""
    global _DEFAULT_CLIENT
    with _DEFAULT_LOCK:
        if _DEFAULT_CLIENT is None:
            _DEFAULT_CLIENT = ResilientHttpClient()
        return _DEFAULT_CLIENT
