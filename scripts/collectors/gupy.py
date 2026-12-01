"""Coletores para Gupy Portal e páginas de carreiras de empresas na Gupy."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any
from urllib.parse import quote

from . import common
from .filters import (
    _evaluate_location,
    _get_allowed_cities,
    _get_allowed_neighborhoods,
    _get_restricted_regions,
    _infer_frente,
    _is_excluded_seniority,
    _is_excluded_title,
    _is_exclusive_pcd,
    _is_off_domain_title,
    _matches_board_relevance,
)


def collect_gupy_portal(perfil: dict, hours: int, stats: dict) -> list[dict[str, Any]]:
    cfg = perfil.get("fontes_externas", {}).get("gupy_portal", {})
    if not cfg.get("habilitado", True):
        stats["connectors"]["gupy_portal"] = {"status": "disabled", "raw": 0}
        return []

    termos = cfg.get("termos", [])
    inferred_state = common.default_state_name(perfil)
    estados = cfg.get("estados") or ([inferred_state] if inferred_state else [])
    incluir_remoto = bool(cfg.get("incluir_remoto", True))
    allowed_cities = _get_allowed_cities(perfil)
    allowed_neighborhoods = _get_allowed_neighborhoods(perfil)
    restricted_regions = _get_restricted_regions(perfil)
    outside_geo_spec = common.rules.build_outside_geo_spec(perfil)
    raw_items: list[dict[str, Any]] = []
    errors: list[str] = []

    urls_to_fetch: list[tuple[str, str]] = []
    for item in termos:
        termo = str(item.get("termo") or "").strip()
        frente = str(item.get("frente") or "")
        if not termo:
            continue
        q = quote(termo)
        for est in estados:
            est_str = str(est or "").strip()
            if est_str:
                urls_to_fetch.append((frente, f"https://portal.gupy.io/job-search/term={q}&state={quote(est_str)}"))
        if incluir_remoto:
            urls_to_fetch.append((frente, f"https://portal.gupy.io/job-search/term={q}&workplaceTypes[]=remote"))

    def _fetch_one(pair: tuple[str, str]) -> tuple[str, list[dict]]:
        frente_hint, url = pair
        body = common._fetch_text(url, timeout=18)
        pp = common._extract_next_data(body)
        ijl = pp.get("initialJobList") or {}
        jobs = ijl.get("data", []) if isinstance(ijl, dict) else []
        return frente_hint, jobs

    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = {pool.submit(_fetch_one, pair): pair for pair in urls_to_fetch}
        for fut in as_completed(futs):
            pair = futs[fut]
            try:
                frente_hint, jobs = fut.result()
                for j in jobs:
                    j_type = str(j.get("type") or "")
                    title = str(j.get("name") or "").strip()
                    if not title or j_type == "vacancy_type_talent_pool" or "banco de talentos" in common.norm_text(title):
                        continue
                    pub = j.get("publishedDate")
                    if not common._within_window(pub, hours):
                        continue
                    city = str(j.get("city") or "").strip()
                    state = str(j.get("state") or "").strip()
                    loc_parts = [p for p in (city, state) if p]
                    loc_str = ", ".join(loc_parts) if loc_parts else ("Brasil" if j.get("workplaceType") == "remote" else "")
                    wt = str(j.get("workplaceType") or "")
                    allowed_loc, restrita, loc_label = _evaluate_location(
                        loc_str,
                        wt,
                        city=city,
                        state=state,
                        allowed_cities=allowed_cities,
                        allowed_neighborhoods=allowed_neighborhoods,
                        restricted_regions=restricted_regions,
                        outside_geo_spec=outside_geo_spec,
                    )
                    link = common._canonical_gupy_url(j.get("jobUrl", ""), job_id=j.get("id"))
                    cand = common._normalize_candidate(
                        fonte="gupy_portal",
                        tipo_candidatura="Externo (Gupy)",
                        frente=frente_hint,
                        cargo=title,
                        empresa=str(j.get("careerPageName") or "").strip(),
                        localidade_modelo=loc_label,
                        data_publicacao=common._format_pub_date(pub),
                        link_vaga=link,
                        descricao=str(j.get("description") or ""),
                    )
                    cand["_loc_allowed"] = allowed_loc
                    cand["_loc_restrita"] = restrita
                    cand["_job_type"] = j_type
                    raw_items.append(cand)
            except Exception as exc:
                errors.append(f"{pair[1]}: {exc}")

    stats["connectors"]["gupy_portal"] = {
        "status": "ok" if not errors or raw_items else "error",
        "queries": len(urls_to_fetch),
        "raw": len(raw_items),
        "errors": errors[:5],
    }
    return raw_items


def collect_gupy_empresas(
    perfil: dict,
    hours: int,
    seen_ids: set[str],
    seen_fps: set[str],
    stats: dict,
) -> list[dict[str, Any]]:
    cfg = perfil.get("fontes_externas", {}).get("gupy_empresas", {})
    subdomains = cfg.get("subdominios", [])
    if not cfg.get("habilitado", False) or not subdomains:
        stats["connectors"]["gupy_empresas"] = {"status": "disabled", "raw": 0}
        return []

    allowed_cities = _get_allowed_cities(perfil)
    allowed_neighborhoods = _get_allowed_neighborhoods(perfil)
    restricted_regions = _get_restricted_regions(perfil)
    outside_geo_spec = common.rules.build_outside_geo_spec(perfil)
    excluir_temp = bool(perfil.get("filtros_linkedin", {}).get("excluir_temporario", True))
    excluir_pcd = bool(perfil.get("filtros_linkedin", {}).get("excluir_exclusiva_pcd", False))
    errors: list[str] = []
    shortlist: list[dict[str, Any]] = []
    skipped_board_location = 0

    def _fetch_board(sub: str) -> tuple[str, str, list[dict]]:
        body = common._fetch_text(f"https://{sub}.gupy.io/", timeout=15)
        pp = common._extract_next_data(body)
        cp = pp.get("careerPage") or {}
        comp_name = str(cp.get("name") or sub.capitalize()).strip()
        jobs = pp.get("jobs") or []
        if isinstance(jobs, dict):
            jobs = jobs.get("data") or jobs.get("jobs") or []
        return sub, comp_name, jobs if isinstance(jobs, list) else []

    with ThreadPoolExecutor(max_workers=5) as pool:
        futs = {pool.submit(_fetch_board, s): s for s in subdomains}
        for fut in as_completed(futs):
            sub = futs[fut]
            try:
                sub, comp_name, jobs = fut.result()
                for j in jobs:
                    title = str(j.get("title") or j.get("name") or "").strip()
                    j_type = str(j.get("type") or "")
                    if not title or j_type == "vacancy_type_talent_pool" or "banco de talentos" in common.norm_text(title):
                        continue
                    if excluir_temp and j_type == "vacancy_type_temporary":
                        continue
                    if not _matches_board_relevance(title, cfg, perfil):
                        continue
                    if _is_excluded_title(title, perfil) or _is_excluded_seniority(title, perfil) or _is_off_domain_title(title, perfil):
                        continue
                    if excluir_pcd and _is_exclusive_pcd(title):
                        continue
                    jid = f"gupy_{j.get('id')}" if str(j.get("id") or "").isdigit() else ""
                    if jid and jid in seen_ids:
                        continue
                    fp = common.tracker.job_fingerprint(comp_name, title)
                    if fp and fp in seen_fps:
                        continue

                    wp = j.get("workplace") or {}
                    addr = wp.get("address") or {}
                    city = str(addr.get("city") or "").strip()
                    state = str(addr.get("state") or addr.get("stateShortName") or "").strip()
                    loc_str = ", ".join([p for p in (city, state) if p])
                    wt = str(wp.get("workplaceType") or "")
                    allowed_loc, restrita, loc_label = _evaluate_location(
                        loc_str,
                        wt,
                        city=city,
                        state=state,
                        allowed_cities=allowed_cities,
                        allowed_neighborhoods=allowed_neighborhoods,
                        restricted_regions=restricted_regions,
                        outside_geo_spec=outside_geo_spec,
                    )
                    if not allowed_loc or restrita:
                        skipped_board_location += 1
                        continue

                    shortlist.append({
                        "sub": sub,
                        "id": j.get("id"),
                        "job_type": j_type,
                        "company": comp_name,
                        "title": title,
                        "loc_label": loc_label,
                        "allowed_loc": allowed_loc,
                        "restrita": restrita,
                    })
            except Exception as exc:
                errors.append(f"{sub}.gupy.io: {exc}")

    def _fetch_detail(entry: dict[str, Any]) -> dict[str, Any] | None:
        detail_url = f"https://{entry['sub']}.gupy.io/jobs/{entry['id']}"
        body = common._fetch_text(detail_url, timeout=15)
        pp = common._extract_next_data(body)
        job = pp.get("job") or {}
        if not isinstance(job, dict) or not job:
            return None
        pub = job.get("publishedAt") or job.get("publishedDate")
        if pub and not common._within_window(pub, hours):
            return None
        parts = [
            str(job.get("description") or ""),
            str(job.get("responsibilities") or ""),
            str(job.get("prerequisites") or ""),
        ]
        desc = " ".join(p for p in parts if p)
        frente = _infer_frente(entry["title"], desc, perfil)
        cand = common._normalize_candidate(
            fonte="gupy_empresas",
            tipo_candidatura="Externo (Gupy)",
            frente=frente,
            cargo=entry["title"],
            empresa=entry["company"],
            localidade_modelo=entry["loc_label"],
            data_publicacao=common._format_pub_date(pub),
            link_vaga=detail_url,
            descricao=desc,
        )
        cand["_loc_allowed"] = entry["allowed_loc"]
        cand["_loc_restrita"] = entry["restrita"]
        cand["_job_type"] = entry.get("job_type", "")
        return cand

    raw_items: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        detail_futs = {pool.submit(_fetch_detail, e): e for e in shortlist}
        for d_fut in as_completed(detail_futs):
            e = detail_futs[d_fut]
            try:
                res = d_fut.result()
                if res is not None:
                    raw_items.append(res)
            except Exception as exc:
                errors.append(f"{e['sub']}/jobs/{e['id']}: {exc}")

    stats["connectors"]["gupy_empresas"] = {
        "status": "ok" if not errors or raw_items else "error",
        "boards_checked": len(subdomains),
        "shortlisted": len(shortlist),
        "skipped_board_location": skipped_board_location,
        "raw": len(raw_items),
        "errors": errors[:5],
    }
    return raw_items
