#!/usr/bin/env python3
"""Gera currículos personalizados em PDF (1 página ATS) para cada vaga da planilha."""

from __future__ import annotations

import argparse
import asyncio
import re
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import common  # noqa: E402
import generate_cvs  # noqa: E402
import rules  # noqa: E402
import storage  # noqa: E402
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


def _cv_baseline_norm(cv_cfg: dict) -> str:
    cand = cv_cfg.get("candidato") or {}
    baseline_parts = [
        str(cand.get("nome_completo") or ""),
        str(cand.get("linha_contato") or ""),
        *[str(x) for x in (cv_cfg.get("formacao") or [])],
        *[str(x) for x in (cv_cfg.get("idiomas_cursos") or [])],
        *[str(x) for x in (cv_cfg.get("skills_padrao") or [])],
    ]
    return re.sub(r"\s+", " ", " ".join(baseline_parts)).lower()


def _required_pdf_terms(cv_cfg: dict) -> list[str]:
    return [
        re.sub(r"\s+", " ", str(t)).strip().lower()
        for t in ((cv_cfg.get("verificacao_pdf") or {}).get("termos_obrigatorios") or [])
        if str(t).strip()
    ]


def build_summary(
    vaga: dict,
    tags: list[str],
    cv_cfg: dict,
    *,
    max_destaques_override: int | None = None,
) -> str:
    labels = generate_cvs.get_cv_labels(cv_cfg)
    cargo_raw = (vaga.get("Cargo") or "").strip()
    cargo = _clean_cargo_title(cargo_raw) or cargo_raw or labels["default_role"]
    empresa = (vaga.get("Nome da Empresa") or labels["default_company"]).strip()
    tpl = cv_cfg.get("resumo_template", {})
    tag_rules = cv_cfg.get("tags_personalizacao", {})

    default_max = int(tpl.get("max_destaques") or 4)
    max_destaques = max(1, int(max_destaques_override)) if max_destaques_override is not None else default_max
    highlights: list[str] = []
    for t in tags:
        d = (tag_rules.get(t, {}).get("destaque_resumo") or "").strip()
        if d and d not in highlights:
            highlights.append(d)

    if not highlights:
        frente_cfg = _find_frente_cfg(cv_cfg, vaga.get("Frente", ""))
        highlights = list(frente_cfg.get("destaques_fallback") or [])

    chosen_highlights = highlights[:max_destaques]
    if len(highlights) > max_destaques:
        baseline_norm = _cv_baseline_norm(cv_cfg)
        req_terms = [t for t in _required_pdf_terms(cv_cfg) if t not in baseline_norm]
        chosen_norm = re.sub(r"\s+", " ", " ".join(chosen_highlights)).lower()
        missing_req = [t for t in req_terms if t not in chosen_norm]
        if missing_req:
            protected_idx = {
                idx
                for idx, h in enumerate(chosen_highlights)
                if any(t in re.sub(r"\s+", " ", h).lower() for t in req_terms)
            }
            for extra_h in highlights[max_destaques:]:
                extra_low = re.sub(r"\s+", " ", extra_h).lower()
                matched = [t for t in missing_req if t in extra_low]
                if not matched:
                    continue
                rep_idx = next(
                    (i for i in range(len(chosen_highlights) - 1, -1, -1) if i not in protected_idx),
                    None,
                )
                if rep_idx is None:
                    break
                chosen_highlights[rep_idx] = extra_h
                protected_idx.add(rep_idx)
                missing_req = [t for t in missing_req if t not in matched]
                if not missing_req:
                    break

    selected = "; ".join(chosen_highlights)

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

    selected = items[:max_skills]
    selected_lower = " | ".join(selected).lower()
    req_terms = [
        str(t).strip().lower()
        for t in ((cv_cfg.get("verificacao_pdf") or {}).get("termos_obrigatorios") or [])
        if str(t).strip()
    ]
    missing_req: list[str] = []
    for d in cv_cfg.get("skills_padrao", []):
        d_lower = d.lower()
        if any(term in d_lower and term not in selected_lower for term in req_terms):
            if d not in selected and d not in missing_req:
                missing_req.append(d)
                selected_lower = f"{selected_lower} | {d_lower}"

    if missing_req:
        keep_n = max(0, max_skills - len(missing_req))
        selected = selected[:keep_n] + missing_req

    return " • ".join(selected)


def build_experiences(
    vaga: dict,
    tags: list[str],
    cv_cfg: dict,
    *,
    oldest_exp_bullet_delta: int = 0,
) -> list[dict]:
    frente = vaga.get("Frente", "")
    tag_set = set(tags)
    built: list[dict] = []

    req_terms = _required_pdf_terms(cv_cfg)
    baseline_norm = _cv_baseline_norm(cv_cfg)
    pending_exp_terms = [t for t in req_terms if t not in baseline_norm]

    raw_exps = list(cv_cfg.get("experiencias", []))
    exp_caps = [max(1, int(exp.get("max_bullets") or 3)) for exp in raw_exps]
    remaining_delta = max(0, int(oldest_exp_bullet_delta))
    while remaining_delta > 0 and exp_caps:
        reduced = False
        for idx in range(len(exp_caps) - 1, -1, -1):
            if exp_caps[idx] > 1:
                exp_caps[idx] -= 1
                remaining_delta -= 1
                reduced = True
                break
        if not reduced:
            break

    for exp_idx, exp in enumerate(raw_exps):
        role_map = exp.get("cargo_por_frente") or {}
        role = role_map.get(frente) or exp.get("cargo_padrao") or ""
        max_bullets = exp_caps[exp_idx]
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
        chosen = [b["texto"] for b in ordered[:max_bullets] if b.get("texto")]
        chosen_norm = re.sub(r"\s+", " ", " ".join(chosen)).lower()
        pending_exp_terms = [t for t in pending_exp_terms if t not in chosen_norm]

        if pending_exp_terms and len(ordered) > max_bullets:
            protected_indices: set[int] = set()
            for idx_c, c_txt in enumerate(chosen):
                c_low = re.sub(r"\s+", " ", c_txt).lower()
                if any(t in c_low for t in req_terms):
                    protected_indices.add(idx_c)

            for extra_b in ordered[max_bullets:]:
                extra_txt = str(extra_b.get("texto") or "").strip()
                if not extra_txt:
                    continue
                extra_low = re.sub(r"\s+", " ", extra_txt).lower()
                matched_terms = [t for t in pending_exp_terms if t in extra_low]
                if not matched_terms:
                    continue
                replace_idx = next(
                    (i for i in range(len(chosen) - 1, -1, -1) if i not in protected_indices),
                    None,
                )
                if replace_idx is None:
                    chosen.append(extra_txt)
                    protected_indices.add(len(chosen) - 1)
                else:
                    chosen[replace_idx] = extra_txt
                    protected_indices.add(replace_idx)
                pending_exp_terms = [t for t in pending_exp_terms if t not in matched_terms]
                if not pending_exp_terms:
                    break

        built.append(
            {
                "company": exp.get("empresa", ""),
                "period": exp.get("periodo", ""),
                "role": role,
                "bullets": chosen,
            }
        )
    return built


def _compaction_plans(cv_cfg: dict) -> list[tuple[int | None, int]]:
    """Sequência progressiva segura de compactação antes de falhar por 1 página."""
    default_max = max(1, int((cv_cfg.get("resumo_template") or {}).get("max_destaques") or 4))
    candidates: list[tuple[int | None, int]] = [(None, 0)]
    if default_max > 3:
        candidates.append((3, 0))
    if default_max > 2:
        candidates.append((2, 0))
    candidates.append((min(2, default_max), 1))
    candidates.append((min(2, default_max), 2))

    seen_eff: set[tuple[int, int]] = set()
    plans: list[tuple[int | None, int]] = []
    for max_d, delta in candidates:
        eff = (default_max if max_d is None else max_d, delta)
        if eff in seen_eff:
            continue
        seen_eff.add(eff)
        plans.append((max_d, delta))
    return plans


def _is_page_overflow_error(exc: BaseException) -> bool:
    low = str(exc).lower()
    return "excedeu 1 página" in low or "excedeu 1 pagina" in low


def _prepare_cv_payload(
    job_id: str,
    vaga: dict,
    cv_cfg: dict,
    out_dir: Path | None = None,
    *,
    max_destaques_override: int | None = None,
    oldest_exp_bullet_delta: int = 0,
) -> tuple[str, str, str, list[dict], Path]:
    tags = detect_tags(vaga, cv_cfg)
    subtitle = build_subtitle(vaga, tags, cv_cfg)
    summary = build_summary(vaga, tags, cv_cfg, max_destaques_override=max_destaques_override)
    skills = build_skills(vaga, tags, cv_cfg)
    experiences = build_experiences(vaga, tags, cv_cfg, oldest_exp_bullet_delta=oldest_exp_bullet_delta)

    prefixo = common.slugify(cv_cfg.get("candidato", {}).get("prefixo_arquivo") or "Candidato", max_len=20)
    empresa_slug = common.slugify(vaga.get("Nome da Empresa") or "Empresa")
    target_dir = out_dir or common.PERSONALIZADOS_DIR
    pdf_path = target_dir / f"CV_{prefixo}_{empresa_slug}_{job_id}.pdf"
    return subtitle, summary, skills, experiences, pdf_path


def generate_for_job(
    job_id: str,
    vaga: dict,
    cv_cfg: dict,
    page: Any = None,
    chrome_bin: str | None = None,
    out_dir: Path | None = None,
    *,
    meta_out: dict[str, Any] | None = None,
) -> tuple[str, str]:
    plans = _compaction_plans(cv_cfg)
    last_exc: AssertionError | None = None
    for level_idx, (max_d, bullet_delta) in enumerate(plans):
        subtitle, summary, skills, experiences, pdf_path = _prepare_cv_payload(
            job_id,
            vaga,
            cv_cfg,
            out_dir=out_dir,
            max_destaques_override=max_d,
            oldest_exp_bullet_delta=bullet_delta,
        )
        try:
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
            if meta_out is not None:
                meta_out["compacted"] = level_idx > 0
                meta_out["compaction_level"] = level_idx
            if level_idx > 0:
                print(f"[compactado] {pdf_path.name}: fallback nível {level_idx} ajustado para 1 página ATS.")
            return job_id, str(pdf_path)
        except AssertionError as exc:
            if _is_page_overflow_error(exc) and level_idx + 1 < len(plans):
                last_exc = exc
                continue
            raise
    if last_exc is not None:
        raise last_exc
    raise RuntimeError(f"Falha inesperada ao gerar PDF para {job_id}")


async def _generate_batch_async(
    targets: list[tuple[str, dict]],
    cv_cfg: dict,
    out_dir: Path,
    *,
    chrome_bin: str | None = None,
    workers: int = 3,
    run_id: str | None = None,
    db_path: Path | None = None,
    checkpoint: dict[str, Any] | None = None,
) -> tuple[dict[str, str], dict[str, str]]:
    """Gera lote de PDFs em paralelo usando 1 browser async_playwright e semáforo de abas."""
    from playwright.async_api import async_playwright  # type: ignore

    max_workers = max(1, min(4, int(workers)))
    sem = asyncio.Semaphore(max_workers)
    cp_lock = asyncio.Lock()
    results: dict[str, str] = {}
    failed: dict[str, str] = {}
    cp_state: dict[str, Any] = checkpoint if checkpoint is not None else {"completed": {}}

    async with async_playwright() as pw:
        browser = (
            await pw.chromium.launch(headless=True, executable_path=chrome_bin)
            if chrome_bin
            else await pw.chromium.launch(headless=True)
        )
        try:
            async def _worker(jid: str, vaga: dict) -> None:
                async with sem:
                    page = await browser.new_page()
                    try:
                        plans = _compaction_plans(cv_cfg)
                        pdf_path_final: Path | None = None
                        compacted_level = 0
                        for level_idx, (max_d, bullet_delta) in enumerate(plans):
                            subtitle, summary, skills, experiences, pdf_path = _prepare_cv_payload(
                                jid,
                                vaga,
                                cv_cfg,
                                out_dir=out_dir,
                                max_destaques_override=max_d,
                                oldest_exp_bullet_delta=bullet_delta,
                            )
                            try:
                                await generate_cvs.render_one_page_pdf_async(
                                    cv_cfg,
                                    subtitle,
                                    summary,
                                    skills,
                                    experiences,
                                    pdf_path,
                                    page=page,
                                )
                                pdf_path_final = pdf_path
                                compacted_level = level_idx
                                break
                            except AssertionError as exc:
                                if _is_page_overflow_error(exc) and level_idx + 1 < len(plans):
                                    continue
                                raise
                        assert pdf_path_final is not None
                        pdf_str = str(pdf_path_final)
                        results[jid] = pdf_str
                        if compacted_level > 0:
                            print(f"[compactado] {pdf_path_final.name}: fallback nível {compacted_level} ajustado para 1 página ATS.")
                        async with cp_lock:
                            completed_map = cp_state.setdefault("completed", {})
                            completed_map[jid] = pdf_str
                            if compacted_level > 0:
                                cp_state.setdefault("compacted", {})[jid] = compacted_level
                            if run_id and db_path is not None:
                                storage.update_run_checkpoint(run_id, cp_state, db_path)
                    except Exception as exc:
                        failed[jid] = str(exc)
                    finally:
                        await page.close()

            await asyncio.gather(*(_worker(jid, v) for jid, v in targets))
        finally:
            await browser.close()

    return results, failed


def _resolve_run_db_path(perfil: dict | None, out_dir: Path) -> Path:
    default_pers = common.BASE_DIR / "curriculos" / "personalizados"
    if tracker.HISTORICO_PATH != common.HISTORICO_PATH or common.DB_PATH != (common.BASE_DIR / "planilhas" / "vagas.db"):
        return tracker._effective_db_path(perfil)
    if common.PERSONALIZADOS_DIR != default_pers and common.PROFILE_DIR == common.BASE_DIR:
        return out_dir / "vagas.db"
    return tracker._effective_db_path(perfil)


def main() -> None:
    parser = argparse.ArgumentParser(description="Gerar PDFs personalizados por vaga")
    parser.add_argument("--config", default=None, help="Caminho opcional para curriculo_base.json")
    parser.add_argument("--workers", type=int, default=3, help="Abas paralelas para geração Playwright async (1 a 4)")
    parser.add_argument("--no-export", action="store_true", help="Não regera XLSX/CSV ao final do lote")
    parser.add_argument("--resume", action="store_true", help="Retoma geração interrompida usando checkpoint SQLite")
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
    db_path = _resolve_run_db_path(perfil, out_dir)

    resumed_completed: dict[str, str] = {}
    run_id = ""
    if args.resume:
        prev = storage.get_resumable_run("tailor_cvs", db_path)
        if prev:
            run_id = prev["run_id"]
            raw_comp = (prev.get("checkpoint") or {}).get("completed") or {}
            if isinstance(raw_comp, dict):
                resumed_completed = {str(k): str(v) for k, v in raw_comp.items()}

    targets: list[tuple[str, dict]] = []
    if args.job_id:
        if args.job_id not in vagas:
            raise KeyError(f"job_id '{args.job_id}' não encontrado em {common.HISTORICO_PATH}")
        targets.append((args.job_id, vagas[args.job_id]))
    else:
        for job_id, vaga in vagas.items():
            if args.resume and job_id in resumed_completed and common.resolve_path(resumed_completed[job_id]).exists():
                if not vaga.get("Currículo Personalizado (PDF)"):
                    vaga["Currículo Personalizado (PDF)"] = resumed_completed[job_id]
                continue
            current = (vaga.get("Currículo Personalizado (PDF)") or "").strip()
            needs = args.all or not current or not common.resolve_path(current).exists()
            if needs:
                targets.append((job_id, vaga))

    if not targets:
        print("Nenhuma vaga pendente de PDF personalizado.")
        return

    print(f"Gerando {len(targets)} PDF(s) personalizado(s) em {out_dir}...")
    if not run_id:
        run_id = storage.start_run("tailor_cvs", db_path, checkpoint={"completed": dict(resumed_completed)})

    cp_state: dict[str, Any] = {"completed": dict(resumed_completed)}
    results: dict[str, str] = {}
    failed: dict[str, str] = {}
    chrome_bin = common.find_chrome_bin()

    try:
        from playwright.async_api import async_playwright  # type: ignore  # noqa: F401
        has_async_pw = True
    except ImportError:
        has_async_pw = False

    if has_async_pw:
        results, failed = asyncio.run(
            _generate_batch_async(
                targets,
                cv_cfg,
                out_dir,
                chrome_bin=chrome_bin,
                workers=args.workers,
                run_id=run_id,
                db_path=db_path,
                checkpoint=cp_state,
            )
        )
    else:
        max_workers = max(1, min(4, int(args.workers)))
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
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
                    cp_state["completed"][jid] = pdf_str
                except Exception as exc:
                    failed[jid] = str(exc)

    if results:
        for jid, pdf_str in results.items():
            vagas[jid]["Currículo Personalizado (PDF)"] = pdf_str
        tracker.save_historico(data)
        if not args.no_export:
            tracker.export_tables(data)

    run_status = "ok" if not failed else ("partial" if results else "error")
    storage.finish_run(
        run_id,
        run_status,
        {"targets": len(targets), "generated": len(results), "failed": len(failed), "errors": list(failed.values())[:5]},
        db_path,
        checkpoint=cp_state,
    )

    print(f"Sucesso: {len(results)}/{len(targets)} PDF(s) gerado(s) (1 página ATS cada) e planilhas atualizadas.")
    if failed:
        print(f"Falha em {len(failed)} vaga(s):", file=sys.stderr)
        for jid, err in failed.items():
            print(f"  - {jid}: {err}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
