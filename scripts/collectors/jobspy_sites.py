"""Coletor para Indeed e Glassdoor via python-jobspy."""

from __future__ import annotations

import datetime as dt
import math
import time
from typing import Any

from . import common
from .base import resolve_connector_status
from .filters import (
    evaluate_location_detail,
    _get_allowed_cities,
    _get_allowed_neighborhoods,
    _get_restricted_regions,
)


def _safe_str(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, float) and math.isnan(val):
        return ""
    s = str(val).strip()
    return "" if s.lower() == "nan" else s


def collect_jobspy_site(site: str, perfil: dict, hours: int, stats: dict) -> list[dict[str, Any]]:
    cfg = perfil.get("fontes_externas", {}).get("jobspy", {})
    if not cfg.get("habilitado", True) or site not in cfg.get("sites", ["indeed", "glassdoor"]):
        stats["connectors"][site] = {"status": "disabled", "raw": 0}
        return []

    try:
        from jobspy import scrape_jobs  # type: ignore
    except ImportError:
        stats["connectors"][site] = {
            "status": "skipped_missing_dependency",
            "raw": 0,
            "detail": "Instale/execute com uv run --with python-jobspy",
        }
        return []

    queries = cfg.get("queries", [])
    limit = int(cfg.get("results_per_query") or 12)
    base_loc = str(cfg.get("localidade") or common.default_city_state_label(perfil) or "").strip()
    country = str(cfg.get("pais") or common.default_country(perfil)).strip()
    allowed_cities = _get_allowed_cities(perfil)
    allowed_neighborhoods = _get_allowed_neighborhoods(perfil)
    restricted_regions = _get_restricted_regions(perfil)
    outside_geo_spec = common.rules.build_outside_geo_spec(perfil)
    raw_items: list[dict[str, Any]] = []
    errors: list[str] = []
    consecutive_timeouts = 0
    max_consecutive_timeouts = max(1, int(cfg.get("max_consecutive_timeouts") or 2))
    circuit_open = False

    for idx, qitem in enumerate(queries):
        if circuit_open:
            break
        termo = str(qitem.get("termo") or "").strip()
        frente = str(qitem.get("frente") or "")
        if not termo:
            continue
        locs = [base_loc] if base_loc else []
        if qitem.get("incluir_remoto") and site == "indeed":
            locs.append(country)
        if not locs:
            locs = [country]

        for loc in locs:
            if idx > 0 or loc != locs[0]:
                time.sleep(1.5)
            t_req = time.monotonic()
            try:
                df = scrape_jobs(
                    site_name=[site],
                    search_term=termo,
                    location=loc,
                    results_wanted=limit,
                    hours_old=hours,
                    country_indeed=country,
                )
                elapsed = time.monotonic() - t_req
                if (df is None or len(df) == 0) and elapsed >= 14.0:
                    consecutive_timeouts += 1
                    if consecutive_timeouts >= max_consecutive_timeouts:
                        errors.append(
                            f"circuit_breaker: {site} interrompido após {consecutive_timeouts} timeouts consecutivos"
                        )
                        circuit_open = True
                        break
                    continue
                consecutive_timeouts = 0
                if df is None or len(df) == 0:
                    continue
                for rec in df.to_dict(orient="records"):
                    title = _safe_str(rec.get("title"))
                    if not title:
                        continue
                    company = _safe_str(rec.get("company")) or "Não informado"
                    job_url = _safe_str(rec.get("job_url_direct")) or _safe_str(rec.get("job_url"))
                    loc_val = _safe_str(rec.get("location")) or loc
                    is_rem = (
                        bool(rec.get("is_remote"))
                        if rec.get("is_remote") is not None and not (isinstance(rec.get("is_remote"), float) and math.isnan(rec.get("is_remote")))
                        else False
                    )
                    wfh = _safe_str(rec.get("work_from_home_type"))
                    loc_ev = evaluate_location_detail(
                        loc_val,
                        wfh,
                        is_remote_flag=is_rem,
                        allowed_cities=allowed_cities,
                        allowed_neighborhoods=allowed_neighborhoods,
                        restricted_regions=restricted_regions,
                        outside_geo_spec=outside_geo_spec,
                    )
                    desc = _safe_str(rec.get("description"))
                    pub = _safe_str(rec.get("date_posted")) or dt.date.today().isoformat()
                    site_emp = _safe_str(rec.get("company_url_direct")) or _safe_str(rec.get("company_url")) or "Não informado"
                    tipo = common._infer_portal_from_url(job_url, site)
                    cand = common._normalize_candidate(
                        fonte=site,
                        tipo_candidatura=tipo,
                        frente=frente,
                        cargo=title,
                        empresa=company,
                        localidade_modelo=loc_ev.label,
                        data_publicacao=pub[:10],
                        link_vaga=job_url,
                        descricao=desc,
                        site_empresa=site_emp,
                    )
                    raw_items.append(cand)
            except Exception as exc:
                err_txt = common.project_common.redact_secrets(str(exc))
                errors.append(f"{termo} ({loc}): {err_txt}")
                low_err = str(exc).lower()
                if isinstance(exc, TimeoutError) or "timeout" in low_err or "timed out" in low_err:
                    consecutive_timeouts += 1
                    if consecutive_timeouts >= max_consecutive_timeouts:
                        errors.append(
                            f"circuit_breaker: {site} interrompido após {consecutive_timeouts} timeouts consecutivos"
                        )
                        circuit_open = True
                        break

    stats["connectors"][site] = {
        "status": resolve_connector_status(len(raw_items), errors),
        "queries": len(queries),
        "raw": len(raw_items),
        "errors": errors[:5],
    }
    return raw_items
