"""Verificador leve de links e vagas ainda abertas."""

from __future__ import annotations

import urllib.error
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from . import common
from .filters import CLOSED_JOB_RE


def check_job_liveness(url: str, timeout: int = 12) -> tuple[str, str]:
    """Verifica se uma vaga ainda está aberta. Retorna ('active'|'closed'|'unverified', motivo)."""
    u = str(url or "").strip()
    if not u.startswith(("http://", "https://")):
        return "unverified", "missing_url"
    low = u.lower()
    try:
        body = common._fetch_text(u, timeout=timeout)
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

    if "pandape.infojobs.com.br" in low:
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


def verify_jobs_liveness(jobs: list[dict[str, Any]], stats: dict) -> list[dict[str, Any]]:
    """Verifica links das vagas aprovadas, removendo apenas vagas confirmadas como encerradas."""
    surviving: list[dict[str, Any]] = []
    to_check: list[tuple[int, dict[str, Any]]] = []
    already_fresh = ("gupy_empresas", "pandape_empresas", "solides_portal")

    for idx, job in enumerate(jobs):
        if job.get("fonte") in already_fresh:
            job["link_status"] = "active"
        else:
            to_check.append((idx, job))

    results: dict[int, tuple[str, str]] = {}
    if to_check:
        with ThreadPoolExecutor(max_workers=4) as pool:
            futs = {pool.submit(check_job_liveness, j.get("link_vaga", "")): idx for idx, j in to_check}
            for fut in as_completed(futs):
                idx = futs[fut]
                try:
                    results[idx] = fut.result()
                except Exception as exc:
                    results[idx] = ("unverified", f"err_{type(exc).__name__}")

    for idx, job in enumerate(jobs):
        if job.get("fonte") in already_fresh:
            surviving.append(job)
            continue
        status, _reason = results.get(idx, ("unverified", "unknown"))
        if status == "closed":
            stats["skipped_closed_link"] = stats.get("skipped_closed_link", 0) + 1
            continue
        job["link_status"] = status
        surviving.append(job)

    return surviving
