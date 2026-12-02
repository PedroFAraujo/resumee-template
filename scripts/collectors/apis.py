"""Coletores baseados em APIs gratuitas com chave em .env (SerpApi Google Jobs, Adzuna, Jooble)."""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import re
import unicodedata
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

from . import common
from .base import resolve_connector_status
from .filters import (
    evaluate_location_detail,
    _get_allowed_cities,
    _get_allowed_neighborhoods,
    _get_restricted_regions,
    _has_remote_signal,
)


_BR_SERPAPI_REGIONS: dict[str, str] = {
    "ac": "State of Acre",
    "acre": "State of Acre",
    "al": "State of Alagoas",
    "alagoas": "State of Alagoas",
    "ap": "State of Amapa",
    "amapa": "State of Amapa",
    "am": "State of Amazonas",
    "amazonas": "State of Amazonas",
    "ba": "State of Bahia",
    "bahia": "State of Bahia",
    "ce": "State of Ceara",
    "ceara": "State of Ceara",
    "df": "Federal District",
    "distrito federal": "Federal District",
    "es": "State of Espirito Santo",
    "espirito santo": "State of Espirito Santo",
    "go": "State of Goias",
    "goias": "State of Goias",
    "ma": "State of Maranhao",
    "maranhao": "State of Maranhao",
    "mt": "State of Mato Grosso",
    "mato grosso": "State of Mato Grosso",
    "ms": "State of Mato Grosso do Sul",
    "mato grosso do sul": "State of Mato Grosso do Sul",
    "mg": "State of Minas Gerais",
    "minas gerais": "State of Minas Gerais",
    "pa": "State of Para",
    "para": "State of Para",
    "pb": "State of Paraiba",
    "paraiba": "State of Paraiba",
    "pr": "State of Parana",
    "parana": "State of Parana",
    "pe": "State of Pernambuco",
    "pernambuco": "State of Pernambuco",
    "pi": "State of Piaui",
    "piaui": "State of Piaui",
    "rj": "State of Rio de Janeiro",
    "rio de janeiro": "State of Rio de Janeiro",
    "rn": "State of Rio Grande do Norte",
    "rio grande do norte": "State of Rio Grande do Norte",
    "rs": "State of Rio Grande do Sul",
    "rio grande do sul": "State of Rio Grande do Sul",
    "ro": "State of Rondonia",
    "rondonia": "State of Rondonia",
    "rr": "State of Roraima",
    "roraima": "State of Roraima",
    "sc": "State of Santa Catarina",
    "santa catarina": "State of Santa Catarina",
    "sp": "State of Sao Paulo",
    "sao paulo": "State of Sao Paulo",
    "se": "State of Sergipe",
    "sergipe": "State of Sergipe",
    "to": "State of Tocantins",
    "tocantins": "State of Tocantins",
}


def _strip_accents(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", str(text or ""))
    return nfkd.encode("ascii", "ignore").decode("ascii").strip()


def _normalize_serpapi_location(raw: str) -> str:
    cleaned = re.sub(r"\s*[–—]\s*", ", ", str(raw or "").strip())
    cleaned = re.sub(r"\s*,\s*", ", ", cleaned).strip(" ,")
    if not cleaned:
        return ""
    parts = [p.strip() for p in cleaned.split(",") if p.strip()]
    if len(parts) == 1:
        return "Brazil" if common.norm_text(parts[0]) in ("brasil", "brazil") else parts[0]
    if len(parts) == 2:
        city_raw, second_raw = parts
        second_norm = common.norm_text(second_raw)
        if second_norm in ("brasil", "brazil"):
            return f"{_strip_accents(city_raw)}, Brazil"
        if second_norm in _BR_SERPAPI_REGIONS:
            return f"{_strip_accents(city_raw)}, {_BR_SERPAPI_REGIONS[second_norm]}, Brazil"
        return ", ".join(parts)

    country_norm = common.norm_text(parts[-1])
    if country_norm in ("brasil", "brazil"):
        city = _strip_accents(parts[0])
        region_raw = parts[1]
        region_norm = common.norm_text(region_raw)
        if region_norm.startswith("state of ") or region_norm == "federal district":
            region = _strip_accents(region_raw)
        elif region_norm in _BR_SERPAPI_REGIONS:
            region = _BR_SERPAPI_REGIONS[region_norm]
        else:
            region = f"State of {_strip_accents(region_raw)}"
        return f"{city}, {region}, Brazil"
    return ", ".join(parts)


def _resolve_serpapi_location(cfg: dict, perfil: dict) -> str:
    explicit = _normalize_serpapi_location(str(cfg.get("localidade") or ""))
    if explicit:
        return explicit
    for loc in perfil.get("filtros_linkedin", {}).get("localidades") or []:
        if isinstance(loc, dict):
            loc_str = _normalize_serpapi_location(str(loc.get("location") or ""))
            if loc_str and common.norm_text(loc_str) not in ("brasil", "brazil"):
                return loc_str
    city_label = _normalize_serpapi_location(common.default_city_state_label(perfil))
    if city_label:
        return city_label
    return _normalize_serpapi_location(common.default_country(perfil))


def _extract_jooble_job_age(link: str) -> int | None:
    try:
        qs = parse_qs(urlsplit(str(link or "").strip()).query)
    except ValueError:
        return None
    for key in ("jobAge", "jobage"):
        vals = qs.get(key)
        if vals and vals[0].strip().isdigit():
            return int(vals[0].strip())
    return None


def collect_serpapi(perfil: dict, hours: int, stats: dict) -> list[dict[str, Any]]:
    cfg = perfil.get("fontes_externas", {}).get("serpapi_google_jobs", {})
    if not cfg.get("habilitado", True):
        stats["connectors"]["serpapi"] = {"status": "disabled", "raw": 0}
        return []
    env_var = cfg.get("env_var", "SERPAPI_API_KEY")
    api_key = os.environ.get(env_var, "").strip()
    if not api_key:
        stats["connectors"]["serpapi"] = {"status": "skipped_missing_key", "env_var": env_var, "raw": 0}
        return []

    chips = "date_posted:today" if hours <= 36 else ("date_posted:3days" if hours <= 72 else "date_posted:week")
    loc_cfg = _resolve_serpapi_location(cfg, perfil)
    hl = str(cfg.get("hl") or common.default_language_code(perfil)).strip()
    gl = str(cfg.get("gl") or "br").strip().lower()
    country_remote = _normalize_serpapi_location(common.default_country(perfil))
    allowed_cities = _get_allowed_cities(perfil)
    allowed_neighborhoods = _get_allowed_neighborhoods(perfil)
    restricted_regions = _get_restricted_regions(perfil)
    outside_geo_spec = common.rules.build_outside_geo_spec(perfil)
    raw_items: list[dict[str, Any]] = []
    errors: list[str] = []
    query_runs = 0

    for qitem in cfg.get("queries", []):
        termo = str(qitem.get("termo") or "").strip()
        frente = str(qitem.get("frente") or "")
        if not termo:
            continue

        runs = [(termo, loc_cfg, False)]
        if qitem.get("incluir_remoto"):
            runs.append((f"{termo} remoto", country_remote, True))

        for q_str, loc_param, force_remote in runs:
            query_runs += 1
            params = urlencode({
                "engine": "google_jobs",
                "q": q_str,
                "location": loc_param,
                "hl": hl,
                "gl": gl,
                "chips": chips,
                "api_key": api_key,
            })
            try:
                payload = json.loads(common._fetch_text(f"https://serpapi.com/search.json?{params}", timeout=20))
                if payload.get("error"):
                    err_text = str(payload["error"])
                    err_lower = err_text.lower()
                    if "hasn't returned any results" in err_lower or "hasn’t returned any results" in err_lower:
                        continue
                    errors.append(
                        f"{q_str} ({loc_param}): {common.project_common.redact_secrets(err_text, [api_key])}"
                    )
                    continue
                for job in payload.get("jobs_results", []) or []:
                    title = str(job.get("title") or "").strip()
                    if not title:
                        continue
                    company = str(job.get("company_name") or "").strip() or "Não informado"
                    loc_val = str(job.get("location") or "").strip()
                    desc_str = str(job.get("description") or "")
                    ext = job.get("detected_extensions") or {}
                    is_rem = bool(ext.get("work_from_home")) or (
                        force_remote
                        and _has_remote_signal(f"{title} {loc_val} {desc_str[:600]}")
                    )
                    wfh = "remote" if is_rem else ""
                    loc_ev = evaluate_location_detail(
                        loc_val,
                        wfh,
                        is_remote_flag=is_rem,
                        allowed_cities=allowed_cities,
                        allowed_neighborhoods=allowed_neighborhoods,
                        restricted_regions=restricted_regions,
                        outside_geo_spec=outside_geo_spec,
                    )
                    apply_opts = job.get("apply_options") or []
                    link = (apply_opts[0].get("link") if apply_opts and isinstance(apply_opts[0], dict) else "") or job.get("share_link") or ""
                    via = str(job.get("via") or "").replace("via ", "").strip()
                    tipo = common._infer_portal_from_url(link, via or "Google Jobs")
                    cand = common._normalize_candidate(
                        fonte="serpapi",
                        tipo_candidatura=tipo,
                        frente=frente,
                        cargo=title,
                        empresa=company,
                        localidade_modelo=loc_ev.label,
                        data_publicacao=dt.date.today().isoformat(),
                        link_vaga=link,
                        descricao=desc_str,
                    )
                    raw_items.append(cand)
            except Exception as exc:
                errors.append(f"{q_str} ({loc_param}): {common.project_common.redact_secrets(str(exc), [api_key])}")

    stats["connectors"]["serpapi"] = {
        "status": resolve_connector_status(len(raw_items), errors),
        "queries": query_runs,
        "raw": len(raw_items),
        "errors": errors[:5],
    }
    return raw_items


def collect_adzuna(perfil: dict, hours: int, stats: dict) -> list[dict[str, Any]]:
    cfg = perfil.get("fontes_externas", {}).get("adzuna", {})
    if not cfg.get("habilitado", True):
        stats["connectors"]["adzuna"] = {"status": "disabled", "raw": 0}
        return []
    env_vars = list(cfg.get("env_vars") or ["ADZUNA_APP_ID", "ADZUNA_APP_KEY"])
    id_var = env_vars[0] if len(env_vars) >= 1 else "ADZUNA_APP_ID"
    key_var = env_vars[1] if len(env_vars) >= 2 else "ADZUNA_APP_KEY"
    app_id = os.environ.get(id_var, "").strip()
    app_key = os.environ.get(key_var, "").strip()
    if not app_id or not app_key:
        stats["connectors"]["adzuna"] = {"status": "skipped_missing_key", "env_vars": env_vars, "raw": 0}
        return []

    max_days = max(1, math.ceil(hours / 24))
    max_days = max(1, math.ceil(hours / 24))
    loc_cfg = str(cfg.get("localidade") or common.default_city_state_label(perfil)).strip()
    country = str(cfg.get("pais") or "br").strip().lower()
    allowed_cities = _get_allowed_cities(perfil)
    allowed_neighborhoods = _get_allowed_neighborhoods(perfil)
    restricted_regions = _get_restricted_regions(perfil)
    outside_geo_spec = common.rules.build_outside_geo_spec(perfil)
    raw_items: list[dict[str, Any]] = []
    errors: list[str] = []
    query_runs = 0

    for qitem in cfg.get("queries", []):
        termo = str(qitem.get("termo") or "").strip()
        frente = str(qitem.get("frente") or "")
        if not termo:
            continue

        runs: list[tuple[str, str | None, bool]] = [(termo, loc_cfg or None, False)]
        if qitem.get("incluir_remoto"):
            runs.append((f"{termo} remoto", None, True))

        for what_q, where_q, force_remote in runs:
            query_runs += 1
            param_dict: dict[str, Any] = {
                "app_id": app_id,
                "app_key": app_key,
                "results_per_page": 25,
                "what": what_q,
                "max_days_old": max_days,
                "content-type": "application/json",
            }
            if where_q:
                param_dict["where"] = where_q
            params = urlencode(param_dict)
            try:
                payload = json.loads(common._fetch_text(f"https://api.adzuna.com/v1/api/jobs/{country}/search/1?{params}", timeout=18))
                for job in payload.get("results", []) or []:
                    title = common.clean_html(str(job.get("title") or ""), max_len=200)
                    if not title:
                        continue
                    comp_obj = job.get("company") or {}
                    company = str(comp_obj.get("display_name") or "").strip() or "Não informado"
                    loc_obj = job.get("location") or {}
                    loc_val = str(loc_obj.get("display_name") or "").strip()
                    desc = str(job.get("description") or "")
                    is_rem = force_remote and _has_remote_signal(f"{title} {loc_val} {desc[:600]}")
                    loc_ev = evaluate_location_detail(
                        loc_val,
                        is_remote_flag=is_rem,
                        allowed_cities=allowed_cities,
                        allowed_neighborhoods=allowed_neighborhoods,
                        restricted_regions=restricted_regions,
                        outside_geo_spec=outside_geo_spec,
                    )
                    link = str(job.get("redirect_url") or "").strip()
                    pub = str(job.get("created") or "")
                    cand = common._normalize_candidate(
                        fonte="adzuna",
                        tipo_candidatura=common._infer_portal_from_url(link, "Adzuna"),
                        frente=frente,
                        cargo=title,
                        empresa=company,
                        localidade_modelo=loc_ev.label,
                        data_publicacao=common._format_pub_date(pub),
                        link_vaga=link,
                        descricao=desc,
                    )
                    raw_items.append(cand)
            except Exception as exc:
                errors.append(f"{what_q}: {common.project_common.redact_secrets(str(exc), [app_id, app_key])}")

    stats["connectors"]["adzuna"] = {
        "status": resolve_connector_status(len(raw_items), errors),
        "queries": query_runs,
        "raw": len(raw_items),
        "errors": errors[:5],
    }
    return raw_items


def collect_jooble(perfil: dict, hours: int, stats: dict) -> list[dict[str, Any]]:
    cfg = perfil.get("fontes_externas", {}).get("jooble", {})
    if not cfg.get("habilitado", True):
        stats["connectors"]["jooble"] = {"status": "disabled", "raw": 0}
        return []
    env_var = cfg.get("env_var", "JOOBLE_API_KEY")
    api_key = os.environ.get(env_var, "").strip()
    if not api_key:
        stats["connectors"]["jooble"] = {"status": "skipped_missing_key", "env_var": env_var, "raw": 0}
        return []

    max_days = max(1, math.ceil(hours / 24))
    loc_cfg = str(cfg.get("localidade") or common.default_city_state_label(perfil)).strip()
    jooble_host = str(cfg.get("host") or "br.jooble.org").strip()
    country_remote = str(cfg.get("pais_remoto") or "Brasil").strip()
    allowed_cities = _get_allowed_cities(perfil)
    allowed_neighborhoods = _get_allowed_neighborhoods(perfil)
    restricted_regions = _get_restricted_regions(perfil)
    outside_geo_spec = common.rules.build_outside_geo_spec(perfil)
    raw_items: list[dict[str, Any]] = []
    errors: list[str] = []
    query_runs = 0

    for qitem in cfg.get("queries", []):
        termo = str(qitem.get("termo") or "").strip()
        frente = str(qitem.get("frente") or "")
        if not termo:
            continue

        runs = [(termo, loc_cfg, False)]
        if qitem.get("incluir_remoto"):
            runs.append((f"{termo} remoto", country_remote, True))

        for kw_q, loc_q, force_remote in runs:
            query_runs += 1
            try:
                payload = common._post_json(
                    f"https://{jooble_host}/api/{api_key}",
                    {"keywords": kw_q, "location": loc_q, "page": 1},
                    timeout=18,
                )
                for job in payload.get("jobs", []) or []:
                    title = common.clean_html(str(job.get("title") or ""), max_len=200)
                    if not title:
                        continue
                    pub = job.get("updated")
                    if pub and not common._within_window(str(pub), hours):
                        continue
                    company = str(job.get("company") or "").strip() or "Não informado"
                    loc_val = str(job.get("location") or "").strip()
                    snippet = str(job.get("snippet") or "")
                    is_rem = force_remote and _has_remote_signal(f"{title} {loc_val} {snippet[:600]}")
                    loc_ev = evaluate_location_detail(
                        loc_val,
                        is_remote_flag=is_rem,
                        allowed_cities=allowed_cities,
                        allowed_neighborhoods=allowed_neighborhoods,
                        restricted_regions=restricted_regions,
                        outside_geo_spec=outside_geo_spec,
                    )
                    link = str(job.get("link") or "").strip()
                    job_age = _extract_jooble_job_age(link)
                    if job_age is not None and job_age > max_days:
                        continue
                    source_name = str(job.get("source") or "Jooble").strip()
                    cand = common._normalize_candidate(
                        fonte="jooble",
                        tipo_candidatura=common._infer_portal_from_url(link, source_name),
                        frente=frente,
                        cargo=title,
                        empresa=company,
                        localidade_modelo=loc_ev.label,
                        data_publicacao=common._format_pub_date(str(pub or "")),
                        link_vaga=link,
                        descricao=snippet,
                    )
                    raw_items.append(cand)
            except Exception as exc:
                errors.append(f"{kw_q}: {common.project_common.redact_secrets(str(exc), [api_key])}")

    stats["connectors"]["jooble"] = {
        "status": resolve_connector_status(len(raw_items), errors),
        "queries": query_runs,
        "raw": len(raw_items),
        "errors": errors[:5],
    }
    return raw_items
