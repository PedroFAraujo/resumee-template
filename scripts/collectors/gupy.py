"""Coletores para Gupy Portal e páginas de carreiras de empresas na Gupy."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from typing import Any
import urllib.error
from urllib.parse import quote

from . import common
from .base import resolve_connector_status
from .filters import (
    evaluate_location_detail,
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
    max_pages = max(1, min(10, int(cfg.get("max_pages") or 3)))
    excluir_temp = bool(perfil.get("filtros_linkedin", {}).get("excluir_temporario", True))
    allowed_cities = _get_allowed_cities(perfil)
    allowed_neighborhoods = _get_allowed_neighborhoods(perfil)
    restricted_regions = _get_restricted_regions(perfil)
    outside_geo_spec = common.rules.build_outside_geo_spec(perfil)
    raw_items: list[dict[str, Any]] = []
    errors: list[str] = []
    pages_fetched = 0

    queries_meta: list[tuple[str, str, str, bool]] = []
    for item in termos:
        termo = str(item.get("termo") or "").strip()
        frente = str(item.get("frente") or "")
        if not termo:
            continue
        q = quote(termo)
        for est in estados:
            est_str = str(est or "").strip()
            if est_str:
                queries_meta.append((
                    frente,
                    f"https://portal.gupy.io/job-search/term={q}&state={quote(est_str)}",
                    f"jobName={q}&state={quote(est_str)}",
                    False,
                ))
        if incluir_remoto:
            queries_meta.append((
                frente,
                f"https://portal.gupy.io/job-search/term={q}&workplaceTypes[]=remote",
                f"jobName={q}&workplaceTypes[]=remote",
                True,
            ))

    def _fetch_query_pages(meta: tuple[str, str, str, bool]) -> tuple[str, list[dict[str, Any]], int, list[str]]:
        frente_hint, ssr_url, api_qs, _is_rem_q = meta
        collected_jobs: list[dict[str, Any]] = []
        seen_local_ids: set[str] = set()
        q_errors: list[str] = []
        fetched_pages = 0

        body = common._fetch_text(ssr_url, timeout=18)
        fetched_pages += 1
        pp = common._extract_next_data(body)
        ijl = pp.get("initialJobList") or {}
        page1_jobs = ijl.get("data", []) if isinstance(ijl, dict) else []
        if not isinstance(page1_jobs, list):
            page1_jobs = []
        for j in page1_jobs:
            jid = str(j.get("id") or "")
            if jid:
                seen_local_ids.add(jid)
            collected_jobs.append(j)

        recent_p1 = any(common._within_window(j.get("publishedDate"), hours) for j in page1_jobs)
        if max_pages > 1 and len(page1_jobs) >= 10 and recent_p1:
            offset = len(page1_jobs)
            for _page_num in range(2, max_pages + 1):
                api_url = f"https://employability-portal.gupy.io/api/v1/jobs?{api_qs}&limit=20&offset={offset}"
                try:
                    api_body = common._fetch_text(api_url, timeout=18, headers={"Accept": "application/json"})
                    fetched_pages += 1
                    payload = json.loads(api_body)
                except urllib.error.HTTPError as exc:
                    if exc.code == 404 and offset > 0:
                        break
                    q_errors.append(f"{api_url}: {common.project_common.redact_secrets(str(exc))}")
                    break
                except Exception as exc:
                    q_errors.append(f"{api_url}: {common.project_common.redact_secrets(str(exc))}")
                    break
                page_jobs = payload.get("data") or []
                if not isinstance(page_jobs, list) or not page_jobs:
                    break
                new_count = 0
                recent_on_page = 0
                for j in page_jobs:
                    jid = str(j.get("id") or "")
                    if jid and jid in seen_local_ids:
                        continue
                    if jid:
                        seen_local_ids.add(jid)
                    new_count += 1
                    if common._within_window(j.get("publishedDate"), hours):
                        recent_on_page += 1
                    collected_jobs.append(j)
                offset += len(page_jobs)
                if len(page_jobs) < 20 or new_count == 0 or recent_on_page == 0:
                    break

        return frente_hint, collected_jobs, fetched_pages, q_errors

    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = {pool.submit(_fetch_query_pages, meta): meta for meta in queries_meta}
        for fut in as_completed(futs):
            meta = futs[fut]
            try:
                frente_hint, jobs, q_pages, q_errs = fut.result()
                pages_fetched += q_pages
                errors.extend(q_errs)
                for j in jobs:
                    j_type = str(j.get("type") or "")
                    title = str(j.get("name") or "").strip()
                    if not title or j_type == "vacancy_type_talent_pool" or "banco de talentos" in common.norm_text(title):
                        continue
                    if excluir_temp and j_type == "vacancy_type_temporary":
                        continue
                    pub = j.get("publishedDate")
                    if not common._within_window(pub, hours):
                        continue
                    city = str(j.get("city") or "").strip()
                    state = str(j.get("state") or "").strip()
                    loc_parts = [p for p in (city, state) if p]
                    loc_str = ", ".join(loc_parts) if loc_parts else ("Brasil" if j.get("workplaceType") == "remote" else "")
                    wt = str(j.get("workplaceType") or "")
                    loc_ev = evaluate_location_detail(
                        loc_str,
                        wt,
                        city=city,
                        state=state,
                        allowed_cities=allowed_cities,
                        allowed_neighborhoods=allowed_neighborhoods,
                        restricted_regions=restricted_regions,
                        outside_geo_spec=outside_geo_spec,
                    )
                    if not loc_ev.allowed or loc_ev.is_restricted:
                        continue
                    link = common._canonical_gupy_url(j.get("jobUrl", ""), job_id=j.get("id"))
                    cand = common._normalize_candidate(
                        fonte="gupy_portal",
                        tipo_candidatura="Externo (Gupy)",
                        frente=frente_hint,
                        cargo=title,
                        empresa=str(j.get("careerPageName") or "").strip(),
                        localidade_modelo=loc_ev.label,
                        data_publicacao=common._format_pub_date(pub),
                        link_vaga=link,
                        descricao=str(j.get("description") or ""),
                    )
                    if j_type:
                        cand["tipo_vaga"] = j_type
                    raw_items.append(cand)
            except Exception as exc:
                errors.append(f"{meta[1]}: {common.project_common.redact_secrets(str(exc))}")

    stats["connectors"]["gupy_portal"] = {
        "status": resolve_connector_status(len(raw_items), errors),
        "queries": len(queries_meta),
        "pages_fetched": pages_fetched,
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
                    loc_ev = evaluate_location_detail(
                        loc_str,
                        wt,
                        city=city,
                        state=state,
                        allowed_cities=allowed_cities,
                        allowed_neighborhoods=allowed_neighborhoods,
                        restricted_regions=restricted_regions,
                        outside_geo_spec=outside_geo_spec,
                    )
                    if not loc_ev.allowed or loc_ev.is_restricted:
                        skipped_board_location += 1
                        continue

                    shortlist.append({
                        "sub": sub,
                        "id": j.get("id"),
                        "job_type": j_type,
                        "company": comp_name,
                        "title": title,
                        "loc_label": loc_ev.label,
                    })
            except Exception as exc:
                errors.append(f"{sub}.gupy.io: {common.project_common.redact_secrets(str(exc))}")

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
        if entry.get("job_type"):
            cand["tipo_vaga"] = str(entry["job_type"])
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
                errors.append(f"{e['sub']}/jobs/{e['id']}: {common.project_common.redact_secrets(str(exc))}")

    stats["connectors"]["gupy_empresas"] = {
        "status": resolve_connector_status(len(raw_items), errors),
        "boards_checked": len(subdomains),
        "shortlisted": len(shortlist),
        "skipped_board_location": skipped_board_location,
        "raw": len(raw_items),
        "errors": errors[:5],
    }
    return raw_items
