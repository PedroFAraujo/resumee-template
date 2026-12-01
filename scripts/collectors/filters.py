"""Filtros determinísticos, classificação de frente, pré-score e deduplicação configuráveis."""

from __future__ import annotations

import re
from typing import Any

from .base import LocationEval
from .common import (
    SOURCE_PRIORITY,
    _extract_rejected_companies,
    _frente_cv_map,
    norm_text,
    project_common,
    tracker,
)
import rules  # noqa: E402
import scoring  # noqa: E402

CLOSED_JOB_RE = re.compile(
    r"vaga\s+encerrada|esta\s+vaga\s+nao\s+esta\s+mais\s+disponivel|"
    r"nao\s+esta\s+mais\s+disponivel|nao\s+aceita\s+mais\s+candidaturas|"
    r"no\s+longer\s+accepting|job\s+has\s+expired|position\s+has\s+been\s+filled"
)

KNOWN_EXTERNAL_STATES_RE = re.compile(
    r"\b(?:minas gerais|rio de janeiro|parana|rio grande do sul|santa catarina|bahia|"
    r"ceara|pernambuco|goias|distrito federal|brasilia|espirito santo|mato grosso|"
    r"amazonas|belo horizonte|curitiba|porto alegre|florianopolis|salvador|fortaleza|"
    r"recife|goiania|campinas|sorocaba|ribeirao preto)\b|"
    r"(?:,\s*|\s*[-/]\s*|\(\s*)(?:mg|rj|pr|rs|sc|ba|ce|pe|go|df|es|mt|ms|pa|am)(?:\s*\)|\b(?=\s*(?:,|-|/|$|\bbrasil\b|\bbrazil\b)))"
)


def _norm_list(values: list[str] | None) -> tuple[str, ...]:
    out: list[str] = []
    for v in values or []:
        nv = norm_text(v)
        if nv and nv not in out:
            out.append(nv)
    return tuple(out)


def _get_allowed_cities(perfil: dict | None) -> tuple[str, ...]:
    if not perfil:
        return ()
    filtros = perfil.get("filtros_linkedin", {})
    return _norm_list(filtros.get("cidades_permitidas_presencial"))


def _get_allowed_neighborhoods(perfil: dict | None) -> tuple[str, ...]:
    if not perfil:
        return ()
    filtros = perfil.get("filtros_linkedin", {})
    return _norm_list(filtros.get("bairros_permitidos_presencial"))


def _get_restricted_regions(perfil: dict | None = None) -> tuple[str, ...]:
    if not perfil:
        return ()
    filtros = perfil.get("filtros_linkedin", {})
    respostas = perfil.get("respostas_padrao", {})
    return _norm_list(
        [
            *(respostas.get("cidades_nao_disponiveis_presencial_hibrido") or []),
            *(filtros.get("regioes_evitar_presencial") or []),
        ]
    )


def _get_avoided_neighborhoods(perfil: dict | None = None) -> tuple[str, ...]:
    if not perfil:
        return ()
    filtros = perfil.get("filtros_linkedin", {})
    return _norm_list(filtros.get("bairros_evitar_presencial"))


def _frente_keywords(frente_obj: dict) -> list[str]:
    kws = [norm_text(k) for k in frente_obj.get("palavras_chave", []) if norm_text(k)]
    if kws:
        return kws
    derived: list[str] = []
    for raw in [frente_obj.get("nome", ""), *(frente_obj.get("termos_busca") or [])]:
        for tok in re.split(r"[\s/,|–—-]+", norm_text(raw)):
            if len(tok) >= 3 and tok not in ("para", "com", "dos", "das", "pleno", "junior", "senior"):
                if tok not in derived:
                    derived.append(tok)
    return derived


def _infer_frente(title: str, desc: str, perfil: dict | str | None = None, fallback: str = "") -> str:
    """Classifica a vaga em uma frente configurada em perfil['frentes'], priorizando o título."""
    if not isinstance(perfil, dict):
        return str(fallback or "Geral")
    frentes = perfil.get("frentes") or []
    if not frentes:
        return fallback or "Geral"

    default_frente = fallback or str(frentes[0].get("nome") or "Geral")
    title_norm = norm_text(title)
    desc_norm = norm_text(desc[:600])

    def _best_match(text_norm: str) -> str | None:
        best_name = None
        best_hits = 0
        for f in frentes:
            kws = _frente_keywords(f)
            hits = sum(1 for k in kws if re.search(rf"\b{re.escape(k)}", text_norm))
            if hits > best_hits:
                best_hits = hits
                best_name = str(f.get("nome") or default_frente)
        return best_name if best_hits > 0 else None

    return _best_match(title_norm) or _best_match(desc_norm) or default_frente


def _matches_board_relevance(title: str, cfg: dict, perfil: dict) -> bool:
    """Verifica se o título da vaga de um portal de empresa é aderente aos termos ou frentes configurados."""
    title_norm = norm_text(title)
    custom = _norm_list(cfg.get("palavras_relevantes"))
    if custom:
        return any(re.search(rf"\b{re.escape(w)}", title_norm) for w in custom)

    all_kws: list[str] = []
    for f in perfil.get("frentes") or []:
        all_kws.extend(_frente_keywords(f))
    if not all_kws:
        return True
    return any(re.search(rf"\b{re.escape(k)}", title_norm) for k in all_kws)


_REMOTE_SIGNAL_RE = re.compile(
    r"\bremoto\b|\bremote\b|home\s*office|teletrabalho|100%\s*remoto"
)
_REMOTE_NEGATION_RE = re.compile(
    r"\bnao\s+(?:e|sera|ha|tem|oferece|atua|trabalha|possui|modalidade|regime)?\s*$|"
    r"\bnao\s+(?:e|sera|oferece|atua|trabalha)\b.*\b(?:remoto|remote|home\s*office|teletrabalho)\b|"
    r"\bsem\s+(?:possibilidade\s+de\s+)?(?:home\s*office|remoto)\b|"
    r"\bpresencial\s*\(\s*nao\s+remoto"
)
_BENEFIT_VALUE_RE = re.compile(
    r"\b(?:vr|va|vt|vale\s*(?:refeicao|alimentacao|transporte)|auxilio|plr|ppr|bonus|premio|comissao|participacao\s+nos\s+lucros|ajuda\s+de\s+custo)\b"
)
_SALARY_ANCHOR_RE = re.compile(
    r"\b(?:salario|remuneracao|faixa\s*salarial|faixa|fixo|clt|mensal|bruto|salario\s+base)\b"
)


def _has_remote_signal(text: str) -> bool:
    """Detecta menção a trabalho remoto ignorando negações como 'não é remoto'."""
    txt = norm_text(text)
    if not txt:
        return False
    for m in _REMOTE_SIGNAL_RE.finditer(txt):
        around = txt[max(0, m.start() - 30) : min(len(txt), m.end() + 25)]
        before = txt[max(0, m.start() - 30) : m.start()]
        if _REMOTE_NEGATION_RE.search(before) or _REMOTE_NEGATION_RE.search(around):
            continue
        return True
    return False


def _matches_title_term(title_norm: str, term: str, force_boundary: bool = False) -> bool:
    if not term:
        return False
    if force_boundary or len(term) <= 3:
        return bool(re.search(rf"(?<!\w){re.escape(term)}(?!\w)", title_norm))
    return term in title_norm


def _is_excluded_title(title: str, perfil: dict) -> bool:
    filtros = perfil.get("filtros_linkedin", {})
    excluded_terms = [norm_text(t) for t in filtros.get("cargos_excluidos", [])]
    cond_rules: list[tuple[str, list[str]]] = [
        (
            norm_text(r.get("termo", "")),
            [norm_text(lvl) for lvl in r.get("excluir_niveis", [])],
        )
        for r in filtros.get("cargos_excluidos_condicionais", [])
    ]
    t = norm_text(title)
    if any(_matches_title_term(t, term) for term in excluded_terms):
        return True
    return any(
        _matches_title_term(t, rule_term)
        and any(_matches_title_term(t, lvl, force_boundary=True) for lvl in rule_levels)
        for rule_term, rule_levels in cond_rules
    )


def _is_excluded_seniority(title: str, perfil: dict) -> bool:
    raw_terms = perfil.get("filtros_linkedin", {}).get("excluir_senioridades") or []
    if not raw_terms:
        return False
    t = norm_text(title)
    for term in raw_terms:
        nt = norm_text(term)
        if not nt:
            continue
        if nt in ("sr", "senior"):
            if re.search(r"\b(?:sr\.?|senior)\b", t):
                return True
        elif re.search(rf"\b{re.escape(nt)}\b", t):
            return True
    return False


def _is_off_domain_title(title: str, perfil: dict | None = None) -> bool:
    filtros = (perfil or {}).get("filtros_linkedin", {})
    terms = _norm_list([
        *(filtros.get("cargos_fora_dominio") or []),
        *(filtros.get("termos_fora_de_escopo") or []),
    ])
    t = norm_text(title)
    if re.search(r"\brecrutamento\s+interno\b|\bvaga\s+interna\b|\bvaga\s+teste\b", t):
        return True
    if not terms:
        return False
    return any(re.search(rf"\b{re.escape(term)}\b", t) for term in terms)


def _is_profile_relevant_title(title: str, perfil: dict | None = None) -> bool:
    if not perfil:
        return True
    rel_terms = perfil.get("filtros_linkedin", {}).get("termos_relevancia_titulo") or []
    if not rel_terms:
        return True
    t = norm_text(title)
    for term in rel_terms:
        nt = norm_text(term)
        if not nt:
            continue
        if len(nt) <= 3:
            if re.search(rf"\b{re.escape(nt)}\b", t):
                return True
        elif nt in t:
            return True
    return False


def _is_temporary(title: str, desc: str, job_type: str = "") -> bool:
    if job_type == "vacancy_type_temporary":
        return True
    txt = norm_text(f"{title} {desc[:1200]}")
    m = re.search(r"\btemporari[oa]\b|contrato\s+temporario|vaga\s+temporaria|prazo\s+determinado", txt)
    if not m:
        return False
    trecho = txt[max(0, m.start() - 25) : min(len(txt), m.end() + 25)]
    if re.search(r"\bnao\s+(?:e|sera)\s+temporari|\befetiv[oa]\b.*\bnao\s+temporari", trecho):
        return False
    return True


def _is_exclusive_pcd(title: str) -> bool:
    t = norm_text(title)
    return bool(
        re.search(
            r"(?:exclusiv[oa]|afirmativ[oa])\s*(?:para\s*)?(?:pcd|pessoas?\s+com\s+deficiencia)|"
            r"\(\s*pcd\s*\)|[-|–—]\s*pcd\b|\bpcd\s*$",
            t,
        )
    )


def _is_below_min_salary(title: str, desc: str, min_salary: int) -> tuple[bool, int | None]:
    if min_salary <= 0:
        return False, None
    txt = f"{title} {desc}"
    anchored_values: list[int] = []
    unanchored_values: list[int] = []
    for m in re.finditer(r"R\$\s*([\d.]+)(?:,\d{2})?", txt, flags=re.I):
        digits = m.group(1).replace(".", "")
        if not digits.isdigit():
            continue
        val = int(digits)
        if not (800 <= val <= 50000):
            continue
        before = norm_text(txt[max(0, m.start() - 45) : m.start()])
        after = norm_text(txt[m.end() : min(len(txt), m.end() + 25)])
        b_matches = list(_BENEFIT_VALUE_RE.finditer(before))
        s_matches = list(_SALARY_ANCHOR_RE.finditer(before))
        last_benefit = b_matches[-1].end() if b_matches else -1
        last_salary = s_matches[-1].end() if s_matches else -1
        after_salary = bool(_SALARY_ANCHOR_RE.search(after))
        after_benefit = bool(_BENEFIT_VALUE_RE.search(after))

        if last_benefit > last_salary:
            continue
        if last_salary < 0 and after_benefit and not after_salary:
            continue

        if last_salary >= 0 or after_salary:
            anchored_values.append(val)
        else:
            unanchored_values.append(val)

    values = anchored_values or unanchored_values
    if not values:
        return False, None
    top_val = max(values)
    return (top_val < min_salary), top_val


def _detect_pj(cargo: str, desc: str) -> tuple[bool, str]:
    desc_norm = norm_text(f"{cargo} {desc}")
    m = re.search(
        r"(?:regime|modelo|tipo\s+de\s+contrato|contratacao|vaga)[:\s-]*(?:de\s*)?(?:pj|pessoa\s+juridica)\b|\bpessoa\s+juridica\b|\(pj\)|\bpj\b|\bautonom[oa]\b|100%\s*comissionad[oa]",
        desc_norm,
    )
    if not m:
        return False, ""
    idx = m.start()
    trecho = desc_norm[max(0, idx - 35) : min(len(desc_norm), idx + 65)]
    negated_or_vendor = re.search(
        r"nao\s*(?:e\s*|aceitamos\s*|sera\s*)?(?:pj|pessoa\s+juridica|autonom[oa])|fornecedor(?:es)?\s*(?:pj|pessoa\s+juridica)|parceiros?\s*(?:pj|pessoa\s+juridica)|clt\b.*nao\s*(?:pj|pessoa\s+juridica)|"
        r"(?:clientes?|carteira|contas?|cadastr\w*|faturamento|atendimento|produtos?|segmento|credito|vendas?|suporte)\s*(?:de\s+|para\s+|a\s+)?(?:pj|pessoa\s+juridica)",
        trecho,
    )
    strong_pj = re.search(
        r"(?:regime|modelo|tipo\s+de\s+contrato|contratacao|vaga)[:\s-]*(?:de\s*)?(?:pj|pessoa\s+juridica)|\(pj\)|(?:pj|pessoa\s+juridica)\s*(?:ou|\/)\s*clt|clt\s*(?:ou|\/)\s*(?:pj|pessoa\s+juridica)|\bautonom[oa]\b|100%\s*comissionad[oa]",
        trecho,
    )
    is_pj = (negated_or_vendor is None) and (strong_pj is not None or re.search(r"\bclt\b", trecho) is None)
    return is_pj, trecho


def _detect_weekend(cargo: str, desc: str) -> tuple[bool, str]:
    desc_norm = norm_text(f"{cargo} {desc}")
    m = re.search(
        r"escala\s*6\s*x\s*1|\b6x1\b|aos\s+sabados|sabados?\s+e\s+domingos?|domingo\s+a\s+domingo|trabalh\w*\s+(?:aos\s+|nos\s+|de\s+)?(?:sabados?|domingos?|finais?\s+de\s+semana)|atuacao\s+(?:aos\s+|nos\s+)?(?:sabados?|domingos?|finais?\s+de\s+semana)|disponibilidade\s+(?:para\s+)?(?:sabados?|domingos?|finais?\s+de\s+semana)|plantao\s+(?:aos\s+|nos\s+)?(?:sabados?|domingos?|finais?\s+de\s+semana)",
        desc_norm,
    )
    if not m:
        return False, ""
    idx = m.start()
    trecho = desc_norm[max(0, idx - 35) : min(len(desc_norm), idx + 65)]
    negated = re.search(
        r"nao\s+(?:trabalha|atua|exige).*?(?:sabado|domingo|final de semana)|folga\s+(?:aos\s+)?(?:sabados?|domingos?|finais?\s+de\s+semana)|segunda\s+a\s+sexta",
        trecho,
    ) and not re.search(r"6\s*x\s*1|domingo\s+a\s+domingo|incluindo\s+.*sabado", trecho)
    return (negated is None), trecho


def _get_outside_geo_spec(perfil: dict | None) -> dict[str, list[str]]:
    return rules.build_outside_geo_spec(perfil)


def evaluate_location_detail(
    loc_str: str,
    workplace_type: str = "",
    is_remote_flag: bool = False,
    city: str = "",
    state: str = "",
    allowed_cities: tuple[str, ...] | None = None,
    allowed_neighborhoods: tuple[str, ...] | None = None,
    restricted_regions: tuple[str, ...] | None = None,
    outside_geo_spec: dict[str, list[str]] | None = None,
    perfil: dict | None = None,
) -> LocationEval:
    """Avalia localidade/modelo e retorna LocationEval estruturado sem mutar dicionários."""
    raw_loc = str(loc_str or "").strip()
    raw_city = str(city or "").strip()
    raw_state = str(state or "").strip()
    wt_norm = norm_text(workplace_type)
    loc_norm = norm_text(raw_loc)
    city_norm = norm_text(raw_city)
    state_norm = norm_text(raw_state)
    full_norm = f"{city_norm} {state_norm} {loc_norm}".strip()

    is_remote = (
        is_remote_flag
        or wt_norm in ("remote", "remoto")
        or _has_remote_signal(f"{loc_norm} {wt_norm}")
    )
    is_hybrid = wt_norm in ("hybrid", "hibrido") or ("hibrid" in loc_norm)
    is_onsite = wt_norm in ("on-site", "onsite", "presencial") or ("presencial" in loc_norm)

    if is_remote:
        model_label = "Remoto"
        label = f"{raw_loc} ({model_label})" if raw_loc and "remoto" not in loc_norm else (raw_loc or "Brasil (Remoto)")
        return LocationEval(allowed=True, is_restricted=False, label=label, job_type="remoto", reason="remote")

    model_label = "Híbrido" if is_hybrid else ("Presencial" if is_onsite else "")
    job_type = "hibrido" if is_hybrid else ("presencial" if is_onsite else "indefinido")
    label = f"{raw_loc} ({model_label})" if (raw_loc and model_label and model_label.lower() not in loc_norm) else (raw_loc or model_label or "Não informado")

    reg_list = restricted_regions or ()
    if any(re.search(rf"\b{re.escape(reg)}\b", full_norm) for reg in reg_list if reg):
        return LocationEval(allowed=False, is_restricted=True, label=label, job_type=job_type, reason="restricted_region")

    cities = allowed_cities or ()
    neighborhoods = allowed_neighborhoods or ()
    if not cities and not neighborhoods:
        return LocationEval(allowed=True, is_restricted=False, label=label, job_type=job_type, reason="unrestricted")

    first_seg = city_norm or norm_text(re.split(r"[,/|–—-]", raw_loc)[0])
    first_seg = re.sub(r"\s*\(.*?\)\s*", " ", first_seg).strip()

    if not first_seg or first_seg in ("brazil", "brasil", "nao informado"):
        return LocationEval(allowed=False, is_restricted=False, label=label, job_type=job_type, reason="unspecified_location")

    if cities and any(re.search(rf"\b{re.escape(c)}\b", first_seg) for c in cities):
        return LocationEval(allowed=True, is_restricted=False, label=label, job_type=job_type, reason="allowed_city")

    if neighborhoods and any(re.search(rf"\b{re.escape(nb)}\b", first_seg) for nb in neighborhoods):
        rest_loc = norm_text(f"{raw_state} {' '.join(re.split(r'[,/|–—-]', raw_loc)[1:])}")
        geo_spec = outside_geo_spec if outside_geo_spec is not None else (rules.build_outside_geo_spec(perfil) if perfil else None)
        if geo_spec is not None:
            if rules.matches_outside_geo(rest_loc, geo_spec) and not any(c in rest_loc for c in cities):
                return LocationEval(allowed=False, is_restricted=False, label=label, job_type=job_type, reason="outside_geo")
        elif KNOWN_EXTERNAL_STATES_RE.search(rest_loc) and not any(c in rest_loc for c in cities):
            return LocationEval(allowed=False, is_restricted=False, label=label, job_type=job_type, reason="outside_state")
        return LocationEval(allowed=True, is_restricted=False, label=label, job_type=job_type, reason="allowed_neighborhood")

    return LocationEval(allowed=False, is_restricted=False, label=label, job_type=job_type, reason="outside_allowed_cities")


def _evaluate_location(
    loc_str: str,
    workplace_type: str = "",
    is_remote_flag: bool = False,
    city: str = "",
    state: str = "",
    allowed_cities: tuple[str, ...] | None = None,
    allowed_neighborhoods: tuple[str, ...] | None = None,
    restricted_regions: tuple[str, ...] | None = None,
    outside_geo_spec: dict[str, list[str]] | None = None,
    perfil: dict | None = None,
) -> tuple[bool, bool, str]:
    """Retorna (allowed, cidade_restrita_presencial, label_formatado)."""
    ev = evaluate_location_detail(
        loc_str,
        workplace_type=workplace_type,
        is_remote_flag=is_remote_flag,
        city=city,
        state=state,
        allowed_cities=allowed_cities,
        allowed_neighborhoods=allowed_neighborhoods,
        restricted_regions=restricted_regions,
        outside_geo_spec=outside_geo_spec,
        perfil=perfil,
    )
    return ev.allowed, ev.is_restricted, ev.label


def _safe_load_cv_cfg() -> dict[str, Any] | None:
    try:
        return project_common.load_curriculo_base()
    except FileNotFoundError:
        return None


def _compute_heuristic_score(
    job: dict[str, Any],
    perfil: dict | None = None,
    *,
    desc_missing: bool = False,
    rejected_company: bool = False,
    avoided_nb: bool = False,
    cv_cfg: dict[str, Any] | None = None,
    feedback_rules: scoring.FeedbackRules | None = None,
) -> int:
    breakdown = scoring.score_job(
        job,
        perfil,
        cv_cfg=cv_cfg,
        feedback_rules=feedback_rules,
        desc_missing=desc_missing,
        rejected_company=rejected_company,
        avoided_nb=avoided_nb,
    )
    return breakdown.score


def filter_and_dedupe(
    raw_jobs: list[dict[str, Any]],
    perfil: dict,
    seen_ids: set[str],
    seen_fps: set[str],
    stats: dict,
    feedback: dict[str, Any] | None = None,
    cv_cfg: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    cv_map = _frente_cv_map(perfil)
    effective_cv = cv_cfg if cv_cfg is not None else _safe_load_cv_cfg()
    fb_rules = scoring.extract_feedback_rules(feedback or {})
    filtros = perfil.get("filtros_linkedin", {})
    excluir_temp = bool(filtros.get("excluir_temporario", True))
    excluir_pcd = bool(filtros.get("excluir_exclusiva_pcd", False))
    min_salary = int(filtros.get("salario_minimo_clt") or 0)
    excluded_contracts = {norm_text(c) for c in (filtros.get("tipos_contrato_excluidos") or []) if norm_text(c)}
    exclude_pj = ("pj" in excluded_contracts) or ("pessoa juridica" in excluded_contracts)
    exclude_weekends = bool(filtros.get("excluir_finais_de_semana", True))
    avoided_neighborhoods = _get_avoided_neighborhoods(perfil)
    rejected_companies = fb_rules.rejected_companies or _extract_rejected_companies(feedback or {})

    ordered = sorted(raw_jobs, key=lambda j: SOURCE_PRIORITY.get(j.get("fonte", ""), 99))
    allowed_cities = _get_allowed_cities(perfil)
    allowed_neighborhoods = _get_allowed_neighborhoods(perfil)
    restricted_regions = _get_restricted_regions(perfil)
    outside_geo_spec = _get_outside_geo_spec(perfil)

    accepted: list[dict[str, Any]] = []
    batch_ids: set[str] = set()
    batch_fps: set[str] = set()

    for job in ordered:
        jid = job["job_id"]
        fp = tracker.job_fingerprint(job["empresa"], job["cargo"])
        job_type = str(job.get("tipo_vaga") or job.pop("_job_type", "") or "")
        if "_loc_allowed" in job or "_loc_restrita" in job:
            loc_allowed = bool(job.pop("_loc_allowed", True))
            loc_restrita = bool(job.pop("_loc_restrita", False))
        else:
            loc_ev = evaluate_location_detail(
                str(job.get("localidade_modelo") or ""),
                allowed_cities=allowed_cities,
                allowed_neighborhoods=allowed_neighborhoods,
                restricted_regions=restricted_regions,
                outside_geo_spec=outside_geo_spec,
                perfil=perfil,
            )
            loc_allowed = loc_ev.allowed
            loc_restrita = loc_ev.is_restricted

        if jid in seen_ids or (fp and fp in seen_fps):
            stats["skipped_seen"] += 1
            continue
        if jid in batch_ids or (fp and fp in batch_fps):
            stats["deduped_cross_source"] += 1
            continue

        if _is_excluded_title(job["cargo"], perfil):
            stats["skipped_excluded"] += 1
            continue

        if _is_excluded_seniority(job["cargo"], perfil):
            stats["skipped_seniority"] += 1
            continue

        if _is_off_domain_title(job["cargo"], perfil) or not _is_profile_relevant_title(job["cargo"], perfil):
            stats["skipped_off_domain"] += 1
            continue

        if loc_restrita or not loc_allowed:
            stats["skipped_location"] += 1
            continue

        if excluir_pcd and _is_exclusive_pcd(job["cargo"]):
            stats["skipped_pcd"] += 1
            continue

        if excluir_temp and _is_temporary(job["cargo"], job["descricao"], job_type=job_type):
            stats["skipped_temporary"] += 1
            continue

        below_sal, _ = _is_below_min_salary(job["cargo"], job["descricao"], min_salary)
        if below_sal:
            stats["skipped_salary"] += 1
            continue

        is_pj, pj_trecho = _detect_pj(job["cargo"], job["descricao"]) if exclude_pj else (False, "")
        if is_pj:
            stats["skipped_pj"] += 1
            continue

        other_contract = rules.detect_other_excluded_contract(job["cargo"], job["descricao"], excluded_contracts)
        if other_contract:
            stats["skipped_contract"] = stats.get("skipped_contract", 0) + 1
            continue

        exige_wk, wk_trecho = _detect_weekend(job["cargo"], job["descricao"]) if exclude_weekends else (False, "")
        if exige_wk:
            stats["skipped_weekend"] += 1
            continue

        frente = _infer_frente(job["cargo"], job["descricao"], perfil, fallback=str(job.get("frente") or ""))
        desc_missing = len(job.get("descricao", "")) < 40
        emp_norm = tracker.normalize_company_name(job.get("empresa", ""))
        rejected_comp = bool(emp_norm and emp_norm in rejected_companies)

        loc_norm = norm_text(job.get("localidade_modelo", ""))
        is_remote = "remoto" in loc_norm
        full_nb_norm = norm_text(f"{job.get('cargo', '')} {job.get('localidade_modelo', '')} {job.get('descricao', '')}")
        avoided_nb = bool(avoided_neighborhoods) and (not is_remote) and any(nb in full_nb_norm for nb in avoided_neighborhoods)

        breakdown = scoring.score_job(
            job,
            perfil,
            cv_cfg=effective_cv,
            feedback_rules=fb_rules,
            desc_missing=desc_missing,
            rejected_company=rejected_comp,
            avoided_nb=avoided_nb,
        )

        job["frente"] = frente
        job["cv_pdf"] = cv_map.get(frente, job.get("cv_pdf", ""))
        job["is_pj"] = is_pj
        job["pj_trecho"] = pj_trecho
        job["exige_fim_de_semana"] = exige_wk
        job["fim_de_semana_trecho"] = wk_trecho
        job["cidade_restrita_presencial"] = False
        job["descricao_ausente"] = desc_missing
        job["alerta_triagem"] = breakdown.alerta_triagem
        job["score_heuristico"] = breakdown.score
        job["score_breakdown"] = breakdown.to_dict()
        if breakdown.obs_fragment:
            job["observacoes"] = scoring.merge_score_observation(str(job.get("observacoes") or ""), breakdown.obs_fragment)

        batch_ids.add(jid)
        if fp:
            batch_fps.add(fp)
        accepted.append(job)

    accepted.sort(
        key=lambda j: (-int(j.get("score_heuristico", 0)), SOURCE_PRIORITY.get(j.get("fonte", ""), 99))
    )
    return accepted
