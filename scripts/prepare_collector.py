#!/usr/bin/env python3
"""Gera os scripts JS de coleta paralela e finalização segura de Easy Apply para Playwright MCP."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path
from urllib.parse import quote

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import common  # noqa: E402
import rules  # noqa: E402
import scoring  # noqa: E402
import storage  # noqa: E402
import tracker  # noqa: E402

DEFAULT_OUT = common.PLAYWRIGHT_DIR / "run_collector.js"
DEFAULT_FINISH_OUT = common.PLAYWRIGHT_DIR / "run_easy_apply_finish.js"
COLLECTOR_TEMPLATE_PATH = SCRIPTS_DIR / "js" / "collector.template.js"
FINISH_TEMPLATE_PATH = SCRIPTS_DIR / "js" / "easy_apply_finish.template.js"

JS_TEMPLATE = COLLECTOR_TEMPLATE_PATH.read_text(encoding="utf-8")
FINISH_JS_TEMPLATE = FINISH_TEMPLATE_PATH.read_text(encoding="utf-8")


def render_js_template(template: str, placeholder: str, payload: dict) -> str:
    """Injeta payload JSON em um template JS escapando separadores de linha Unicode."""
    encoded = json.dumps(payload, ensure_ascii=False).replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    return template.replace(placeholder, encoded)


def compute_dynamic_hours(perfil: dict, historico: dict) -> int:
    """Calcula janela dinâmica (>= 36h, máx 168h) pela última data registrada no histórico."""
    filtros = perfil.get("filtros_linkedin", {})
    base_h = max(36, int(filtros.get("janela_diaria_horas") or 24) + 12)
    vagas = historico.get("vagas", {})
    dates: list[dt.date] = []
    for v in vagas.values():
        raw = str(v.get("Data") or "").strip()
        if raw:
            d = tracker.parse_date_any(raw)
            if d is not None:
                dates.append(d)
    if not dates:
        first_days = int(filtros.get("janela_primeira_busca_dias") or 7)
        return min(168, max(base_h, first_days * 24))
    days_diff = max(0, (dt.date.today() - max(dates)).days)
    return min(168, max(base_h, days_diff * 24 + 24))


def build_searches(perfil: dict, hours: int | None = None) -> list[dict]:
    filtros = perfil.get("filtros_linkedin", {})
    janela_h = hours if hours is not None else int(filtros.get("janela_diaria_horas") or 24)
    f_tpr = f"r{janela_h * 3600}"
    localidades = filtros.get("localidades", [])
    searches: list[dict] = []

    for frente in perfil.get("frentes", []):
        nome = frente["nome"]
        cv_pdf = str(common.resolve_path(frente["cv_pdf"]))
        queries = frente.get("buscas_booleanas") or frente.get("termos_busca") or []
        for query in queries:
            for loc in localidades:
                loc_str = loc.get("location", "")
                modelos = [m.lower() for m in loc.get("modelos", [])]
                # 1=Presencial, 2=Remoto, 3=Híbrido
                wt_codes = []
                if any("presencial" in m for m in modelos):
                    wt_codes.append("1")
                if any("remoto" in m for m in modelos):
                    wt_codes.append("2")
                if any("híbrido" in m or "hibrido" in m for m in modelos):
                    wt_codes.append("3")
                f_wt = "%2C".join(wt_codes) if wt_codes else ""
                url = (
                    f"https://www.linkedin.com/jobs/search/?keywords={quote(query)}"
                    f"&location={quote(loc_str)}&f_TPR={f_tpr}&sortBy=DD"
                )
                if f_wt:
                    url += f"&f_WT={f_wt}"
                searches.append(
                    {
                        "frente": nome,
                        "cv_pdf": cv_pdf,
                        "query": query,
                        "localidade_label": loc.get("nome", loc_str),
                        "is_remote": wt_codes == ["2"],
                        "url": url,
                    }
                )
    return searches


def main() -> None:
    parser = argparse.ArgumentParser(description="Prepara coletor paralelo e finalizador Easy Apply.")
    parser.add_argument("--hours", type=int, default=None, help="Janela de busca em horas (padrão: dinâmica pelo histórico)")
    parser.add_argument("--candidates-json", default=None, help="Arquivo JSON com pendingOverflow para inspecionar em lote")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="Caminho do arquivo JS coletor gerado")
    parser.add_argument("--finish-out", default=str(DEFAULT_FINISH_OUT), help="Caminho do arquivo JS Easy Apply finish gerado")
    args = parser.parse_args()

    perfil = common.load_perfil()
    historico = tracker.load_historico()
    db_path = tracker._effective_db_path(perfil)
    company_sites_cache = storage.get_company_cache(db_path)
    fb_payload = {}
    if common.FEEDBACK_PATH.exists():
        try:
            fb_payload = json.loads(common.FEEDBACK_PATH.read_text(encoding="utf-8"))
        except Exception:
            fb_payload = {}
    fb_rules = scoring.extract_feedback_rules(fb_payload, perfil=perfil)
    rejected_feedback = {
        "companies": sorted(fb_rules.rejected_companies),
        "penaltyTerms": sorted(fb_rules.penalty_keywords.keys()),
        "penaltyThemes": sorted(fb_rules.penalty_themes.keys()),
    }
    filtros = perfil.get("filtros_linkedin", {})
    respostas = perfil.get("respostas_padrao", {})

    vagas_map = historico.get("vagas", {})
    seen_ids = list(vagas_map.keys())
    dedup_days = int(filtros.get("janela_dedup_dias") or 30)
    seen_fps = sorted(
        rules.active_seen_fingerprints(
            vagas_map,
            window_days=dedup_days,
            parse_date_fn=tracker.parse_date_any,
        )
    )
    excluded_terms = filtros.get("cargos_excluidos", [])
    excluded_seniorities = filtros.get("excluir_senioridades", [])
    exclude_temporary = bool(filtros.get("excluir_temporario", True))
    exclude_exclusive_pcd = bool(filtros.get("excluir_exclusiva_pcd", False))
    off_domain_terms = list(
        dict.fromkeys(
            [
                *(filtros.get("cargos_fora_dominio") or []),
                *(filtros.get("termos_fora_de_escopo") or []),
            ]
        )
    )
    profile_relevance_terms = filtros.get("termos_relevancia_titulo", [])
    allowed_cities = filtros.get("cidades_permitidas_presencial", [])
    allowed_neighborhoods = filtros.get("bairros_permitidos_presencial", [])
    avoided_neighborhoods = filtros.get("bairros_evitar_presencial", [])
    conditional_exclusions = filtros.get("cargos_excluidos_condicionais", [])
    restricted_cities = list(
        dict.fromkeys(
            [
                *(respostas.get("cidades_nao_disponiveis_presencial_hibrido", []) or []),
                *(filtros.get("regioes_evitar_presencial", []) or []),
            ]
        )
    )
    excluded_contracts = filtros.get("tipos_contrato_excluidos", [])
    min_salary = int(filtros.get("salario_minimo_clt") or 0)
    exclude_weekends = bool(filtros.get("excluir_finais_de_semana", True))
    max_tabs = int(filtros.get("max_abas_paralelas") or 3)
    outside_geo = rules.build_outside_geo_spec(perfil)

    hours_window = args.hours if args.hours is not None else compute_dynamic_hours(perfil, historico)
    searches = build_searches(perfil, hours=hours_window)
    direct_candidates = json.loads(Path(args.candidates_json).read_text(encoding="utf-8")) if args.candidates_json else []

    payload = {
        "seenIds": seen_ids,
        "seenFingerprints": seen_fps,
        "excludedTerms": excluded_terms,
        "excludedSeniorities": excluded_seniorities,
        "excludeTemporary": exclude_temporary,
        "excludeExclusivePcd": exclude_exclusive_pcd,
        "offDomainTerms": off_domain_terms,
        "profileRelevanceTerms": profile_relevance_terms,
        "allowedCities": allowed_cities,
        "allowedNeighborhoods": allowed_neighborhoods,
        "avoidedNeighborhoods": avoided_neighborhoods,
        "conditionalExclusions": conditional_exclusions,
        "restrictedCities": restricted_cities,
        "outsideGeo": outside_geo,
        "excludedContractTypes": excluded_contracts,
        "minSalary": min_salary,
        "excludeWeekends": exclude_weekends,
        "maxParallelTabs": max_tabs,
        "companySitesCache": company_sites_cache,
        "rejectedFeedback": rejected_feedback,
        "searches": searches,
        "directCandidates": direct_candidates,
    }
    out_path = Path(args.out)
    common.atomic_write_text(
        out_path,
        render_js_template(JS_TEMPLATE, "__INPUT_JSON__", payload),
    )

    raw_salary = respostas.get("pretensao_salarial_clt")
    salary_digits = re.sub(r"\D+", "", str(raw_salary)) if raw_salary is not None else ""
    raw_english = respostas.get("nivel_ingles")
    english_level = str(raw_english).strip() if raw_english is not None else ""
    hybrid_cities = [
        str(c).strip()
        for c in (respostas.get("cidades_disponiveis_hibrido") or [])
        if str(c).strip()
    ]

    finish_cfg = {
        "immediateStart": bool(respostas.get("disponibilidade_inicio_imediato", True)),
        "availableWeekends": bool(respostas.get("disponivel_finais_de_semana", False)),
        "restrictedCities": restricted_cities,
        "pauseTokens": respostas.get("palavras_pausar_manual", ["viag", "salar", "pretens", "remunerac", "planta"]),
        "salaryClt": salary_digits or None,
        "englishLevel": english_level or None,
        "hybridAvailableCities": hybrid_cities,
    }
    finish_out_path = Path(args.finish_out)
    common.atomic_write_text(
        finish_out_path,
        render_js_template(FINISH_JS_TEMPLATE, "__FINISH_CFG_JSON__", finish_cfg),
    )

    print(json.dumps({
        "collector_js": str(out_path),
        "finish_js": str(finish_out_path),
        "hours_window": hours_window,
        "searches_count": len(searches),
        "seen_ids_count": len(seen_ids),
        "excluded_terms_count": len(excluded_terms),
        "restricted_cities_count": len(restricted_cities),
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
