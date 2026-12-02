#!/usr/bin/env python3
"""Motor explicável de compatibilidade, gaps de currículo e feedback loop de rejeições."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

import rules

_THEME_PATTERNS: dict[str, tuple[str, ...]] = {
    "salario": ("salario", "remuneracao", "baixa remuneracao", "abaixo do esperado", "pretensao"),
    "idioma": ("ingles", "english", "espanhol", "spanish", "fluente", "bilingue"),
    "distancia": ("distancia", "longe", "muito longe", "deslocamento", "presencial"),
    "contrato": ("pj", "temporario", "cooperado", "estagio"),
    "escala": ("sabado", "domingo", "fim de semana", "6x1", "plantao"),
}

_STOPWORDS = {
    "para", "com", "sem", "nao", "mais", "menos", "muito", "vaga", "vagas", "empresa",
    "cargo", "modelo", "requisitos", "requisito", "especifico", "interessa", "baixo",
    "baixa", "acima", "abaixo", "analista", "assistente", "coordenador", "pleno",
    "junior", "senior", "trabalho", "atuacao", "regime", "contratacao",
}

_KNOWN_GAP_RULES: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = (
    ("Inglês avançado/fluente", (r"ingles\s+(?:avancado|fluente)", r"english\s+(?:advanced|fluent)"), ("ingles avancado", "ingles fluente", "bilingue")),
    ("Espanhol", (r"\bespanhol\b", r"\bspanish\b"), ("espanhol",)),
    ("SAP", (r"\bsap\b",), ("sap",)),
    ("Salesforce", (r"\bsalesforce\b",), ("salesforce",)),
    ("Python", (r"\bpython\b",), ("python",)),
    ("SQL", (r"\bsql\b",), ("sql",)),
    ("Power BI", (r"\bpower\s*bi\b",), ("power bi", "powerbi")),
    ("Excel avançado", (r"\bexcel\s+avancad",), ("excel",)),
    ("Tableau", (r"\btableau\b",), ("tableau",)),
    ("Looker", (r"\blooker\b",), ("looker",)),
    ("AWS", (r"\baws\b",), ("aws", "amazon web services")),
    ("Azure", (r"\bazure\b",), ("azure",)),
    ("Docker", (r"\bdocker\b",), ("docker",)),
    ("Kubernetes", (r"\bkubernetes\b|\bk8s\b",), ("kubernetes", "k8s")),
    ("React", (r"\breact(?:\.js)?\b",), ("react",)),
    ("Angular", (r"\bangular\b",), ("angular",)),
    ("Java", (r"\bjava\b(?!script)",), ("java",)),
    ("C#", (r"(?<!\w)c#(?!\w)",), ("c#",)),
    ("CNH", (r"\bcnh\b|\bcarteira\s+de\s+habilitacao\b",), ("cnh", "habilitacao")),
)

_SCORE_MARKER_RE = re.compile(r"\s*\[Score\s+\d+%[^\]]*\]")


@dataclass
class FeedbackRules:
    rejected_companies: set[str] = field(default_factory=set)
    penalty_themes: dict[str, int] = field(default_factory=dict)
    penalty_keywords: dict[str, int] = field(default_factory=dict)
    raw_count: int = 0


@dataclass
class ScoreBreakdown:
    score: int
    matched_skills: list[str] = field(default_factory=list)
    missing_skills: list[str] = field(default_factory=list)
    penalties: list[str] = field(default_factory=list)
    alerta_triagem: list[str] = field(default_factory=list)
    obs_fragment: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "score": self.score,
            "matched_skills": list(self.matched_skills),
            "missing_skills": list(self.missing_skills),
            "penalties": list(self.penalties),
            "alerta_triagem": list(self.alerta_triagem),
        }


def _frente_protected_tokens(perfil: dict[str, Any] | None) -> set[str]:
    tokens: set[str] = set()
    if not perfil:
        return tokens
    for f in perfil.get("frentes") or []:
        if not isinstance(f, dict):
            continue
        for raw in [f.get("nome") or "", *(f.get("palavras_chave") or [])]:
            normed = rules.norm_text(str(raw))
            for tok in re.findall(r"[a-z0-9]{4,}", normed):
                tokens.add(tok)
    return tokens


def extract_feedback_rules(
    feedback: dict[str, Any] | None,
    *,
    perfil: dict[str, Any] | None = None,
) -> FeedbackRules:
    """Extrai empresas rejeitadas, temas e palavras recorrentes de rejeicoes_feedback.json."""
    rejeicoes = (feedback or {}).get("rejeicoes") or []
    fb_cfg = (perfil or {}).get("feedback_loop") or {}
    ignored_reasons = [
        rules.norm_text(str(m))
        for m in (fb_cfg.get("ignorar_motivos") or [])
        if rules.norm_text(str(m))
    ]
    extra_generic = {
        rules.normalize_company_name(str(c))
        for c in (fb_cfg.get("agregadores_ignorar_empresa") or [])
        if rules.normalize_company_name(str(c))
    }
    ignored_companies = rules.GENERIC_COMPANIES | extra_generic
    protected_tokens = _frente_protected_tokens(perfil)

    companies: set[str] = set()
    theme_counts: Counter[str] = Counter()
    kw_counts: Counter[str] = Counter()

    for rej in rejeicoes:
        if not isinstance(rej, dict):
            continue
        motivo = rules.norm_text(str(rej.get("motivo_rejeicao") or ""))
        if motivo and any(
            motivo == ign or (len(ign) >= 4 and ign in motivo)
            for ign in ignored_reasons
        ):
            continue

        emp = rules.normalize_company_name(str(rej.get("empresa") or ""))
        if emp and emp not in ignored_companies:
            companies.add(emp)

        cargo = rules.norm_text(str(rej.get("cargo") or ""))
        combined = f"{motivo} {cargo}".strip()
        if not combined:
            continue

        for theme, triggers in _THEME_PATTERNS.items():
            if any(t in motivo for t in triggers):
                theme_counts[theme] += 1

        seen_in_row: set[str] = set()
        for tok in re.findall(r"[a-z0-9]{4,}", motivo):
            if tok not in _STOPWORDS and tok not in protected_tokens and tok not in seen_in_row:
                seen_in_row.add(tok)
                kw_counts[tok] += 1

    penalty_keywords = {kw: cnt for kw, cnt in kw_counts.items() if cnt >= 2}
    return FeedbackRules(
        rejected_companies=companies,
        penalty_themes=dict(theme_counts),
        penalty_keywords=penalty_keywords,
        raw_count=len(rejeicoes),
    )


def _cv_corpus_text(cv_cfg: dict[str, Any] | None) -> str:
    if not cv_cfg:
        return ""
    parts: list[str] = []
    parts.extend(str(s) for s in (cv_cfg.get("skills_padrao") or []))
    parts.extend(str(s) for s in (cv_cfg.get("idiomas_cursos") or []))
    parts.extend(str(s) for s in (cv_cfg.get("formacao") or []))
    for rule in (cv_cfg.get("tags_personalizacao") or {}).values():
        if isinstance(rule, dict):
            parts.append(str(rule.get("skill") or ""))
            parts.append(str(rule.get("destaque_resumo") or ""))
            parts.extend(str(k) for k in (rule.get("keywords") or []))
    for exp in cv_cfg.get("experiencias") or []:
        if isinstance(exp, dict):
            parts.append(str(exp.get("cargo_padrao") or ""))
            for b in exp.get("bullets") or []:
                if isinstance(b, dict):
                    parts.append(str(b.get("texto") or ""))
    return rules.norm_text(" ".join(parts))


def _frente_keywords(frente_obj: dict[str, Any]) -> list[str]:
    kws = [rules.norm_text(str(k)) for k in (frente_obj.get("palavras_chave") or []) if rules.norm_text(str(k))]
    if kws:
        return kws
    derived: list[str] = []
    for raw in [frente_obj.get("nome", ""), *(frente_obj.get("termos_busca") or [])]:
        for tok in re.split(r"[\s/,|–—-]+", rules.norm_text(str(raw))):
            if len(tok) >= 3 and tok not in ("para", "com", "dos", "das", "pleno", "junior", "senior"):
                if tok not in derived:
                    derived.append(tok)
    return derived


def _kw_match(text_norm: str, kw: str) -> bool:
    if not kw:
        return False
    if len(kw) <= 4:
        return bool(re.search(rf"(?<!\w){re.escape(kw)}(?!\w)", text_norm))
    return bool(re.search(rf"(?<!\w){re.escape(kw)}", text_norm))


def merge_score_observation(existing_obs: str, obs_fragment: str) -> str:
    """Mescla o bloco explicável [Score ...] de forma idempotente em Observações."""
    cleaned = _SCORE_MARKER_RE.sub("", str(existing_obs or "")).strip()
    frag = str(obs_fragment or "").strip()
    if not frag:
        return cleaned
    if not cleaned:
        return frag
    return f"{cleaned} {frag}".strip()


def _select_best_frente(
    title_norm: str,
    desc_norm: str,
    frentes: list[dict[str, Any]],
    explicit_frente: str = "",
) -> tuple[str, int, int]:
    """Seleciona a única frente mais aderente para pontuar sem inflação cross-frente."""
    explicit_norm = rules.norm_text(explicit_frente)
    best_name = ""
    best_title_hits = 0
    best_desc_hits = 0
    best_rank = (-1, -1, -1)

    for f in frentes:
        if not isinstance(f, dict):
            continue
        t_hits = 0
        d_hits = 0
        for kw in _frente_keywords(f):
            if re.search(rf"\b{re.escape(kw)}", title_norm):
                t_hits += 1
            elif re.search(rf"\b{re.escape(kw)}", desc_norm):
                d_hits += 1
        f_name = str(f.get("nome") or "")
        tie_explicit = 1 if (explicit_norm and explicit_norm == rules.norm_text(f_name)) else 0
        rank = (t_hits, d_hits, tie_explicit)
        if (t_hits > 0 or d_hits > 0) and rank > best_rank:
            best_rank = rank
            best_name = f_name
            best_title_hits = t_hits
            best_desc_hits = d_hits

    return best_name, best_title_hits, best_desc_hits


def score_job(
    job: dict[str, Any],
    perfil: dict[str, Any] | None = None,
    *,
    cv_cfg: dict[str, Any] | None = None,
    feedback_rules: FeedbackRules | None = None,
    desc_missing: bool | None = None,
    rejected_company: bool | None = None,
    avoided_nb: bool = False,
) -> ScoreBreakdown:
    """Calcula compatibilidade explicável cruzando vaga, perfil, curriculo_base e feedback."""
    cargo = str(job.get("Cargo") or job.get("cargo") or "")
    empresa = str(job.get("Nome da Empresa") or job.get("empresa") or "")
    desc = str(job.get("Descrição Resumida") or job.get("descricao") or "")
    loc = str(job.get("Localidade / Modelo") or job.get("localidade_modelo") or "")
    explicit_frente = str(job.get("Frente") or job.get("frente") or "")

    title_norm = rules.norm_text(cargo)
    desc_norm = rules.norm_text(desc)
    full_norm = f"{title_norm} {desc_norm}".strip()
    loc_norm = rules.norm_text(loc)

    positive_score = 40
    filtros = (perfil or {}).get("filtros_linkedin", {})
    frentes = (perfil or {}).get("frentes") or []

    _best_frente, best_title_hits, best_desc_hits = _select_best_frente(
        title_norm,
        desc_norm,
        frentes,
        explicit_frente=explicit_frente,
    )
    positive_score += min(22, best_title_hits * 11)
    positive_score += min(8, best_desc_hits * 3)

    title_bonus = 0
    for raw_b in filtros.get("palavras_bonus_titulo") or []:
        b_kw = rules.norm_text(str(raw_b))
        if b_kw and b_kw in title_norm:
            title_bonus += 5
    positive_score += min(10, title_bonus)

    desc_bonus = 0
    for raw_bd in filtros.get("palavras_bonus_descricao") or []:
        bd_kw = rules.norm_text(str(raw_bd))
        if bd_kw and (bd_kw in desc_norm or bd_kw in title_norm):
            desc_bonus += 4
    positive_score += min(8, desc_bonus)

    nivel = rules.norm_text(str(filtros.get("nivel") or ""))
    if nivel and re.search(rf"\b{re.escape(nivel)}\b", title_norm):
        positive_score += 5

    if "remoto" in loc_norm or "hibrido" in loc_norm:
        positive_score += 4
    if len(desc) >= 120:
        positive_score += 3

    matched_skills: list[str] = []
    missing_skills: list[str] = []
    if cv_cfg:
        for tag_id, rule in (cv_cfg.get("tags_personalizacao") or {}).items():
            if not isinstance(rule, dict):
                continue
            kws = [rules.norm_text(str(k)) for k in (rule.get("keywords") or []) if rules.norm_text(str(k))]
            if any(_kw_match(full_norm, kw) for kw in kws):
                label = str(rule.get("subtitulo") or tag_id).strip()
                if label and label not in matched_skills:
                    matched_skills.append(label)

        cv_corpus = _cv_corpus_text(cv_cfg)
        for gap_label, job_patterns, cv_markers in _KNOWN_GAP_RULES:
            if any(re.search(pat, full_norm) for pat in job_patterns):
                if not any(m in cv_corpus for m in cv_markers):
                    missing_skills.append(gap_label)
                elif gap_label not in matched_skills:
                    matched_skills.append(gap_label)

    positive_score += min(9, len(matched_skills) * 3)
    # Limita o subtotal positivo em 100 antes das penalidades para não mascarar gaps eliminatórios
    score = min(100, positive_score)

    is_desc_missing = desc_missing if desc_missing is not None else (bool(full_norm) and len(desc.strip()) < 40 and desc_missing is not None)
    penalties: list[str] = []
    alertas: list[str] = []

    raw_title_pen = 0
    for raw_p in filtros.get("palavras_penalidade_titulo") or []:
        p_kw = rules.norm_text(str(raw_p))
        if p_kw and (re.search(rf"(?<!\w){re.escape(p_kw)}(?!\w)", title_norm) if len(p_kw) <= 4 else (p_kw in title_norm)):
            raw_title_pen += 12
    title_pen = min(24, raw_title_pen)
    if title_pen > 0:
        score -= title_pen
        penalties.append(f"titulo_penalidade(-{title_pen})")

    gap_penalty = min(40, len(missing_skills) * 12)
    if gap_penalty > 0:
        score -= gap_penalty
        penalties.append(f"gaps_obrigatorios(-{gap_penalty})")

    if is_desc_missing:
        score -= 18
        penalties.append("descricao_ausente(-18)")
        alertas.append("Sem descrição coletada — validar regime/jornada/requisitos no link")

    fb = feedback_rules or FeedbackRules()
    emp_norm = rules.normalize_company_name(empresa)
    is_rej_comp = rejected_company if rejected_company is not None else bool(emp_norm and emp_norm in fb.rejected_companies)
    if is_rej_comp:
        score -= 15
        penalties.append("empresa_rejeitada(-15)")
        alertas.append("Empresa já rejeitada anteriormente")

    if avoided_nb:
        score -= 20
        penalties.append("bairro_evitado(-20)")
        alertas.append("Menção a bairro evitado configurado no perfil")

    matched_fb_themes = 0
    if fb.penalty_themes:
        if fb.penalty_themes.get("idioma") and any(re.search(r"(?:ingles\s+(?:avancado|fluente)|bilingue)", full_norm) for _ in (1,)) and "Inglês avançado/fluente" in missing_skills:
            matched_fb_themes += 1
            alertas.append("Requisito de idioma alinhado a rejeições anteriores")
        if fb.penalty_themes.get("distancia") and "presencial" in loc_norm and "remoto" not in loc_norm:
            matched_fb_themes += 1
            alertas.append("Modelo presencial semelhante a rejeições anteriores")
    for kw in fb.penalty_keywords:
        if _kw_match(title_norm, kw):
            matched_fb_themes += 1
            alertas.append(f"Termo '{kw}' recorrente em rejeições anteriores")
            break

    if matched_fb_themes:
        delta = min(2, matched_fb_themes) * 8
        score -= delta
        penalties.append(f"feedback_padrao(-{delta})")

    final_score = max(0, min(100, int(score)))

    parts = [f"Score {final_score}%"]
    if matched_skills:
        parts.append(f"Match: {', '.join(matched_skills[:3])}")
    if missing_skills:
        parts.append(f"Gaps: {', '.join(missing_skills[:3])}")
    if alertas:
        parts.append(f"Alertas: {len(alertas)}")
    obs_fragment = f"[{' | '.join(parts)}]" if (cv_cfg or matched_skills or missing_skills or penalties) else ""

    return ScoreBreakdown(
        score=final_score,
        matched_skills=matched_skills[:6],
        missing_skills=missing_skills[:5],
        penalties=penalties,
        alerta_triagem=alertas,
        obs_fragment=obs_fragment,
    )
