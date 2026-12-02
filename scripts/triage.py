#!/usr/bin/env python3
"""Consolida lotes do LinkedIn e vagas externas, deduplica cross-portal, pontua e gera fila de triagem."""

from __future__ import annotations

import argparse
import datetime as dt
import glob
import json
import sys
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import common  # noqa: E402
import rules  # noqa: E402
import scoring  # noqa: E402
import tracker  # noqa: E402
from collectors import filters as collector_filters  # noqa: E402

_SOURCE_PRIORITY: dict[str, int] = {
    "easy_apply": 0,
    "gupy_empresas": 1,
    "pandape_empresas": 2,
    "gupy_portal": 3,
    "solides_portal": 4,
    "linkedin_externo": 5,
    "indeed": 6,
    "glassdoor": 7,
    "serpapi": 8,
    "adzuna": 9,
    "jooble": 10,
}


def _expand_input_paths(raw_inputs: list[str] | None) -> list[Path]:
    """Expande caminhos exatos ou globs preservando a ordem sem duplicar arquivos."""
    seen: set[Path] = set()
    resolved: list[Path] = []
    for raw in raw_inputs or []:
        spec = str(raw or "").strip()
        if not spec:
            continue
        matches = sorted(glob.glob(spec))
        candidates = [Path(m) for m in matches] if matches else [Path(spec)]
        for p in candidates:
            rp = p.resolve()
            if p.exists() and rp not in seen:
                seen.add(rp)
                resolved.append(p)
    return resolved


def _load_jobs_payload(path: Path) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Carrega lista de vagas e eventual discoveredCompanySites de um JSON do coletor."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    sites: dict[str, str] = {}
    items: list[Any] = []
    if isinstance(raw, dict):
        if isinstance(raw.get("jobs"), list):
            items = raw["jobs"]
        elif isinstance(raw.get("candidates"), list):
            items = raw["candidates"]
        elif isinstance(raw.get("vagas"), dict):
            items = list(raw["vagas"].values())
        disc = raw.get("discoveredCompanySites")
        if isinstance(disc, dict):
            for k, v in disc.items():
                key = rules.normalize_company_name(str(k)) or str(k).strip().lower()
                val = str(v or "").strip()
                if key and val.startswith(("http://", "https://")):
                    sites[key] = val
    elif isinstance(raw, list):
        items = raw
    return [dict(it) for it in items if isinstance(it, dict)], sites


def _source_rank(item: dict[str, Any], tipo_cand: str) -> int:
    fonte = str(item.get("fonte") or "").strip().lower()
    if tipo_cand == "Easy Apply":
        return _SOURCE_PRIORITY["easy_apply"]
    if fonte in _SOURCE_PRIORITY:
        return _SOURCE_PRIORITY[fonte]
    if fonte in ("linkedin", "linkedin_js"):
        return _SOURCE_PRIORITY["linkedin_externo"]
    return 15


def _merge_duplicate_metadata(target: dict[str, Any], dup: dict[str, Any]) -> None:
    """Enriquece o item vencedor com site da empresa ou descrição mais completa da duplicata."""
    cur_site = str(target.get("site_empresa") or "").strip()
    dup_site = str(dup.get("site_empresa") or "").strip()
    if (not cur_site or cur_site == "Não informado") and dup_site and dup_site != "Não informado":
        target["site_empresa"] = dup_site
    cur_desc = str(target.get("descricao") or "").strip()
    dup_desc = str(dup.get("descricao") or "").strip()
    if len(dup_desc) > len(cur_desc):
        target["descricao"] = dup_desc


def _normalize_triage_candidate(
    raw: dict[str, Any],
    *,
    default_source: str,
    perfil: dict[str, Any],
    frente_cv_map: dict[str, str],
    today_iso: str,
) -> dict[str, Any]:
    link = str(raw.get("link_vaga") or raw.get("Link da Vaga") or raw.get("url") or "").strip()
    empresa = str(raw.get("empresa") or raw.get("Nome da Empresa") or "").strip()
    cargo = str(raw.get("cargo") or raw.get("Cargo") or "").strip()
    job_id = str(raw.get("job_id") or tracker.extract_job_id(link, empresa, cargo)).strip()
    desc = str(raw.get("descricao") or raw.get("Descrição Resumida") or "").strip()
    loc = str(raw.get("localidade_modelo") or raw.get("Localidade / Modelo") or raw.get("localidade") or "").strip()
    obs = str(raw.get("observacoes") or raw.get("Observações") or "").strip()

    tipo_raw = str(raw.get("tipo_candidatura") or raw.get("Tipo de Candidatura") or "").strip()
    if not tipo_raw and raw.get("easy_apply") is True:
        tipo_raw = "Easy Apply"
    tipo_cand = rules.normalize_tipo_candidatura(tipo_raw, link)
    origem = str(raw.get("origem") or raw.get("Origem") or "").strip()
    if not origem or "." in origem:
        origem = tracker.infer_origem(tipo_cand, link, obs)

    frente = str(raw.get("frente") or raw.get("Frente") or "").strip()
    if not frente:
        frente = collector_filters._infer_frente(cargo, desc, perfil)
    cv_pdf = str(raw.get("cv_pdf") or raw.get("CV Utilizado") or frente_cv_map.get(frente, "")).strip()

    site_emp = str(raw.get("site_empresa") or raw.get("Link do Site da Empresa") or "").strip() or "Não informado"
    fonte = str(raw.get("fonte") or default_source).strip() or default_source
    data_pub = str(raw.get("data_publicacao") or "").strip()
    status_default = "Pendente - Ação Manual" if tipo_cand == "Easy Apply" else "Não Aplicado (Externo)"

    alerts_in = raw.get("alerta_triagem")
    base_alerts = [str(a).strip() for a in alerts_in if str(a).strip()] if isinstance(alerts_in, list) else []

    return {
        "job_id": job_id,
        "fonte": fonte,
        "tipo_candidatura": tipo_cand,
        "origem": origem,
        "frente": frente,
        "cv_pdf": cv_pdf,
        "cargo": cargo,
        "empresa": empresa,
        "localidade_modelo": loc,
        "descricao": desc,
        "link_vaga": link,
        "site_empresa": site_emp,
        "data": today_iso,
        "data_coleta": today_iso,
        "data_publicacao": data_pub,
        "status": str(raw.get("status") or raw.get("Status") or status_default).strip(),
        "observacoes": obs,
        "link_status": str(raw.get("link_status") or "").strip(),
        "is_pj": bool(raw.get("is_pj", False)),
        "pj_trecho": str(raw.get("pj_trecho") or "").strip(),
        "exige_fim_de_semana": bool(raw.get("exige_fim_de_semana", False)),
        "fim_de_semana_trecho": str(raw.get("fim_de_semana_trecho") or "").strip(),
        "cidade_restrita_presencial": bool(raw.get("cidade_restrita_presencial", False)),
        "avoided_nb": bool(raw.get("avoided_nb", raw.get("bairro_evitado_presencial", False))),
        "alerta_triagem": base_alerts,
    }


def triage_jobs(
    linkedin_jobs: list[dict[str, Any]],
    external_jobs: list[dict[str, Any]],
    *,
    perfil: dict[str, Any],
    cv_cfg: dict[str, Any] | None = None,
    feedback_rules: scoring.FeedbackRules | None = None,
    historico: dict[str, Any] | None = None,
    discovered_company_sites: dict[str, str] | None = None,
    min_score: int | None = None,
    today: dt.date | None = None,
) -> dict[str, Any]:
    """Unifica lotes LinkedIn + externos, deduplica, pontua e ordena para revisão ou upsert."""
    ref_today = today or dt.date.today()
    today_iso = ref_today.isoformat()
    frente_cv_map = {
        str(f.get("nome") or ""): str(f.get("cv_pdf") or "")
        for f in (perfil.get("frentes") or [])
        if isinstance(f, dict) and f.get("nome")
    }

    hist_vagas = (historico or {}).get("vagas") or {}
    seen_ids = set(hist_vagas.keys())
    dedup_days = int((perfil.get("filtros_linkedin") or {}).get("janela_dedup_dias") or 30)
    seen_fps = rules.active_seen_fingerprints(
        hist_vagas,
        window_days=dedup_days,
        today=ref_today,
        parse_date_fn=tracker.parse_date_any,
    )

    fb_rules = feedback_rules or scoring.FeedbackRules()
    avoided_nbs = collector_filters._get_avoided_neighborhoods(perfil)

    combined: list[dict[str, Any]] = []
    for item in linkedin_jobs:
        if isinstance(item, dict):
            combined.append(
                _normalize_triage_candidate(
                    item,
                    default_source="linkedin",
                    perfil=perfil,
                    frente_cv_map=frente_cv_map,
                    today_iso=today_iso,
                )
            )
    for item in external_jobs:
        if isinstance(item, dict):
            combined.append(
                _normalize_triage_candidate(
                    item,
                    default_source="external",
                    perfil=perfil,
                    frente_cv_map=frente_cv_map,
                    today_iso=today_iso,
                )
            )

    combined.sort(key=lambda c: _source_rank(c, c["tipo_candidatura"]))

    stats: dict[str, Any] = {
        "linkedin_input": len(linkedin_jobs),
        "external_input": len(external_jobs),
        "total_input": len(combined),
        "skipped_seen": 0,
        "deduped_cross_portal": 0,
        "below_min_score": 0,
        "output_count": 0,
        "by_origem": {},
    }

    by_id: dict[str, dict[str, Any]] = {}
    by_fp: dict[str, dict[str, Any]] = {}
    surviving: list[dict[str, Any]] = []

    for cand in combined:
        jid = cand["job_id"]
        fp = rules.job_fingerprint(cand["empresa"], cand["cargo"])
        if (jid and jid in seen_ids) or (fp and fp in seen_fps):
            stats["skipped_seen"] += 1
            continue
        existing = by_id.get(jid) if jid else None
        if existing is None and fp:
            existing = by_fp.get(fp)
        if existing is not None:
            stats["deduped_cross_portal"] += 1
            _merge_duplicate_metadata(existing, cand)
            continue

        if jid:
            by_id[jid] = cand
        if fp:
            by_fp[fp] = cand
        surviving.append(cand)

    final_jobs: list[dict[str, Any]] = []
    for cand in surviving:
        desc_missing = len(cand["descricao"]) < 40
        loc_norm = rules.norm_text(cand["localidade_modelo"])
        is_rem = "remoto" in loc_norm
        full_nb_norm = rules.norm_text(f"{cand['cargo']} {cand['localidade_modelo']} {cand['descricao']}")
        avoided_nb = cand["avoided_nb"] or (
            bool(avoided_nbs) and (not is_rem) and any(nb in full_nb_norm for nb in avoided_nbs)
        )
        emp_norm = rules.normalize_company_name(cand["empresa"])
        rej_comp = bool(emp_norm and emp_norm in fb_rules.rejected_companies)

        bd = scoring.score_job(
            cand,
            perfil,
            cv_cfg=cv_cfg,
            feedback_rules=fb_rules,
            desc_missing=desc_missing,
            rejected_company=rej_comp,
            avoided_nb=avoided_nb,
        )
        merged_alerts = list(dict.fromkeys([*cand["alerta_triagem"], *bd.alerta_triagem]))
        cand["compatibilidade"] = bd.score
        cand["score_heuristico"] = bd.score
        cand["score_breakdown"] = bd.to_dict()
        cand["descricao_ausente"] = desc_missing
        cand["alerta_triagem"] = merged_alerts
        cand["meets_min_score"] = (bd.score >= min_score) if min_score is not None else True
        if bd.obs_fragment:
            cand["observacoes"] = scoring.merge_score_observation(cand["observacoes"], bd.obs_fragment)

        if min_score is not None and bd.score < min_score:
            stats["below_min_score"] += 1
            continue

        final_jobs.append(cand)

    final_jobs.sort(
        key=lambda c: (
            -int(c.get("compatibilidade") or 0),
            0 if c.get("tipo_candidatura") == "Easy Apply" else 1,
            _source_rank(c, str(c.get("tipo_candidatura") or "")),
            str(c.get("empresa") or "").lower(),
            str(c.get("cargo") or "").lower(),
        )
    )

    by_origem: dict[str, int] = {}
    for j in final_jobs:
        orig = str(j.get("origem") or "Não informado")
        by_origem[orig] = by_origem.get(orig, 0) + 1
    stats["by_origem"] = dict(sorted(by_origem.items(), key=lambda it: (-it[1], it[0])))
    stats["output_count"] = len(final_jobs)

    return {
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "min_score_threshold": min_score,
        "stats": stats,
        "discoveredCompanySites": dict(discovered_company_sites or {}),
        "jobs": final_jobs,
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Consolida, deduplica e pontua vagas do LinkedIn e portais externos.")
    parser.add_argument(
        "--linkedin",
        nargs="*",
        default=[],
        help="Arquivo(s) JSON ou glob(s) com lotes coletados do LinkedIn",
    )
    parser.add_argument(
        "--external",
        nargs="*",
        default=[],
        help="Arquivo(s) JSON ou glob(s) com vagas externas (ex.: .playwright-mcp/external_jobs.json)",
    )
    parser.add_argument(
        "--out",
        default=str(common.PLAYWRIGHT_DIR / "triage_queue.json"),
        help="Caminho do JSON de saída da fila de triagem",
    )
    parser.add_argument(
        "--min-score",
        type=int,
        default=None,
        help="Compatibilidade mínima para manter na fila (padrão: mantém todas e registra o score)",
    )
    args = parser.parse_args(argv)

    perfil = common.load_perfil(required=False)
    cv_cfg, fb_rules = tracker._load_optional_cv_and_feedback(perfil)
    historico = tracker.load_historico()

    li_jobs: list[dict[str, Any]] = []
    ext_jobs: list[dict[str, Any]] = []
    discovered_sites: dict[str, str] = {}

    for path in _expand_input_paths(args.linkedin):
        items, sites = _load_jobs_payload(path)
        li_jobs.extend(items)
        discovered_sites.update(sites)

    ext_inputs = list(args.external or [])
    if not ext_inputs:
        default_ext = common.PLAYWRIGHT_DIR / "external_jobs.json"
        if default_ext.exists():
            ext_inputs = [str(default_ext)]
    for path in _expand_input_paths(ext_inputs):
        items, sites = _load_jobs_payload(path)
        ext_jobs.extend(items)
        discovered_sites.update(sites)

    result = triage_jobs(
        li_jobs,
        ext_jobs,
        perfil=perfil,
        cv_cfg=cv_cfg,
        feedback_rules=fb_rules,
        historico=historico,
        discovered_company_sites=discovered_sites,
        min_score=args.min_score,
    )
    out_path = Path(args.out)
    common.atomic_write_json(out_path, result)
    print(json.dumps({"out": str(out_path), "stats": result["stats"]}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
