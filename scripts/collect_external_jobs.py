#!/usr/bin/env python3
"""Orquestrador paralelo multi-fontes de vagas externas (Gupy, Pandapé, Sólides, Indeed, Glassdoor, APIs)."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import common as project_common  # noqa: E402
import rules  # noqa: E402
import tracker  # noqa: E402
from collectors.apis import collect_adzuna, collect_jooble, collect_serpapi  # noqa: E402
from collectors.common import (  # noqa: E402,F401
    ALL_SOURCES,
    BASE_DIR,
    DEFAULT_OUT,
    ENV_PATH,
    FEEDBACK_PATH,
    PERFIL_PATH,
    SOURCE_PRIORITY,
    USER_AGENT,
    _canonical_gupy_url,
    _extract_next_data,
    _extract_rejected_companies,
    _fetch_text,
    _format_pub_date,
    _format_tipo_candidatura,
    _frente_cv_map,
    _infer_portal_from_url,
    _load_feedback,
    _normalize_candidate,
    _parse_iso_datetime,
    _post_json,
    _within_window,
    clean_html,
    compute_dynamic_hours,
    load_dotenv_safe,
    norm_text,
)
from collectors.filters import (  # noqa: E402,F401
    CLOSED_JOB_RE,
    KNOWN_EXTERNAL_STATES_RE,
    _compute_heuristic_score,
    _detect_pj,
    _detect_weekend,
    _evaluate_location,
    _get_allowed_cities,
    _get_allowed_neighborhoods,
    _get_avoided_neighborhoods,
    _get_restricted_regions,
    _has_remote_signal,
    _infer_frente,
    _is_below_min_salary,
    _is_excluded_seniority,
    _is_excluded_title,
    _is_exclusive_pcd,
    _is_off_domain_title,
    _is_profile_relevant_title,
    _is_temporary,
    _matches_board_relevance,
    filter_and_dedupe,
)
from collectors.gupy import collect_gupy_empresas, collect_gupy_portal  # noqa: E402
from collectors.jobspy_sites import _safe_str, collect_jobspy_site  # noqa: E402,F401
from collectors.liveness import check_job_liveness, verify_jobs_liveness  # noqa: E402,F401
from collectors.pandape import PT_MONTHS, _parse_pandape_date, collect_pandape_empresas  # noqa: E402,F401
from collectors.solides import collect_solides_portal  # noqa: E402


def build_status_report(perfil: dict, sources: list[str]) -> dict[str, Any]:
    ext_cfg = perfil.get("fontes_externas", {})
    out: dict[str, Any] = {}
    for src in sources:
        if src in ("gupy_portal", "solides_portal"):
            enabled = ext_cfg.get(src, {}).get("habilitado", True)
            out[src] = {"status": "active_no_key" if enabled else "disabled"}
        elif src in ("gupy_empresas", "pandape_empresas"):
            cfg = ext_cfg.get(src, {})
            enabled = bool(cfg.get("habilitado", False)) and bool(cfg.get("subdominios"))
            out[src] = {"status": "active_no_key" if enabled else "disabled"}
        elif src in ("indeed", "glassdoor"):
            enabled = ext_cfg.get("jobspy", {}).get("habilitado", True) and src in ext_cfg.get("jobspy", {}).get("sites", [])
            try:
                import jobspy  # type: ignore # noqa: F401
                has_dep = True
            except ImportError:
                has_dep = False
            if not enabled:
                out[src] = {"status": "disabled"}
            elif not has_dep:
                out[src] = {"status": "missing_dependency", "hint": "uv run --with python-jobspy ..."}
            else:
                out[src] = {"status": "active_no_key"}
        elif src == "serpapi":
            env_var = ext_cfg.get("serpapi_google_jobs", {}).get("env_var", "SERPAPI_API_KEY")
            out[src] = {"status": "active_key_present" if os.environ.get(env_var, "").strip() else "awaiting_key", "env_var": env_var}
        elif src == "adzuna":
            env_vars = ext_cfg.get("adzuna", {}).get("env_vars", ["ADZUNA_APP_ID", "ADZUNA_APP_KEY"])
            ok = all(os.environ.get(k, "").strip() for k in env_vars)
            out[src] = {"status": "active_key_present" if ok else "awaiting_key", "env_vars": env_vars}
        elif src == "jooble":
            env_var = ext_cfg.get("jooble", {}).get("env_var", "JOOBLE_API_KEY")
            out[src] = {"status": "active_key_present" if os.environ.get(env_var, "").strip() else "awaiting_key", "env_var": env_var}
    return out


def run_sources_parallel(
    selected_sources: list[str],
    perfil: dict,
    hours: int,
    seen_ids: set[str],
    seen_fps: set[str],
    stats: dict[str, Any],
) -> list[dict[str, Any]]:
    """Executa os conectores selecionados em paralelo com estado isolado por conector."""
    def _run_one(src: str) -> tuple[str, list[dict[str, Any]], dict[str, Any]]:
        local_stats: dict[str, Any] = {"connectors": {}}
        runners = {
            "gupy_portal": lambda: collect_gupy_portal(perfil, hours, local_stats),
            "gupy_empresas": lambda: collect_gupy_empresas(perfil, hours, seen_ids, seen_fps, local_stats),
            "pandape_empresas": lambda: collect_pandape_empresas(perfil, hours, seen_ids, seen_fps, local_stats),
            "solides_portal": lambda: collect_solides_portal(perfil, hours, local_stats),
            "indeed": lambda: collect_jobspy_site("indeed", perfil, hours, local_stats),
            "glassdoor": lambda: collect_jobspy_site("glassdoor", perfil, hours, local_stats),
            "serpapi": lambda: collect_serpapi(perfil, hours, local_stats),
            "adzuna": lambda: collect_adzuna(perfil, hours, local_stats),
            "jooble": lambda: collect_jooble(perfil, hours, local_stats),
        }
        try:
            items = runners[src]()
            conn_info = local_stats["connectors"].get(src, {"status": "ok", "raw": len(items)})
            return src, items, conn_info
        except Exception as exc:
            return src, [], {"status": "error", "raw": 0, "errors": [str(exc)]}

    raw_jobs: list[dict[str, Any]] = []
    by_src: dict[str, tuple[list[dict[str, Any]], dict[str, Any]]] = {}
    workers = min(6, max(1, len(selected_sources)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {pool.submit(_run_one, src): src for src in selected_sources}
        for fut in as_completed(futs):
            src, items, conn_info = fut.result()
            by_src[src] = (items, conn_info)

    for src in selected_sources:
        items, conn_info = by_src[src]
        stats["connectors"][src] = conn_info
        raw_jobs.extend(items)
    return raw_jobs


def main() -> None:
    load_dotenv_safe()

    parser = argparse.ArgumentParser(description="Coletor multi-fontes de vagas externas")
    parser.add_argument(
        "--sources",
        default="all",
        help=f"Fontes separadas por vírgula ou 'all' ({', '.join(ALL_SOURCES)})",
    )
    parser.add_argument("--hours", type=int, default=None, help="Janela em horas (padrão: cálculo dinâmico)")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="Arquivo JSON de saída")
    parser.add_argument("--status", "--status-only", dest="status_only", action="store_true", help="Apenas exibe o status dos conectores")
    parser.add_argument("--verify-links", action="store_true", help="Verifica se os links das vagas filtradas ainda estão abertos")
    args = parser.parse_args()

    perfil = project_common.load_perfil()
    if args.sources.strip().lower() == "all":
        selected_sources = list(ALL_SOURCES)
    else:
        selected_sources = [s.strip() for s in args.sources.split(",") if s.strip()]
        invalid = [s for s in selected_sources if s not in ALL_SOURCES]
        if invalid:
            raise SystemExit(f"Fontes inválidas: {', '.join(invalid)}. Válidas: {', '.join(ALL_SOURCES)}")

    if args.status_only:
        print(json.dumps({"connectors": build_status_report(perfil, selected_sources)}, ensure_ascii=False, indent=2))
        return

    historico = tracker.load_historico()
    feedback = _load_feedback()
    hours = args.hours if args.hours is not None else compute_dynamic_hours(perfil, historico)

    vagas = historico.get("vagas", {})
    seen_ids = set(vagas.keys())
    dedup_days = int(perfil.get("filtros_linkedin", {}).get("janela_dedup_dias") or 30)
    seen_fps = rules.active_seen_fingerprints(vagas, window_days=dedup_days, parse_date_fn=tracker.parse_date_any)

    stats: dict[str, Any] = {
        "connectors": {},
        "total_raw": 0,
        "total_after_filters": 0,
        "skipped_seen": 0,
        "skipped_excluded": 0,
        "skipped_seniority": 0,
        "skipped_off_domain": 0,
        "skipped_location": 0,
        "skipped_pcd": 0,
        "skipped_temporary": 0,
        "skipped_salary": 0,
        "skipped_pj": 0,
        "skipped_contract": 0,
        "skipped_weekend": 0,
        "skipped_closed_link": 0,
        "deduped_cross_source": 0,
    }

    raw_jobs = run_sources_parallel(selected_sources, perfil, hours, seen_ids, seen_fps, stats)
    stats["total_raw"] = len(raw_jobs)
    filtered_jobs = filter_and_dedupe(raw_jobs, perfil, seen_ids, seen_fps, stats, feedback=feedback)
    if args.verify_links:
        filtered_jobs = verify_jobs_liveness(filtered_jobs, stats)
    stats["total_after_filters"] = len(filtered_jobs)

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    result = {
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "window_hours": hours,
        "stats": stats,
        "jobs": filtered_jobs,
    }
    project_common.atomic_write_json(out_path, result)

    print(
        json.dumps(
            {
                "out": str(out_path),
                "window_hours": hours,
                "stats": stats,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
