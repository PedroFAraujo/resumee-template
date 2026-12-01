#!/usr/bin/env python3
"""Gera currículos personalizados em PDF (1 página ATS) para cada vaga da planilha."""

from __future__ import annotations

import argparse
import re
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import common  # noqa: E402
import generate_cvs  # noqa: E402
import rules  # noqa: E402
import tracker  # noqa: E402


def _keyword_matches(text: str, kw: str) -> bool:
    if not kw:
        return False
    if len(kw) in (3, 4) and kw.isalpha() and not kw.endswith("s"):
        return bool(re.search(rf"(?<!\w){re.escape(kw)}s?(?!\w)", text))
    if len(kw) <= 4:
        return bool(re.search(rf"(?<!\w){re.escape(kw)}(?!\w)", text))
    return bool(re.search(rf"(?<!\w){re.escape(kw)}", text))


def detect_tags(vaga: dict, cv_cfg: dict) -> list[str]:
    """Identifica tags do curriculo_base.json presentes no título, frente ou descrição da vaga."""
    text = common.ascii_lower(
        f"{vaga.get('Frente', '')} {vaga.get('Cargo', '')} "
        f"{vaga.get('Descrição Resumida', '')} {vaga.get('Observações', '')}"
    )
    matched: list[str] = []
    for tag_id, rule in cv_cfg.get("tags_personalizacao", {}).items():
        keywords = [common.ascii_lower(k) for k in rule.get("keywords", []) if k]
        if any(_keyword_matches(text, k) for k in keywords):
            matched.append(tag_id)
    return matched


def _find_frente_cfg(cv_cfg: dict, frente: str) -> dict:
    for item in cv_cfg.get("curriculos_mestres", []):
        if item.get("frente") == frente:
            return item
    mestres = cv_cfg.get("curriculos_mestres", [])
    return mestres[0] if mestres else {}


def _clean_cargo_title(cargo_raw: str) -> str:
    """Remove sufixos de localidade, modelo de trabalho e pipes de um título de vaga."""
    return rules.clean_job_title_for_display(cargo_raw)


def build_subtitle(vaga: dict, tags: list[str], cv_cfg: dict) -> str:
    cargo_raw = (vaga.get("Cargo") or "").strip()
    cargo_clean = _clean_cargo_title(cargo_raw)
    cargo_upper = cargo_clean.upper() if cargo_clean else "PROFISSIONAL"

    tag_rules = cv_cfg.get("tags_personalizacao", {})
    specs: list[str] = []
    for t in tags:
        label = (tag_rules.get(t, {}).get("subtitulo") or "").strip()
        if label and label not in specs:
            specs.append(label)

    if not specs:
        frente_cfg = _find_frente_cfg(cv_cfg, vaga.get("Frente", ""))
        specs = list(frente_cfg.get("subtitulo_fallback_specs") or [])

    if not specs:
        return cargo_upper
    return f"{cargo_upper}  |  {' • '.join(specs[:3])}"


def build_summary(vaga: dict, tags: list[str], cv_cfg: dict) -> str:
    labels = generate_cvs.get_cv_labels(cv_cfg)
    cargo_raw = (vaga.get("Cargo") or "").strip()
    cargo = _clean_cargo_title(cargo_raw) or cargo_raw or labels["default_role"]
    empresa = (vaga.get("Nome da Empresa") or labels["default_company"]).strip()
    tpl = cv_cfg.get("resumo_template", {})
    tag_rules = cv_cfg.get("tags_personalizacao", {})

    max_destaques = int(tpl.get("max_destaques") or 4)
    highlights: list[str] = []
    for t in tags:
        d = (tag_rules.get(t, {}).get("destaque_resumo") or "").strip()
        if d and d not in highlights:
            highlights.append(d)

    if not highlights:
        frente_cfg = _find_frente_cfg(cv_cfg, vaga.get("Frente", ""))
        highlights = list(frente_cfg.get("destaques_fallback") or [])

    selected = "; ".join(highlights[:max_destaques])

    nota_cfg = tpl.get("nota_setor_condicional", {})
    gatilhos = set(nota_cfg.get("tags_gatilho") or [])
    if gatilhos and any(t in gatilhos for t in tags):
        sector_note = nota_cfg.get("se_ativo", "")
    else:
        sector_note = nota_cfg.get("padrao", "")

    abertura = (tpl.get("abertura") or labels["default_opening"]).format(
        cargo=cargo, empresa=empresa
    )
    fechamento = tpl.get("fechamento") or ""
    connector = tpl.get("conector_destaques")
    if connector is None:
        connector = labels["summary_connector"]
    meio = f"{sector_note}{connector}{selected}. " if selected else sector_note
    return f"{abertura}{meio}{fechamento}".strip()


def build_skills(vaga: dict, tags: list[str], cv_cfg: dict) -> str:
    tag_rules = cv_cfg.get("tags_personalizacao", {})
    frente_cfg = _find_frente_cfg(cv_cfg, vaga.get("Frente", ""))
    max_skills = int(cv_cfg.get("resumo_template", {}).get("max_skills") or 7)

    items: list[str] = []
    for t in tags:
        sk = (tag_rules.get(t, {}).get("skill") or "").strip()
        if sk and sk not in items:
            items.append(sk)

    for extra in frente_cfg.get("skills_extras_frente") or []:
        if extra and extra not in items:
            items.append(extra)

    existing_lower = " | ".join(items).lower()
    for d in cv_cfg.get("skills_padrao", []):
        key = d.split("(")[0].strip().lower()
        if key not in existing_lower:
            items.append(d)
            existing_lower = " | ".join(items).lower()

    return " • ".join(items[:max_skills])


def build_experiences(vaga: dict, tags: list[str], cv_cfg: dict) -> list[dict]:
    frente = vaga.get("Frente", "")
    tag_set = set(tags)
    built: list[dict] = []

    for exp in cv_cfg.get("experiencias", []):
        role_map = exp.get("cargo_por_frente") or {}
        role = role_map.get(frente) or exp.get("cargo_padrao") or ""
        max_bullets = int(exp.get("max_bullets") or 3)
        raw_bullets = exp.get("bullets") or []

        def _score(b: dict) -> tuple[int, int]:
            b_tags = set(b.get("tags") or [])
            b_frentes = set(b.get("frentes") or [])
            tag_hits = len(b_tags & tag_set)
            frente_hit = 1 if frente in b_frentes else 0
            score = tag_hits * 3 + frente_hit * 2
            prio = int(b.get("prioridade") or 99)
            return (-score, prio)

        ordered = sorted(raw_bullets, key=_score)
        bullets = [b["texto"] for b in ordered[:max_bullets] if b.get("texto")]
        built.append(
            {
                "company": exp.get("empresa", ""),
                "period": exp.get("periodo", ""),
                "role": role,
                "bullets": bullets,
            }
        )
    return built


def generate_for_job(
    job_id: str,
    vaga: dict,
    cv_cfg: dict,
    page=None,
    chrome_bin: str | None = None,
    out_dir: Path | None = None,
) -> tuple[str, str]:
    tags = detect_tags(vaga, cv_cfg)
    subtitle = build_subtitle(vaga, tags, cv_cfg)
    summary = build_summary(vaga, tags, cv_cfg)
    skills = build_skills(vaga, tags, cv_cfg)
    experiences = build_experiences(vaga, tags, cv_cfg)

    prefixo = common.slugify(cv_cfg.get("candidato", {}).get("prefixo_arquivo") or "Candidato", max_len=20)
    empresa_slug = common.slugify(vaga.get("Nome da Empresa") or "Empresa")
    target_dir = out_dir or common.PERSONALIZADOS_DIR
    pdf_path = target_dir / f"CV_{prefixo}_{empresa_slug}_{job_id}.pdf"

    generate_cvs.render_one_page_pdf(
        cv_cfg,
        subtitle,
        summary,
        skills,
        experiences,
        pdf_path,
        page=page,
        chrome_bin=chrome_bin,
    )
    return job_id, str(pdf_path)


def main() -> None:
    parser = argparse.ArgumentParser(description="Gerar PDFs personalizados por vaga")
    parser.add_argument("--config", default=None, help="Caminho opcional para curriculo_base.json")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--all", action="store_true", help="Regerar para todas as vagas")
    group.add_argument("--missing", action="store_true", help="Gerar apenas para vagas sem PDF personalizado")
    group.add_argument("--job-id", default=None, help="Gerar apenas para um job_id específico")
    args = parser.parse_args()

    cv_cfg = common.load_curriculo_base(Path(args.config) if args.config else None)
    perfil = common.load_perfil(required=False)
    out_dir = common.resolve_profile_file(perfil, "personalizados_dir", common.PERSONALIZADOS_DIR)
    out_dir.mkdir(parents=True, exist_ok=True)
    data = tracker.load_historico()
    vagas = data.get("vagas", {})

    targets: list[tuple[str, dict]] = []
    if args.job_id:
        if args.job_id not in vagas:
            raise KeyError(f"job_id '{args.job_id}' não encontrado em {common.HISTORICO_PATH}")
        targets.append((args.job_id, vagas[args.job_id]))
    else:
        for job_id, vaga in vagas.items():
            current = (vaga.get("Currículo Personalizado (PDF)") or "").strip()
            needs = args.all or not current or not common.resolve_path(current).exists()
            if needs:
                targets.append((job_id, vaga))

    if not targets:
        print("Nenhuma vaga pendente de PDF personalizado.")
        return

    print(f"Gerando {len(targets)} PDF(s) personalizado(s) em {out_dir}...")
    results: dict[str, str] = {}
    failed: dict[str, str] = {}
    chrome_bin = common.find_chrome_bin()

    try:
        from playwright.sync_api import sync_playwright  # type: ignore
    except ImportError:
        sync_playwright = None  # type: ignore

    if sync_playwright is not None:
        with sync_playwright() as pw:
            browser = (
                pw.chromium.launch(headless=True, executable_path=chrome_bin)
                if chrome_bin
                else pw.chromium.launch(headless=True)
            )
            try:
                page = browser.new_page()
                for jid, v in targets:
                    try:
                        if out_dir != common.PERSONALIZADOS_DIR:
                            _, pdf_str = generate_for_job(jid, v, cv_cfg, page=page, chrome_bin=chrome_bin, out_dir=out_dir)
                        else:
                            _, pdf_str = generate_for_job(jid, v, cv_cfg, page=page, chrome_bin=chrome_bin)
                        results[jid] = pdf_str
                    except Exception as exc:
                        failed[jid] = str(exc)
            finally:
                browser.close()
    else:
        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = {
                (
                    pool.submit(generate_for_job, jid, v, cv_cfg, None, chrome_bin, out_dir)
                    if out_dir != common.PERSONALIZADOS_DIR
                    else pool.submit(generate_for_job, jid, v, cv_cfg, None, chrome_bin)
                ): jid
                for jid, v in targets
            }
            for fut in as_completed(futures):
                jid = futures[fut]
                try:
                    _, pdf_str = fut.result()
                    results[jid] = pdf_str
                except Exception as exc:
                    failed[jid] = str(exc)

    if results:
        for jid, pdf_str in results.items():
            vagas[jid]["Currículo Personalizado (PDF)"] = pdf_str
        tracker.save_historico(data)
        tracker.export_tables(data)

    print(f"Sucesso: {len(results)}/{len(targets)} PDF(s) gerado(s) (1 página ATS cada) e planilhas atualizadas.")
    if failed:
        print(f"Falha em {len(failed)} vaga(s):", file=sys.stderr)
        for jid, err in failed.items():
            print(f"  - {jid}: {err}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
