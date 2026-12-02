#!/usr/bin/env python3
"""Gera os currículos mestres ATS (MD, DOCX e PDF de 1 página) a partir de config/curriculo_base.json."""

from __future__ import annotations

import argparse
import html
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

try:
    from pypdf import PdfReader
except ImportError:  # pragma: no cover - necessário apenas para validar PDFs
    PdfReader = None  # type: ignore[misc,assignment]

try:
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Inches, Pt, RGBColor
except ImportError:  # pragma: no cover - necessário apenas ao gerar .docx
    Document = None  # type: ignore[assignment]
    WD_ALIGN_PARAGRAPH = None  # type: ignore[misc,assignment]
    OxmlElement = None  # type: ignore[assignment]
    qn = None  # type: ignore[assignment]
    Inches = Pt = RGBColor = None  # type: ignore[misc,assignment]

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import common  # noqa: E402


SCALE_A4_BOX_PX = (
    (695, 1050),  # scale 0: margins 10/13/9/13 mm @ 96dpi
    (707, 1062),  # scale 1: margins 8.5/11.5/7.5/11.5 mm @ 96dpi
    (714, 1069),  # scale 2: margins 7.5/10.5/6.5/10.5 mm @ 96dpi
)


CV_I18N_LABELS: dict[str, dict[str, str]] = {
    "pt": {
        "summary": "Resumo Profissional",
        "experience": "Experiência Profissional",
        "education": "Formação Acadêmica",
        "skills": "Conhecimentos e Ferramentas",
        "languages_courses": "Idiomas e Cursos",
        "summary_connector": "reunindo ",
        "default_role": "Profissional",
        "default_company": "organização",
        "default_opening": "Profissional direcionado(a) à posição de {cargo} ({empresa}). ",
    },
    "en": {
        "summary": "Professional Summary",
        "experience": "Professional Experience",
        "education": "Education",
        "skills": "Skills & Tools",
        "languages_courses": "Languages & Certifications",
        "summary_connector": "bringing ",
        "default_role": "Professional",
        "default_company": "organization",
        "default_opening": "Professional targeting the {cargo} role at {empresa}. ",
    },
    "es": {
        "summary": "Resumen Profesional",
        "experience": "Experiencia Profesional",
        "education": "Formación Académica",
        "skills": "Conocimientos y Herramientas",
        "languages_courses": "Idiomas y Cursos",
        "summary_connector": "reuniendo ",
        "default_role": "Profesional",
        "default_company": "organización",
        "default_opening": "Profesional orientado(a) a la posición de {cargo} ({empresa}). ",
    },
}


def get_cv_labels(cfg: dict) -> dict[str, str]:
    """Resolve rótulos de seção e conectores por candidato.idioma_html com override opcional."""
    raw_lang = str(cfg.get("candidato", {}).get("idioma_html") or "pt-BR").strip().lower()
    lang_prefix = raw_lang.split("-")[0]
    base = dict(CV_I18N_LABELS.get(lang_prefix, CV_I18N_LABELS["pt"]))
    custom = cfg.get("rotulos_secoes") or {}
    if isinstance(custom, dict):
        for k, v in custom.items():
            if k in base and str(v or "").strip():
                base[k] = str(v)
    return base


def _sanitize_hex_color(raw: str | None) -> str:
    s = str(raw or "").strip()
    if re.fullmatch(r"#[0-9a-fA-F]{6}", s):
        return s
    return "#164e78"


def _hex_to_rgb_tuple(hex_color: str) -> tuple[int, int, int]:
    h = _sanitize_hex_color(hex_color).lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _select_experiences_for_frente(cfg: dict, frente: str) -> list[dict]:
    """Seleciona cargo e bullets mais relevantes de cada experiência para uma frente."""
    selected: list[dict] = []
    for exp in cfg.get("experiencias", []):
        role_map = exp.get("cargo_por_frente") or {}
        role = role_map.get(frente) or exp.get("cargo_padrao") or ""
        max_bullets = int(exp.get("max_bullets") or 3)
        raw_bullets = exp.get("bullets") or []

        def _score(b: dict) -> tuple[int, int]:
            frentes = b.get("frentes") or []
            frente_hit = 1 if frente in frentes else 0
            prio = int(b.get("prioridade") or 99)
            return (-frente_hit, prio)

        ordered = sorted(raw_bullets, key=_score)
        chosen = [b["texto"] for b in ordered[:max_bullets] if b.get("texto")]
        selected.append(
            {
                "company": exp.get("empresa", ""),
                "period": exp.get("periodo", ""),
                "role": role,
                "bullets": chosen,
            }
        )
    return selected


def render_markdown(cfg: dict, cv: dict, experiences: list[dict]) -> str:
    cand = cfg["candidato"]
    name = cand["nome_completo"]
    contact_line = cand["linha_contato"]
    education = cfg.get("formacao", [])
    idiomas_cursos = cfg.get("idiomas_cursos", [])
    labels = get_cv_labels(cfg)

    lines = [
        f"# {name}",
        f"**{cv['subtitulo']}**",
        contact_line,
        "",
        f"## {labels['summary'].upper()}",
        cv["resumo"],
        "",
        f"## {labels['experience'].upper()}",
    ]
    for exp in experiences:
        lines.append(f"### {exp['company']} | {exp['period']}")
        lines.append(f"**{exp['role']}**")
        for b in exp["bullets"]:
            lines.append(f"- {b}")
        lines.append("")
    lines.append(f"## {labels['education'].upper()}")
    for ed in education:
        lines.append(f"- {ed}")
    lines.append("")
    lines.append(f"## {labels['skills'].upper()}")
    lines.append(cv["skills"])
    lines.append("")
    lines.append(f"## {labels['languages_courses'].upper()}")
    for ic in idiomas_cursos:
        lines.append(f"- {ic}")
    lines.append("")
    return "\n".join(lines)


def _set_paragraph_bottom_border(paragraph, color_hex: str = "164E78", sz: str = "6") -> None:
    p_pr = paragraph._p.get_or_add_pPr()
    p_bdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), sz)
    bottom.set(qn("w:space"), "2")
    bottom.set(qn("w:color"), color_hex.lstrip("#"))
    p_bdr.append(bottom)
    p_pr.append(p_bdr)


def _add_section_heading(doc: Any, title: str, accent: Any, border_hex: str) -> None:
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(6)
    p.paragraph_format.space_after = Pt(2)
    p.paragraph_format.keep_with_next = True
    run = p.add_run(title)
    run.bold = True
    run.font.name = "Calibri"
    run.font.size = Pt(10)
    run.font.color.rgb = accent
    _set_paragraph_bottom_border(p, border_hex, "4")


def render_docx(cfg: dict, cv: dict, experiences: list[dict], path: Path) -> None:
    if Document is None:
        raise ImportError("Dependência 'python-docx' não instalada. Execute com `uv run --with python-docx ...`.")
    cand = cfg["candidato"]
    name = cand["nome_completo"]
    contact_line = cand["linha_contato"]
    education = cfg.get("formacao", [])
    idiomas_cursos = cfg.get("idiomas_cursos", [])
    accent_hex = (cand.get("cor_destaque_hex") or "#164e78").lstrip("#")
    r, g, b = _hex_to_rgb_tuple(accent_hex)

    doc = Document()
    for section in doc.sections:
        section.page_width = Inches(8.27)   # A4
        section.page_height = Inches(11.69)
        section.top_margin = Inches(0.45)
        section.bottom_margin = Inches(0.42)
        section.left_margin = Inches(0.55)
        section.right_margin = Inches(0.55)

    accent = RGBColor(r, g, b)
    dark = RGBColor(0x1F, 0x29, 0x37)
    muted = RGBColor(0x4B, 0x55, 0x63)

    p_name = doc.add_paragraph()
    p_name.paragraph_format.space_before = Pt(0)
    p_name.paragraph_format.space_after = Pt(1)
    r_name = p_name.add_run(name)
    r_name.bold = True
    r_name.font.name = "Calibri"
    r_name.font.size = Pt(16)
    r_name.font.color.rgb = accent

    p_sub = doc.add_paragraph()
    p_sub.paragraph_format.space_before = Pt(0)
    p_sub.paragraph_format.space_after = Pt(2)
    r_sub = p_sub.add_run(cv["subtitulo"])
    r_sub.bold = True
    r_sub.font.name = "Calibri"
    r_sub.font.size = Pt(9.5)
    r_sub.font.color.rgb = dark

    p_contact = doc.add_paragraph()
    p_contact.paragraph_format.space_before = Pt(0)
    p_contact.paragraph_format.space_after = Pt(4)
    r_c = p_contact.add_run(contact_line)
    r_c.font.name = "Calibri"
    r_c.font.size = Pt(8.8)
    r_c.font.color.rgb = muted
    _set_paragraph_bottom_border(p_contact, accent_hex, "8")

    labels = get_cv_labels(cfg)
    _add_section_heading(doc, labels["summary"].upper(), accent, accent_hex)
    p_sum = doc.add_paragraph()
    p_sum.paragraph_format.space_before = Pt(1)
    p_sum.paragraph_format.space_after = Pt(3)
    p_sum.paragraph_format.line_spacing = 1.12
    r_sum = p_sum.add_run(cv["resumo"])
    r_sum.font.name = "Calibri"
    r_sum.font.size = Pt(9.2)
    r_sum.font.color.rgb = dark

    _add_section_heading(doc, labels["experience"].upper(), accent, accent_hex)
    for exp in experiences:
        p_comp = doc.add_paragraph()
        p_comp.paragraph_format.space_before = Pt(4)
        p_comp.paragraph_format.space_after = Pt(0)
        p_comp.paragraph_format.keep_with_next = True
        r_comp = p_comp.add_run(f"{exp['company']}  |  {exp['period']}")
        r_comp.bold = True
        r_comp.font.name = "Calibri"
        r_comp.font.size = Pt(9.5)
        r_comp.font.color.rgb = dark

        p_role = doc.add_paragraph()
        p_role.paragraph_format.space_before = Pt(0)
        p_role.paragraph_format.space_after = Pt(1)
        p_role.paragraph_format.keep_with_next = True
        r_role = p_role.add_run(exp["role"])
        r_role.bold = True
        r_role.italic = True
        r_role.font.name = "Calibri"
        r_role.font.size = Pt(9.0)
        r_role.font.color.rgb = accent

        for bullet in exp["bullets"]:
            p_b = doc.add_paragraph()
            p_b.paragraph_format.left_indent = Inches(0.16)
            p_b.paragraph_format.first_line_indent = Inches(-0.10)
            p_b.paragraph_format.space_before = Pt(0)
            p_b.paragraph_format.space_after = Pt(1.5)
            p_b.paragraph_format.line_spacing = 1.10
            r_b = p_b.add_run(f"• {bullet}")
            r_b.font.name = "Calibri"
            r_b.font.size = Pt(8.9)
            r_b.font.color.rgb = dark

    _add_section_heading(doc, labels["education"].upper(), accent, accent_hex)
    for ed in education:
        p_ed = doc.add_paragraph()
        p_ed.paragraph_format.space_before = Pt(0)
        p_ed.paragraph_format.space_after = Pt(1)
        r_ed = p_ed.add_run(ed)
        r_ed.font.name = "Calibri"
        r_ed.font.size = Pt(9.0)
        r_ed.font.color.rgb = dark

    _add_section_heading(doc, labels["skills"].upper(), accent, accent_hex)
    p_sk = doc.add_paragraph()
    p_sk.paragraph_format.space_before = Pt(1)
    p_sk.paragraph_format.space_after = Pt(2)
    p_sk.paragraph_format.line_spacing = 1.12
    r_sk = p_sk.add_run(cv["skills"])
    r_sk.font.name = "Calibri"
    r_sk.font.size = Pt(9.0)
    r_sk.font.color.rgb = dark

    _add_section_heading(doc, labels["languages_courses"].upper(), accent, accent_hex)
    for ic in idiomas_cursos:
        p_ic = doc.add_paragraph()
        p_ic.paragraph_format.space_before = Pt(0)
        p_ic.paragraph_format.space_after = Pt(1)
        r_ic = p_ic.add_run(f"• {ic}")
        r_ic.font.name = "Calibri"
        r_ic.font.size = Pt(8.8)
        r_ic.font.color.rgb = dark

    p_footer = doc.add_paragraph()
    p_footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_footer.paragraph_format.space_before = Pt(4)
    r_f = p_footer.add_run(name)
    r_f.font.name = "Calibri"
    r_f.font.size = Pt(7.5)
    r_f.font.color.rgb = muted

    doc.save(str(path))


def render_html(cfg: dict, subtitle: str, summary: str, skills: str, experiences: list[dict], scale: int = 0) -> str:
    """Renderiza HTML ATS responsivo à escala (0, 1, 2) para caber em exatamente 1 página A4."""
    cand = cfg["candidato"]
    name = cand["nome_completo"]
    contact_line = cand["linha_contato"]
    accent = _sanitize_hex_color(cand.get("cor_destaque_hex"))
    lang = cand.get("idioma_html") or "pt-BR"
    labels = get_cv_labels(cfg)
    education = cfg.get("formacao", [])
    idiomas_cursos = cfg.get("idiomas_cursos", [])

    margins = ["10mm 13mm 9mm 13mm", "8.5mm 11.5mm 7.5mm 11.5mm", "7.5mm 10.5mm 6.5mm 10.5mm"][scale]
    font_pt = [9.1, 8.7, 8.3][scale]
    line_h = [1.30, 1.24, 1.18][scale]

    exp_blocks = []
    for exp in experiences:
        bullets_html = "\n".join(f"<li>{html.escape(b)}</li>" for b in exp["bullets"])
        exp_blocks.append(
            f"""
            <div class="exp-item">
              <div class="exp-header">{html.escape(exp['company'])} <span>| {html.escape(exp['period'])}</span></div>
              <div class="exp-role">{html.escape(exp['role'])}</div>
              <ul>{bullets_html}</ul>
            </div>
            """
        )

    edu_html = "\n".join(f"<div class='edu-line'>{html.escape(ed)}</div>" for ed in education)
    cursos_html = "\n".join(f"<div class='curso-line'>• {html.escape(ic)}</div>" for ic in idiomas_cursos)

    return f"""<!DOCTYPE html>
<html lang="{html.escape(lang)}">
<head>
<meta charset="utf-8">
<title>{html.escape(name)} - {html.escape(subtitle)}</title>
<style>
  @page {{
    size: A4;
    margin: {margins};
  }}
  * {{
    box-sizing: border-box;
  }}
  body {{
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
    color: #1f2937;
    margin: 0;
    padding: 0;
    font-size: {font_pt}pt;
    line-height: {line_h};
  }}
  h1 {{
    margin: 0 0 2px 0;
    font-size: 16pt;
    letter-spacing: 0.4px;
    color: {html.escape(accent)};
    font-weight: 700;
  }}
  .subtitle {{
    font-size: {max(font_pt - 0.1, 8.1)}pt;
    font-weight: 700;
    color: #111827;
    margin-bottom: 3px;
  }}
  .contact {{
    font-size: 8.4pt;
    color: #4b5563;
    padding-bottom: 5px;
    border-bottom: 1.5px solid {html.escape(accent)};
    margin-bottom: 7px;
  }}
  h2 {{
    font-size: 9.2pt;
    color: {html.escape(accent)};
    text-transform: uppercase;
    letter-spacing: 0.5px;
    margin: 7px 0 3px 0;
    padding-bottom: 2px;
    border-bottom: 1px solid #cbd5e1;
  }}
  .summary {{
    margin: 0 0 4px 0;
  }}
  .exp-item {{
    margin-bottom: 5px;
  }}
  .exp-header {{
    font-weight: 700;
    font-size: {font_pt}pt;
    color: #111827;
  }}
  .exp-header span {{
    font-weight: 500;
    color: #374151;
  }}
  .exp-role {{
    font-weight: 600;
    font-size: {max(font_pt - 0.3, 8.0)}pt;
    color: {html.escape(accent)};
    margin-bottom: 2px;
  }}
  ul {{
    margin: 0;
    padding-left: 14px;
  }}
  li {{
    margin-bottom: 1.5px;
  }}
  .edu-line, .curso-line {{
    margin-bottom: 1.5px;
    font-size: {max(font_pt - 0.3, 8.0)}pt;
  }}
  .skills {{
    font-size: {max(font_pt - 0.2, 8.1)}pt;
    margin-bottom: 2px;
  }}
  .footer {{
    margin-top: 6px;
    text-align: center;
    font-size: 7.4pt;
    color: #9ca3af;
    letter-spacing: 0.6px;
  }}
</style>
</head>
<body>
  <h1>{html.escape(name)}</h1>
  <div class="subtitle">{html.escape(subtitle)}</div>
  <div class="contact">{html.escape(contact_line)}</div>

  <h2>{html.escape(labels['summary'])}</h2>
  <p class="summary">{html.escape(summary)}</p>

  <h2>{html.escape(labels['experience'])}</h2>
  {"".join(exp_blocks)}

  <h2>{html.escape(labels['education'])}</h2>
  {edu_html}

  <h2>{html.escape(labels['skills'])}</h2>
  <div class="skills">{html.escape(skills)}</div>

  <h2>{html.escape(labels['languages_courses'])}</h2>
  {cursos_html}

  <div class="footer">{html.escape(name)}</div>
</body>
</html>
"""


def verify_pdf(pdf_path: Path, cfg: dict) -> bool:
    """Confirma que o PDF possui 1 página e inclui todos os termos obrigatórios configurados."""
    if PdfReader is None:
        raise RuntimeError("pypdf não está instalado. Execute com: uv run --with pypdf ...")
    reader = PdfReader(str(pdf_path))
    if len(reader.pages) != 1:
        return False
    text = reader.pages[0].extract_text() or ""
    norm_pdf_text = re.sub(r"\s+", " ", text).strip().lower()
    required = cfg.get("verificacao_pdf", {}).get("termos_obrigatorios") or [cfg["candidato"]["nome_completo"]]
    missing = [
        tok
        for tok in required
        if re.sub(r"\s+", " ", str(tok)).strip().lower() not in norm_pdf_text
    ]
    if missing:
        raise AssertionError(f"{pdf_path.name} sem termos obrigatórios: {missing}")
    return True


def _render_pdf_via_chrome(html_str: str, pdf_path: Path, chrome_bin: str) -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_dir = Path(tmpdir)
        html_file = tmp_dir / "cv.html"
        profile_dir = tmp_dir / "chrome_profile"
        html_file.write_text(html_str, encoding="utf-8")
        cmd = [
            chrome_bin,
            "--headless=new",
            "--disable-gpu",
            "--no-pdf-header-footer",
            f"--user-data-dir={profile_dir}",
            f"--print-to-pdf={pdf_path}",
            html_file.as_uri(),
        ]
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=60)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"Chrome excedeu timeout (60s) para {pdf_path.name}") from exc
        if res.returncode != 0 or not pdf_path.exists():
            raise RuntimeError(f"Chrome falhou para {pdf_path.name}: {res.stderr}")


def render_one_page_pdf(
    cfg: dict,
    subtitle: str,
    summary: str,
    skills: str,
    experiences: list[dict],
    pdf_path: Path,
    page=None,
    chrome_bin: str | None = None,
) -> None:
    """Renderiza PDF de exatamente 1 página tentando escalas 0, 1 e 2."""
    if page is not None:
        try:
            page.emulate_media(media="print")
        except AttributeError:
            pass

    for scale in (0, 1, 2):
        html_str = render_html(cfg, subtitle, summary, skills, experiences, scale=scale)
        if page is not None:
            w_px, h_px = SCALE_A4_BOX_PX[scale]
            try:
                page.set_viewport_size({"width": w_px, "height": h_px})
            except AttributeError:
                pass
            page.set_content(html_str, wait_until="load")
            if scale < 2:
                try:
                    scroll_h = page.evaluate("() => Math.ceil(document.documentElement.scrollHeight)")
                except AttributeError:
                    scroll_h = None
                if isinstance(scroll_h, (int, float)) and scroll_h > (h_px + 8):
                    continue
            page.pdf(path=str(pdf_path), prefer_css_page_size=True, print_background=True)
        elif chrome_bin:
            _render_pdf_via_chrome(html_str, pdf_path, chrome_bin)
        else:
            raise RuntimeError("Nenhum renderizador PDF disponível (Playwright ou Chrome headless).")

        if verify_pdf(pdf_path, cfg):
            return

    raise AssertionError(f"{pdf_path.name} excedeu 1 página mesmo após ajuste de escala.")


async def render_one_page_pdf_async(
    cfg: dict,
    subtitle: str,
    summary: str,
    skills: str,
    experiences: list[dict],
    pdf_path: Path,
    *,
    page: Any,
) -> None:
    """Versão assíncrona de render_one_page_pdf para paralelização controlada em lote."""
    try:
        await page.emulate_media(media="print")
    except AttributeError:
        pass

    for scale in (0, 1, 2):
        html_str = render_html(cfg, subtitle, summary, skills, experiences, scale=scale)
        w_px, h_px = SCALE_A4_BOX_PX[scale]
        try:
            await page.set_viewport_size({"width": w_px, "height": h_px})
        except AttributeError:
            pass
        await page.set_content(html_str, wait_until="load")
        if scale < 2:
            try:
                scroll_h = await page.evaluate("() => Math.ceil(document.documentElement.scrollHeight)")
            except AttributeError:
                scroll_h = None
            if isinstance(scroll_h, (int, float)) and scroll_h > (h_px + 8):
                continue
        await page.pdf(path=str(pdf_path), prefer_css_page_size=True, print_background=True)

        if verify_pdf(pdf_path, cfg):
            return

    raise AssertionError(f"{pdf_path.name} excedeu 1 página mesmo após ajuste de escala.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Gera currículos mestres (MD, DOCX e PDF de 1 página).")
    parser.add_argument("--config", default=None, help="Caminho opcional para curriculo_base.json")
    args = parser.parse_args()

    cfg = common.load_curriculo_base(Path(args.config) if args.config else None)
    common.CURRICULOS_DIR.mkdir(parents=True, exist_ok=True)
    common.PERSONALIZADOS_DIR.mkdir(parents=True, exist_ok=True)

    chrome_bin = common.find_chrome_bin()
    try:
        from playwright.sync_api import sync_playwright  # type: ignore
    except ImportError:
        sync_playwright = None  # type: ignore

    cvs = cfg.get("curriculos_mestres", [])
    if not cvs:
        raise ValueError("Nenhum item definido em 'curriculos_mestres' no curriculo_base.json.")

    if sync_playwright is not None:
        with sync_playwright() as pw:
            browser = (
                pw.chromium.launch(headless=True, executable_path=chrome_bin)
                if chrome_bin
                else pw.chromium.launch(headless=True)
            )
            try:
                page = browser.new_page()
                for cv in cvs:
                    exps = _select_experiences_for_frente(cfg, cv["frente"])
                    slug = cv["slug"]
                    (common.CURRICULOS_DIR / f"{slug}.md").write_text(
                        render_markdown(cfg, cv, exps), encoding="utf-8"
                    )
                    render_docx(cfg, cv, exps, common.CURRICULOS_DIR / f"{slug}.docx")
                    pdf_path = common.CURRICULOS_DIR / f"{slug}.pdf"
                    render_one_page_pdf(
                        cfg, cv["subtitulo"], cv["resumo"], cv["skills"], exps, pdf_path, page=page
                    )
                    print(f"OK: {pdf_path.name} -> 1 página ATS")
            finally:
                browser.close()
    else:
        for cv in cvs:
            exps = _select_experiences_for_frente(cfg, cv["frente"])
            slug = cv["slug"]
            (common.CURRICULOS_DIR / f"{slug}.md").write_text(
                render_markdown(cfg, cv, exps), encoding="utf-8"
            )
            render_docx(cfg, cv, exps, common.CURRICULOS_DIR / f"{slug}.docx")
            pdf_path = common.CURRICULOS_DIR / f"{slug}.pdf"
            render_one_page_pdf(
                cfg, cv["subtitulo"], cv["resumo"], cv["skills"], exps, pdf_path, chrome_bin=chrome_bin
            )
            print(f"OK: {pdf_path.name} -> 1 página ATS")

    print(f"Sucesso: {len(cvs)} currículo(s) mestre(s) (MD, DOCX e PDF) gerado(s) em {common.CURRICULOS_DIR}.")


if __name__ == "__main__":
    main()
