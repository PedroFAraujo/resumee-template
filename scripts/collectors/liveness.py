"""Verificador leve de links e vagas ainda abertas com streaming cap e cache TTL."""

from __future__ import annotations

import datetime as dt
import inspect
import urllib.error
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import storage

from . import common
from .filters import CLOSED_JOB_RE

MAX_LIVENESS_BYTES = 262_144


def _fetch_capped(url: str, timeout: int, max_bytes: int = MAX_LIVENESS_BYTES) -> str:
    """Chama _fetch_text passando max_bytes quando suportado (retrocompatível com mocks)."""
    fn = common._fetch_text
    try:
        sig = inspect.signature(fn)
        if "max_bytes" in sig.parameters:
            return fn(url, timeout=timeout, max_bytes=max_bytes)
    except (TypeError, ValueError):
        pass
    return fn(url, timeout=timeout)


def check_job_liveness(url: str, timeout: int = 12, *, max_bytes: int = MAX_LIVENESS_BYTES) -> tuple[str, str]:
    """Verifica se uma vaga ainda está aberta. Retorna ('active'|'closed'|'unverified', motivo)."""
    u = str(url or "").strip()
    if not u.startswith(("http://", "https://")):
        return "unverified", "missing_url"
    low = u.lower()
    try:
        body = _fetch_capped(u, timeout=timeout, max_bytes=max_bytes)
    except urllib.error.HTTPError as exc:
        code = exc.code
        try:
            exc.close()
        except Exception:
            pass
        if code in (404, 410):
            return "closed", f"http_{code}"
        return "unverified", f"http_{code}"
    except Exception as exc:
        return "unverified", f"net_{type(exc).__name__}"

    if "gupy.io" in low:
        pp = common._extract_next_data(body)
        job = pp.get("job")
        if not isinstance(job, dict) or not job:
            return "closed", "gupy_inactive_or_missing_job"
        st = str(job.get("status") or "").strip().lower()
        if st in ("closed", "cancelled", "canceled", "finished", "expired"):
            return "closed", f"gupy_status_{st}"
        return "active", "gupy_ok"

    if "pandape.infojobs.com.br" in low or ".pandape.com.br" in low:
        if "<h1" not in body.lower() or CLOSED_JOB_RE.search(common.norm_text(common.clean_html(body, max_len=6000))):
            return "closed", "pandape_closed"
        return "active", "pandape_ok"

    if "solides" in low:
        pp = common._extract_next_data(body)
        if pp and not pp.get("vacancy"):
            return "closed", "solides_missing_vacancy"
        if CLOSED_JOB_RE.search(common.norm_text(common.clean_html(body, max_len=6000))):
            return "closed", "solides_closed"
        if not pp:
            if "jobposting" in body.lower():
                return "active", "solides_jsonld_ok"
            return "unverified", "solides_missing_next_data"
        return "active", "solides_ok"

    if CLOSED_JOB_RE.search(common.norm_text(common.clean_html(body, max_len=6000))):
        return "closed", "closed_text_detected"
    return "active", "http_200"


def _unverified_age_days(job: dict[str, Any], today: dt.date | None = None) -> int | None:
    url = str(job.get("link_vaga") or "").strip()
    if url:
        try:
            qs = parse_qs(urlsplit(url).query)
            for key in ("jobAge", "jobage"):
                vals = qs.get(key)
                if vals and vals[0].strip().isdigit():
                    return int(vals[0].strip())
        except ValueError:
            pass
    raw_pub = str(job.get("data_publicacao") or "").strip()[:10]
    if raw_pub:
        parsed = common.tracker.parse_date_any(raw_pub)
        if parsed is not None:
            ref = today or dt.date.today()
            return max(0, (ref - parsed).days)
    return None


def verify_jobs_liveness(
    jobs: list[dict[str, Any]],
    stats: dict,
    *,
    db_path: Path | None = None,
    ttl_hours: int = 12,
    max_unverified_age_days: int = 7,
) -> list[dict[str, Any]]:
    """Verifica links das vagas aprovadas com cache TTL em SQLite, removendo apenas vagas encerradas."""
    surviving: list[dict[str, Any]] = []
    to_check: list[tuple[int, dict[str, Any]]] = []
    already_fresh = ("gupy_empresas", "pandape_empresas", "solides_portal")
    effective_db = db_path or common.tracker._effective_db_path()
    ttl_seconds = max(0, int(ttl_hours) * 3600)

    results: dict[int, tuple[str, str]] = {}
    cache_hits = 0
    for idx, job in enumerate(jobs):
        if job.get("fonte") in already_fresh:
            job["link_status"] = "active"
            continue
        url = str(job.get("link_vaga") or "").strip()
        cached = storage.get_liveness_cached(url, effective_db) if url else None
        if cached is not None:
            results[idx] = cached
            cache_hits += 1
        else:
            to_check.append((idx, job))

    if cache_hits:
        stats["liveness_cache_hits"] = stats.get("liveness_cache_hits", 0) + cache_hits

    if to_check:
        with ThreadPoolExecutor(max_workers=4) as pool:
            futs = {pool.submit(check_job_liveness, j.get("link_vaga", "")): (idx, j) for idx, j in to_check}
            for fut in as_completed(futs):
                idx, j = futs[fut]
                try:
                    res = fut.result()
                except Exception as exc:
                    res = ("unverified", f"err_{type(exc).__name__}")
                results[idx] = res
                url = str(j.get("link_vaga") or "").strip()
                if url and res[0] in ("active", "closed"):
                    storage.put_liveness_cached(url, res[0], res[1], effective_db, ttl_seconds=ttl_seconds)

    for idx, job in enumerate(jobs):
        if job.get("fonte") in already_fresh:
            surviving.append(job)
            continue
        status, _reason = results.get(idx, ("unverified", "unknown"))
        if status == "closed":
            stats["skipped_closed_link"] = stats.get("skipped_closed_link", 0) + 1
            continue
        if status == "unverified":
            age_days = _unverified_age_days(job)
            if age_days is not None and age_days > max(1, int(max_unverified_age_days)):
                stats["skipped_unverified_stale"] = stats.get("skipped_unverified_stale", 0) + 1
                continue
            alerts = list(job.get("alerta_triagem") or [])
            msg = "Link não verificável — confirmar se vaga segue aberta"
            if msg not in alerts:
                alerts.append(msg)
            job["alerta_triagem"] = alerts
            if isinstance(job.get("score_heuristico"), (int, float)):
                job["score_heuristico"] = max(0, int(job["score_heuristico"]) - 10)
        job["link_status"] = status
        surviving.append(job)

    return surviving
