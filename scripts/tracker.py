#!/usr/bin/env python3
"""Gerenciador da planilha (XLSX e CSV) e histórico de deduplicação de vagas do LinkedIn."""

from __future__ import annotations

import argparse
import base64
import csv
import datetime as dt
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

try:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
except ImportError:
    Workbook = None  # type: ignore[assignment]
    Alignment = Border = Font = PatternFill = Side = get_column_letter = None  # type: ignore[assignment]

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import common  # noqa: E402
import rules  # noqa: E402
import scoring  # noqa: E402
import storage  # noqa: E402

PLANILHAS_DIR = common.PLANILHAS_DIR
XLSX_PATH = PLANILHAS_DIR / "vagas_linkedin.xlsx"
CSV_PATH = PLANILHAS_DIR / "vagas_linkedin.csv"
HISTORICO_PATH = common.HISTORICO_PATH
DB_PATH = common.DB_PATH

POST_APPLY_STAGES: tuple[str, ...] = (
    "Aguardando",
    "Triagem / RH",
    "Entrevista",
    "Teste Técnico",
    "Proposta",
    "Sem Retorno",
    "Recusa Pós-Envio",
)
ADVANCE_STAGES: frozenset[str] = frozenset({"Entrevista", "Teste Técnico", "Proposta"})

COLUMNS = [
    "Concluído",
    "Rejeitado",
    "Data",
    "Frente",
    "Nome da Empresa",
    "Cargo",
    "Localidade / Modelo",
    "Compatibilidade (%)",
    "Tipo de Candidatura",
    "Status",
    "CV Utilizado",
    "Currículo Personalizado (PDF)",
    "Descrição Resumida",
    "Link da Vaga",
    "Link do Site da Empresa",
    "Observações",
    "Motivo da Rejeição",
    "Origem",
    "Estágio",
]

COLUMN_WIDTHS = {
    1: 12,   # Concluído
    2: 12,   # Rejeitado
    3: 12,   # Data
    4: 18,   # Frente
    5: 28,   # Nome da Empresa
    6: 34,   # Cargo
    7: 26,   # Localidade / Modelo
    8: 18,   # Compatibilidade (%)
    9: 34,   # Tipo de Candidatura
    10: 27,  # Status
    11: 36,  # CV Utilizado
    12: 52,  # Currículo Personalizado (PDF)
    13: 54,  # Descrição Resumida
    14: 42,  # Link da Vaga
    15: 36,  # Link do Site da Empresa
    16: 36,  # Observações
    17: 38,  # Motivo da Rejeição
    18: 20,  # Origem
    19: 20,  # Estágio
}

STATUS_FILLS = (
    {
        "Aplicado": PatternFill(start_color="C8E6C9", end_color="C8E6C9", fill_type="solid"),
        "Rejeitado": PatternFill(start_color="FFCDD2", end_color="FFCDD2", fill_type="solid"),
        "Não Aplicado (Externo)": PatternFill(start_color="FFF8E1", end_color="FFF8E1", fill_type="solid"),
        "Pendente - Ação Manual": PatternFill(start_color="FFCC80", end_color="FFCC80", fill_type="solid"),
    }
    if PatternFill is not None
    else {}
)


def parse_date_any(raw: str) -> dt.date | None:
    s = str(raw or "").strip()[:10]
    if not s:
        return None
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return dt.datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def format_date_br(raw: str) -> str:
    d = parse_date_any(raw)
    return d.strftime("%d-%m-%Y") if d else str(raw or "").strip()


def date_sort_key(raw: str) -> str:
    d = parse_date_any(raw)
    return d.isoformat() if d else str(raw or "").strip()


def _strip_accents_lower(text: str) -> str:
    return rules.norm_text(text)


GENERIC_COMPANIES = set(rules.GENERIC_COMPANIES)


def normalize_company_name(empresa: str) -> str:
    """Normaliza nome de empresa removendo acentos e sufixos societários."""
    return rules.normalize_company_name(empresa)


def job_fingerprint(empresa: str, cargo: str) -> str:
    """Gera chave normalizada empresa::cargo para deduplicação cross-portal."""
    return rules.job_fingerprint(empresa, cargo)


def _clean_tracking_url(url: str) -> str:
    s = str(url or "").strip()
    if not s:
        return ""
    try:
        parts = urlsplit(s)
    except ValueError:
        return s
    if not parts.query:
        return s
    filtered = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in ("fbclid", "gclid", "jobboardsource")
    ]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(filtered), ""))


def extract_job_id(url: str, fallback_company: str = "", fallback_title: str = "") -> str:
    url_str = str(url or "").strip()
    if url_str:
        m = re.search(r"/jobs/view/(\d+)", url_str)
        if m:
            return m.group(1)
        m2 = re.search(r"currentJobId=(\d+)", url_str)
        if m2:
            return m2.group(1)

        low = url_str.lower()
        if "gupy.io" in low:
            mg = re.search(r"/jobs/(\d+)", url_str)
            if mg:
                return f"gupy_{mg.group(1)}"
            mg_b64 = re.search(r"/job/([A-Za-z0-9_-]+)", url_str)
            if mg_b64:
                token = mg_b64.group(1)
                padded = token + ("=" * ((4 - len(token) % 4) % 4))
                try:
                    decoded = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8", errors="ignore")
                    payload = json.loads(decoded)
                    gid = payload.get("jobId") or payload.get("id")
                    if gid is not None and str(gid).isdigit():
                        return f"gupy_{gid}"
                except Exception:
                    pass

        if "indeed.com" in low:
            mi = re.search(r"[?&]jk=([a-zA-Z0-9]+)", url_str)
            if mi:
                return f"indeed_{mi.group(1)}"

        if "glassdoor.com" in low:
            mgl = re.search(r"[?&](?:jl|jobListingId)=(\d+)", url_str)
            if mgl:
                return f"glassdoor_{mgl.group(1)}"

        if "pandape." in low:
            mp = re.search(r"/detail/(\d+)", low)
            if mp:
                return f"pandape_{mp.group(1)}"

        if "solides" in low:
            ms = re.search(r"/(?:vacancies|vaga)/(\d+)", low)
            if ms:
                return f"solides_{ms.group(1)}"

        if "linkedin.com" in low:
            m3 = re.search(r"(\d{8,})", url_str)
            if m3:
                return m3.group(1)

    clean_url = _clean_tracking_url(url_str)
    raw = f"{clean_url}|{fallback_company}|{fallback_title}".strip().lower()
    return f"ext_{hashlib.sha1(raw.encode('utf-8')).hexdigest()[:12]}"


def _effective_historico_path(perfil: dict | None = None) -> Path:
    if HISTORICO_PATH != common.HISTORICO_PATH:
        return HISTORICO_PATH
    cfg = perfil if perfil is not None else common.load_perfil(required=False)
    return common.resolve_profile_file(cfg, "historico_json", common.HISTORICO_PATH)


def _effective_db_path(perfil: dict | None = None) -> Path:
    if HISTORICO_PATH != common.HISTORICO_PATH:
        return HISTORICO_PATH.with_name("vagas.db")
    if DB_PATH != common.DB_PATH:
        return DB_PATH
    cfg = perfil if perfil is not None else common.load_perfil(required=False)
    return common.resolve_profile_file(cfg, "db_sqlite", common.DB_PATH)


def _effective_export_paths(perfil: dict | None = None) -> tuple[Path, Path]:
    cfg = perfil if perfil is not None else common.load_perfil(required=False)
    xlsx_p = XLSX_PATH if XLSX_PATH != common.XLSX_PATH else common.resolve_profile_file(cfg, "planilha_xlsx", common.XLSX_PATH)
    csv_p = CSV_PATH if CSV_PATH != common.CSV_PATH else common.resolve_profile_file(cfg, "planilha_csv", common.CSV_PATH)
    return xlsx_p, csv_p


def load_historico(
    *,
    db_path: Path | None = None,
    legacy_json_path: Path | None = None,
) -> dict:
    hist_path = legacy_json_path if legacy_json_path is not None else _effective_historico_path()
    target_db = db_path if db_path is not None else (
        legacy_json_path.with_name("vagas.db") if legacy_json_path is not None else _effective_db_path()
    )
    return storage.load_all_jobs(target_db, legacy_json_path=hist_path)


def sanitize_spreadsheet_text(val: object) -> object:
    """Neutraliza prefixos de fórmula em células de texto para prevenir CSV/Excel Injection."""
    if not isinstance(val, str) or not val:
        return val
    stripped = val.strip()
    if stripped.startswith(("http://", "https://")):
        return val
    first = val[0]
    if first in ("=", "+", "@", "\t", "\r"):
        return f"'{val}"
    if first == "-" and not re.fullmatch(r"-\d+(?:[.,]\d+)?%?", stripped):
        return f"'{val}"
    return val


def save_historico(data: dict, *, db_path: Path | None = None) -> None:
    target_db = db_path if db_path is not None else _effective_db_path()
    storage.save_all_jobs(data, target_db)


def infer_origem(tipo_candidatura: str, link_vaga: str = "", observacoes: str = "") -> str:
    """Identifica o portal/fonte de origem da vaga a partir do tipo, link e observações."""
    tipo = str(tipo_candidatura or "").strip()
    link = str(link_vaga or "").strip().lower()
    obs = str(observacoes or "").strip().lower()
    joined = f"{tipo.lower()} {link} {obs}"

    if "easy apply" in tipo.lower() or "linkedin.com" in link or "via linkedin" in joined:
        return "LinkedIn"
    ats = rules.infer_ats_from_text(joined)
    if ats:
        return ats

    m = re.search(r"extern[oa]\s*\(([^)]+)\)", tipo, flags=re.I)
    if m:
        inner = m.group(1).strip()
        if "." in inner or "site da empresa" in inner.lower():
            return inner
        return inner.title() if inner.islower() else inner
    if tipo.lower() in ("externo", "externa"):
        return "LinkedIn (Externo)"
    return "Site da Empresa" if link else "Não informado"


_SCORE_VALUE_RE = re.compile(r"\[Score\s+(\d+)%[^\]]*\]")


def _extract_compatibilidade(item: dict) -> Any:
    """Extrai o primeiro campo de compatibilidade preenchido aceitando aliases do triage."""
    for key in ("Compatibilidade (%)", "Compatibilidade", "compatibilidade", "score_heuristico"):
        val = item.get(key)
        if val is not None and str(val).strip() != "":
            return val
    return ""


def _parse_compat_score(raw: Any) -> int | None:
    """Converte valor de compatibilidade em inteiro [0, 100], ou None se ausente/inválido."""
    if raw is None or isinstance(raw, bool):
        return None
    s = str(raw).replace("%", "").strip()
    if not s:
        return None
    try:
        val = int(round(float(s)))
    except ValueError:
        return None
    return max(0, min(100, val))


def _extract_obs_score(obs: str) -> int | None:
    """Extrai o score percentual de um bloco explicável '[Score XX% ...]' em Observações."""
    m = _SCORE_VALUE_RE.search(str(obs or ""))
    if not m:
        return None
    return max(0, min(100, int(m.group(1))))


def normalize_row(item: dict) -> tuple[str, dict]:
    link_vaga = (item.get("Link da Vaga") or item.get("link_vaga") or "").strip()
    empresa = (item.get("Nome da Empresa") or item.get("empresa") or "").strip()
    cargo = (item.get("Cargo") or item.get("cargo") or "").strip()
    job_id = str(item.get("job_id") or extract_job_id(link_vaga, empresa, cargo))

    site_empresa = (item.get("Link do Site da Empresa") or item.get("site_empresa") or "").strip()
    if not site_empresa:
        site_empresa = "Não informado"

    status_val = (item.get("Status") or item.get("status") or "").strip()
    concluido_raw = item.get("Concluído") if "Concluído" in item else item.get("concluido")
    rejeitado_raw = item.get("Rejeitado") if "Rejeitado" in item else item.get("rejeitado")
    concluido_val = bool(concluido_raw) if concluido_raw is not None else (status_val == "Aplicado")
    rejeitado_val = bool(rejeitado_raw) if rejeitado_raw is not None else (status_val == "Rejeitado")
    tipo_cand_raw = (item.get("Tipo de Candidatura") or item.get("tipo_candidatura") or "").strip()
    tipo_cand = rules.normalize_tipo_candidatura(tipo_cand_raw, link_vaga) if (tipo_cand_raw or link_vaga) else ""
    obs_val = (item.get("Observações") or item.get("observacoes") or "").strip()
    origem_val = (item.get("Origem") or item.get("origem") or "").strip() or infer_origem(tipo_cand, link_vaga, obs_val)

    row = {
        "job_id": job_id,
        "Concluído": concluido_val,
        "Rejeitado": rejeitado_val,
        "Data": (item.get("Data") or item.get("data") or dt.date.today().isoformat()).strip(),
        "Frente": (item.get("Frente") or item.get("frente") or "").strip(),
        "Nome da Empresa": empresa,
        "Cargo": cargo,
        "Localidade / Modelo": (item.get("Localidade / Modelo") or item.get("localidade") or "").strip(),
        "Compatibilidade (%)": _extract_compatibilidade(item),
        "Tipo de Candidatura": tipo_cand,
        "Status": status_val,
        "CV Utilizado": (item.get("CV Utilizado") or item.get("cv_utilizado") or "").strip(),
        "Currículo Personalizado (PDF)": (
            item.get("Currículo Personalizado (PDF)")
            or item.get("cv_personalizado")
            or item.get("curriculo_personalizado")
            or ""
        ).strip(),
        "Descrição Resumida": (item.get("Descrição Resumida") or item.get("descricao") or "").strip(),
        "Link da Vaga": link_vaga,
        "Link do Site da Empresa": site_empresa,
        "Observações": obs_val,
        "Motivo da Rejeição": (item.get("Motivo da Rejeição") or item.get("motivo_rejeicao") or "").strip(),
        "Origem": origem_val,
        "Estágio": (item.get("Estágio") or item.get("estagio") or "").strip(),
    }
    return job_id, row


def _populate_jobs_sheet(ws, sheet_rows: list[dict], styles: dict, perfil: dict) -> None:
    """Preenche e formata uma aba de vagas."""
    ws.append(COLUMNS)
    for col_idx in range(1, len(COLUMNS) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = styles["header_fill"]
        cell.font = styles["header_font"]
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = styles["thin_border"]
    ws.row_dimensions[1].height = 26

    for row_idx, r in enumerate(sheet_rows, start=2):
        status_val = r.get("Status", "")
        concluido_val = bool(r.get("Concluído")) if "Concluído" in r else (status_val == "Aplicado")
        rejeitado_val = bool(r.get("Rejeitado")) if "Rejeitado" in r else (status_val == "Rejeitado")
        row_data = dict(r)
        row_data["Concluído"] = concluido_val
        row_data["Rejeitado"] = rejeitado_val
        row_data["Data"] = format_date_br(row_data.get("Data", ""))
        row_data["Origem"] = (
            str(row_data.get("Origem") or "").strip()
            or infer_origem(
                str(r.get("Tipo de Candidatura") or ""),
                str(r.get("Link da Vaga") or ""),
                str(r.get("Observações") or ""),
            )
        )
        values = [
            row_data.get(col, "")
            if col in ("Concluído", "Rejeitado")
            else sanitize_spreadsheet_text(row_data.get(col, ""))
            for col in COLUMNS
        ]
        ws.append(values)

        status_fill = STATUS_FILLS.get(status_val)
        for col_idx, col_name in enumerate(COLUMNS, start=1):
            cell = ws.cell(row=row_idx, column=col_idx)
            if col_name == "Status" and status_val == "Aplicado":
                cell.font = styles["applied_status_font"]
            elif col_name == "Status" and status_val == "Rejeitado":
                cell.font = styles["rejected_status_font"]
            elif col_name == "Status" and status_val == "Pendente - Ação Manual":
                cell.font = styles["pending_status_font"]
            else:
                cell.font = styles["body_font"]
            cell.border = styles["thin_border"]
            if status_fill:
                cell.fill = status_fill

            wrap = col_name not in ("Concluído", "Rejeitado", "Data", "Compatibilidade (%)", "Link da Vaga", "Link do Site da Empresa")
            horiz = "center" if col_name in ("Concluído", "Rejeitado", "Data", "Compatibilidade (%)", "Tipo de Candidatura", "Origem") else "left"
            cell.alignment = Alignment(horizontal=horiz, vertical="top", wrap_text=wrap)

            if col_name in ("Link da Vaga", "Link do Site da Empresa"):
                val = str(cell.value or "").strip()
                if val.startswith("http://") or val.startswith("https://"):
                    cell.hyperlink = val
                    cell.font = styles["link_font"]
            elif col_name == "Currículo Personalizado (PDF)":
                val = str(cell.value or "").strip()
                if val.endswith(".pdf"):
                    label, download_url = common.build_pdf_download_url(val, perfil, job=r)
                    cell.value = label
                    if download_url:
                        cell.hyperlink = download_url
                        cell.font = styles["link_font"]

    for col_idx, width in COLUMN_WIDTHS.items():
        ws.column_dimensions[get_column_letter(col_idx)].width = width

    ws.freeze_panes = "A2"
    last_row = max(len(sheet_rows) + 1, 1)
    ws.auto_filter.ref = f"A1:{get_column_letter(len(COLUMNS))}{last_row}"


def export_tables(data: dict) -> None:
    perfil = common.load_perfil(required=False)
    xlsx_path, csv_path = _effective_export_paths(perfil)
    xlsx_path.parent.mkdir(parents=True, exist_ok=True)
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    rows = list(data.get("vagas", {}).values())
    rows.sort(key=lambda r: (date_sort_key(r.get("Data", "")), r.get("Nome da Empresa", "")), reverse=True)

    # CSV com BOM UTF-8 para abertura perfeita no Excel
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS)
        writer.writeheader()
        for r in rows:
            r_out = {col: r.get(col, "") for col in COLUMNS}
            r_out["Concluído"] = bool(r.get("Concluído")) if "Concluído" in r else (r.get("Status") == "Aplicado")
            r_out["Rejeitado"] = bool(r.get("Rejeitado")) if "Rejeitado" in r else (r.get("Status") == "Rejeitado")
            r_out["Data"] = format_date_br(r_out.get("Data", ""))
            r_out["Origem"] = (
                str(r_out.get("Origem") or "").strip()
                or infer_origem(
                    str(r.get("Tipo de Candidatura") or ""),
                    str(r.get("Link da Vaga") or ""),
                    str(r.get("Observações") or ""),
                )
            )
            for col in COLUMNS:
                if col not in ("Concluído", "Rejeitado"):
                    r_out[col] = sanitize_spreadsheet_text(r_out.get(col, ""))
            writer.writerow(r_out)

    pendentes_rows = [r for r in rows if r.get("Status") not in ("Aplicado", "Rejeitado")]
    historico_rows = [r for r in rows if r.get("Status") == "Aplicado"]
    rejeitadas_rows = [r for r in rows if r.get("Status") == "Rejeitado"]

    if Workbook is None:
        raise RuntimeError("openpyxl não está instalado. Execute com: uv run --with openpyxl ...")

    wb = Workbook()
    styles = {
        "header_fill": PatternFill(start_color="164E78", end_color="164E78", fill_type="solid"),
        "header_font": Font(name="Calibri", size=11, bold=True, color="FFFFFF"),
        "body_font": Font(name="Calibri", size=10, color="1F2937"),
        "applied_status_font": Font(name="Calibri", size=10, bold=True, color="1B5E20"),
        "rejected_status_font": Font(name="Calibri", size=10, bold=True, color="B71C1C"),
        "pending_status_font": Font(name="Calibri", size=10, bold=True, color="E65100"),
        "link_font": Font(name="Calibri", size=10, color="1155CC", underline="single"),
        "thin_border": Border(
            left=Side(style="thin", color="D1D5DB"),
            right=Side(style="thin", color="D1D5DB"),
            top=Side(style="thin", color="D1D5DB"),
            bottom=Side(style="thin", color="D1D5DB"),
        ),
    }

    ws_pend = wb.active
    ws_pend.title = "Pendentes e Novas"
    _populate_jobs_sheet(ws_pend, pendentes_rows, styles, perfil)

    ws_hist = wb.create_sheet(title="Histórico (Aplicadas)")
    _populate_jobs_sheet(ws_hist, historico_rows, styles, perfil)

    ws_rej = wb.create_sheet(title="Histórico (Rejeitadas)")
    _populate_jobs_sheet(ws_rej, rejeitadas_rows, styles, perfil)

    legend_items = [
        ("Verde", "Aplicado", "C8E6C9", "Candidatura concluída (via Easy Apply ou marcada na caixa 'Concluído'). Fica registrada na aba 'Histórico (Aplicadas)'."),
        ("Vermelho", "Rejeitado", "FFCDD2", "Vaga recusada/rejeitada pelo candidato (marcada na caixa 'Rejeitado'). Move para 'Histórico (Rejeitadas)' e não reaparece nas próximas buscas."),
        ("Amarelo", "Não Aplicado (Externo)", "FFF8E1", "Portal externo (Gupy, Pandapé, Sólides, Indeed, Glassdoor, etc.). Baixe o PDF na coluna 'Currículo Personalizado (PDF)', conclua no 'Link da Vaga' e marque 'Concluído' (ou 'Rejeitado' se não quiser)."),
        ("Laranja", "Pendente - Ação Manual", "FFCC80", "Easy Apply pausado por pergunta específica (ex.: pretensão salarial ou viagem). Conclua pelo 'Link da Vaga' e marque 'Concluído' (ou 'Rejeitado' se não quiser)."),
    ]

    ws_leg = wb.create_sheet(title="Legenda")
    leg_headers = ["Cor", "Status", "Significado e O Que Fazer"]
    ws_leg.append(leg_headers)
    for col_idx in range(1, 4):
        cell = ws_leg.cell(row=1, column=col_idx)
        cell.fill = styles["header_fill"]
        cell.font = styles["header_font"]
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = styles["thin_border"]
    ws_leg.row_dimensions[1].height = 24
    for r_idx, (cor_nome, status_txt, hex_color, acao) in enumerate(legend_items, start=2):
        fill = PatternFill(start_color=hex_color, end_color=hex_color, fill_type="solid")
        c1 = ws_leg.cell(row=r_idx, column=1, value=cor_nome)
        c2 = ws_leg.cell(row=r_idx, column=2, value=status_txt)
        c3 = ws_leg.cell(row=r_idx, column=3, value=acao)
        for c in (c1, c2, c3):
            c.fill = fill
            c.border = styles["thin_border"]
            c.font = Font(name="Calibri", size=10, bold=(c != c3), color="1F2937")
            c.alignment = Alignment(vertical="center", wrap_text=True)
        ws_leg.row_dimensions[r_idx].height = 38
    ws_leg.column_dimensions["A"].width = 14
    ws_leg.column_dimensions["B"].width = 26
    ws_leg.column_dimensions["C"].width = 92

    wb.save(str(xlsx_path))


def cmd_init() -> None:
    data = load_historico()
    save_historico(data)
    export_tables(data)
    xlsx_path, csv_path = _effective_export_paths()
    print(f"Planilhas inicializadas: {xlsx_path} e {csv_path} ({len(data['vagas'])} vagas).")


def cmd_check_seen(job_id: str, url: str | None) -> None:
    data = load_historico()
    target_id = job_id or (extract_job_id(url or "") if url else "")
    seen = target_id in data["vagas"]
    print(json.dumps({"job_id": target_id, "seen": seen}, ensure_ascii=False))


def _load_optional_cv_and_feedback(perfil: dict | None = None) -> tuple[dict | None, scoring.FeedbackRules]:
    cv_cfg = None
    try:
        cv_cfg = common.load_curriculo_base()
    except FileNotFoundError:
        cv_cfg = None

    fb_path = common.FEEDBACK_PATH
    fb_data: dict = {}
    if fb_path.exists():
        try:
            fb_data = json.loads(fb_path.read_text(encoding="utf-8"))
        except Exception:
            fb_data = {}
    return cv_cfg, scoring.extract_feedback_rules(fb_data, perfil=perfil)


def _apply_auto_score(
    row: dict,
    item: dict,
    perfil: dict,
    cv_cfg: dict | None,
    fb_rules: scoring.FeedbackRules,
) -> None:
    """Calcula compatibilidade usando descrição completa disponível e mescla [Score ...] sem duplicar."""
    score_input = dict(row)
    raw_full_desc = str(item.get("Descrição") or item.get("descricao") or "").strip()
    if len(raw_full_desc) > len(str(row.get("Descrição Resumida") or "")):
        score_input["Descrição Resumida"] = raw_full_desc
    breakdown = scoring.score_job(
        score_input,
        perfil,
        cv_cfg=cv_cfg,
        feedback_rules=fb_rules,
    )
    row["Compatibilidade (%)"] = breakdown.score
    if breakdown.obs_fragment:
        row["Observações"] = scoring.merge_score_observation(str(row.get("Observações") or ""), breakdown.obs_fragment)


def cmd_upsert(
    json_input: str,
    no_export: bool = False,
    auto_score: bool = False,
    force_rescore: bool = False,
) -> None:
    raw = json_input
    if not json_input.lstrip().startswith(("{", "[")):
        p = Path(json_input)
        try:
            if p.exists():
                raw = p.read_text(encoding="utf-8")
        except OSError:
            pass
    payload = json.loads(raw)
    discovered_sites: dict[str, str] = {}
    if isinstance(payload, dict) and isinstance(payload.get("jobs"), list):
        items = payload["jobs"]
        raw_disc = payload.get("discoveredCompanySites")
        if isinstance(raw_disc, dict):
            discovered_sites = {
                normalize_company_name(str(k)) or str(k).strip().lower(): str(v).strip()
                for k, v in raw_disc.items()
            }
    elif isinstance(payload, list):
        items = payload
    else:
        items = [payload]

    perfil = common.load_perfil(required=False)
    cv_cfg, fb_rules = _load_optional_cv_and_feedback(perfil)
    data = load_historico()
    dedup_days = int(perfil.get("filtros_linkedin", {}).get("janela_dedup_dias") or 30)
    active_fps = rules.active_seen_fingerprints(
        data["vagas"],
        window_days=dedup_days,
        parse_date_fn=parse_date_any,
    )

    added, updated, skipped_duplicates = 0, 0, 0
    company_sites_to_cache: dict[str, str] = dict(discovered_sites)
    for item in items:
        job_id, row = normalize_row(item)
        site_emp = str(row.get("Link do Site da Empresa") or "").strip()
        emp_key = normalize_company_name(row.get("Nome da Empresa", ""))
        if emp_key and site_emp.startswith(("http://", "https://")):
            company_sites_to_cache[emp_key] = site_emp

        parsed_comp = _parse_compat_score(row.get("Compatibilidade (%)"))
        obs_str = str(row.get("Observações") or "")
        obs_score = _extract_obs_score(obs_str)
        existing_row = data["vagas"].get(job_id)
        has_precomputed = (parsed_comp is not None) or (obs_score is not None)

        if force_rescore:
            _apply_auto_score(row, item, perfil, cv_cfg, fb_rules)
        elif has_precomputed:
            if parsed_comp is None and obs_score is not None:
                row["Compatibilidade (%)"] = obs_score
        else:
            existing_comp = _parse_compat_score(existing_row.get("Compatibilidade (%)")) if existing_row else None
            if existing_row is not None and existing_comp is not None:
                row["Compatibilidade (%)"] = existing_comp
                if not obs_str and existing_row.get("Observações"):
                    row["Observações"] = existing_row["Observações"]
            elif auto_score or parsed_comp is None:
                _apply_auto_score(row, item, perfil, cv_cfg, fb_rules)

        if job_id in data["vagas"]:
            updated += 1
            if not row["Currículo Personalizado (PDF)"]:
                row["Currículo Personalizado (PDF)"] = data["vagas"][job_id].get("Currículo Personalizado (PDF)", "")
            if not row["Motivo da Rejeição"]:
                row["Motivo da Rejeição"] = data["vagas"][job_id].get("Motivo da Rejeição", "")
            if not row.get("Origem"):
                row["Origem"] = data["vagas"][job_id].get("Origem", "")
            if not row.get("Estágio"):
                row["Estágio"] = data["vagas"][job_id].get("Estágio", "")
            if not row.get("pdf_download_url") and data["vagas"][job_id].get("pdf_download_url"):
                row["pdf_download_url"] = data["vagas"][job_id]["pdf_download_url"]
            if not row.get("pdf_release_tag") and data["vagas"][job_id].get("pdf_release_tag"):
                row["pdf_release_tag"] = data["vagas"][job_id]["pdf_release_tag"]
        else:
            fp = job_fingerprint(row["Nome da Empresa"], row["Cargo"])
            if fp and fp in active_fps:
                skipped_duplicates += 1
                continue
            added += 1
            if fp:
                active_fps.add(fp)
        data["vagas"][job_id] = row

    db_path = _effective_db_path(perfil)
    save_historico(data, db_path=db_path)
    cached_companies = storage.put_company_cache(company_sites_to_cache, db_path)
    if not no_export:
        export_tables(data)
    xlsx_path, csv_path = _effective_export_paths(perfil)
    print(
        json.dumps(
            {
                "added": added,
                "updated": updated,
                "skipped_duplicates": skipped_duplicates,
                "cached_companies": cached_companies,
                "exported": not no_export,
                "total": len(data["vagas"]),
                "db": str(db_path),
                "xlsx": str(xlsx_path),
                "csv": str(csv_path),
            },
            ensure_ascii=False,
        )
    )


def cmd_import_company_cache(json_input: str) -> None:
    raw = json_input
    if not json_input.lstrip().startswith(("{", "[")):
        p = Path(json_input)
        if p.exists():
            raw = p.read_text(encoding="utf-8")
    payload = json.loads(raw)
    raw_map = payload.get("discoveredCompanySites", payload) if isinstance(payload, dict) else {}
    entries = {
        (normalize_company_name(str(k)) or str(k).strip().lower()): str(v).strip()
        for k, v in (raw_map.items() if isinstance(raw_map, dict) else [])
    }
    perfil = common.load_perfil(required=False)
    db_path = _effective_db_path(perfil)
    saved = storage.put_company_cache(entries, db_path)
    print(json.dumps({"cached": saved, "db": str(db_path)}, ensure_ascii=False))


def compute_metrics(
    data: dict,
    *,
    runs: list[dict] | None = None,
    days: int | None = None,
) -> dict:
    """Calcula funil de conversão, top motivos de rejeição e saúde dos conectores."""
    vagas_raw = list((data.get("vagas") or {}).values())
    if days is not None and days > 0:
        cutoff = dt.date.today() - dt.timedelta(days=int(days))
        vagas = [
            v for v in vagas_raw
            if (d := parse_date_any(str(v.get("Data") or ""))) is None or d >= cutoff
        ]
    else:
        vagas = vagas_raw

    total = len(vagas)
    aplicadas = sum(1 for v in vagas if v.get("Status") == "Aplicado")
    rejeitadas = sum(1 for v in vagas if v.get("Status") == "Rejeitado")
    externas = sum(1 for v in vagas if v.get("Status") == "Não Aplicado (Externo)")
    pendentes_manual = sum(1 for v in vagas if v.get("Status") == "Pendente - Ação Manual")
    pendentes = total - aplicadas - rejeitadas

    scores: list[float] = []
    by_origem: dict[str, dict[str, int]] = {}
    by_frente: dict[str, dict[str, int]] = {}
    by_week: dict[str, dict[str, Any]] = {}
    stage_counts: dict[str, int] = {}
    reason_counts: dict[str, int] = {}
    reason_variants: dict[str, dict[str, int]] = {}

    for v in vagas:
        raw_comp = str(v.get("Compatibilidade (%)") or "").replace("%", "").strip()
        if raw_comp.replace(".", "", 1).isdigit():
            scores.append(float(raw_comp))

        st = str(v.get("Status") or "")
        orig = str(v.get("Origem") or "").strip() or infer_origem(
            str(v.get("Tipo de Candidatura") or ""),
            str(v.get("Link da Vaga") or ""),
            str(v.get("Observações") or ""),
        )
        fr = str(v.get("Frente") or "").strip() or "Sem Frente"

        for bucket_map, key in ((by_origem, orig), (by_frente, fr)):
            b = bucket_map.setdefault(key, {"total": 0, "aplicadas": 0, "rejeitadas": 0, "pendentes": 0})
            b["total"] += 1
            if st == "Aplicado":
                b["aplicadas"] += 1
            elif st == "Rejeitado":
                b["rejeitadas"] += 1
            else:
                b["pendentes"] += 1

        d_job = parse_date_any(str(v.get("Data") or ""))
        if d_job is not None:
            week_start = d_job - dt.timedelta(days=d_job.weekday())
            wk_key = week_start.isoformat()
            wb = by_week.setdefault(
                wk_key,
                {
                    "semana": f"Sem {week_start.strftime('%d/%m')}",
                    "inicio": wk_key,
                    "total": 0,
                    "aplicadas": 0,
                    "rejeitadas": 0,
                    "pendentes": 0,
                },
            )
            wb["total"] += 1
            if st == "Aplicado":
                wb["aplicadas"] += 1
            elif st == "Rejeitado":
                wb["rejeitadas"] += 1
            else:
                wb["pendentes"] += 1

        if st == "Aplicado":
            stg = str(v.get("Estágio") or "").strip() or "Aguardando"
            stage_counts[stg] = stage_counts.get(stg, 0) + 1
        elif st == "Rejeitado":
            motivo_raw = re.sub(r"\s+", " ", str(v.get("Motivo da Rejeição") or "")).strip()
            if motivo_raw:
                norm_key = common.ascii_lower(motivo_raw)
                reason_counts[norm_key] = reason_counts.get(norm_key, 0) + 1
                variants = reason_variants.setdefault(norm_key, {})
                variants[motivo_raw] = variants.get(motivo_raw, 0) + 1

    def _pick_reason_label(norm_key: str) -> str:
        variants = reason_variants.get(norm_key, {})
        best = max(
            variants.items(),
            key=lambda item: (
                item[1],
                0 if (len(item[0]) > 3 and item[0].isupper()) else 1,
                1 if any(ord(ch) > 127 for ch in item[0]) else 0,
                1 if item[0][:1].isupper() else 0,
                item[0],
            ),
        )[0]
        if best and best[:1].islower():
            return best[0].upper() + best[1:]
        return best

    top_reasons = [
        {"motivo": _pick_reason_label(k), "count": cnt}
        for k, cnt in sorted(
            reason_counts.items(),
            key=lambda item: (-item[1], _pick_reason_label(item[0]).casefold()),
        )[:10]
    ]

    conn_health: dict[str, dict] = {}
    for run in runs or []:
        if run.get("stage") != "collect_external":
            continue
        conns = (run.get("metrics") or {}).get("connectors") or {}
        if not isinstance(conns, dict):
            continue
        for src, cinfo in conns.items():
            if not isinstance(cinfo, dict):
                continue
            ch = conn_health.setdefault(str(src), {"runs": 0, "ok": 0, "partial": 0, "error": 0, "total_raw": 0, "total_duration_ms": 0})
            ch["runs"] += 1
            st_c = str(cinfo.get("status") or "")
            if st_c in ("ok", "partial", "error"):
                ch[st_c] += 1
            ch["total_raw"] += int(cinfo.get("raw") or 0)
            ch["total_duration_ms"] += int(cinfo.get("duration_ms") or 0)

    for ch in conn_health.values():
        r_cnt = max(1, ch["runs"])
        ch["avg_duration_ms"] = round(ch["total_duration_ms"] / r_cnt)

    por_semana = [by_week[k] for k in sorted(by_week.keys())]
    por_estagio: dict[str, int] = {}
    for stg in POST_APPLY_STAGES:
        if stage_counts.get(stg):
            por_estagio[stg] = stage_counts[stg]
    for stg in sorted(k for k in stage_counts if k not in por_estagio):
        por_estagio[stg] = stage_counts[stg]
    avanco_count = sum(cnt for stg, cnt in por_estagio.items() if stg in ADVANCE_STAGES)
    taxa_avanco_pct = round((avanco_count / aplicadas) * 100, 1) if aplicadas else 0.0

    return {
        "summary": {
            "total": total,
            "aplicadas": aplicadas,
            "rejeitadas": rejeitadas,
            "pendentes": pendentes,
            "externas": externas,
            "pendentes_manual": pendentes_manual,
            "taxa_aplicacao_pct": round((aplicadas / total) * 100, 1) if total else 0.0,
            "taxa_rejeicao_pct": round((rejeitadas / total) * 100, 1) if total else 0.0,
            "avanco_entrevista_count": avanco_count,
            "taxa_avanco_pct": taxa_avanco_pct,
            "compatibilidade_media": round(sum(scores) / len(scores), 1) if scores else 0.0,
        },
        "by_origem": dict(sorted(by_origem.items(), key=lambda it: (-it[1]["total"], it[0]))),
        "by_frente": dict(sorted(by_frente.items(), key=lambda it: (-it[1]["total"], it[0]))),
        "por_semana": por_semana,
        "por_estagio": por_estagio,
        "top_rejection_reasons": top_reasons,
        "connectors_health": conn_health,
    }


def cmd_metrics(*, days: int | None = None, as_json: bool = False) -> None:
    perfil = common.load_perfil(required=False)
    db_path = _effective_db_path(perfil)
    hist_path = _effective_historico_path(perfil)
    if db_path.exists() or hist_path.exists():
        data = load_historico()
        runs = storage.get_latest_runs(db_path, limit=20)
    else:
        data = {"vagas": {}}
        runs = []

    metrics = compute_metrics(data, runs=runs, days=days)
    if as_json:
        print(json.dumps(metrics, ensure_ascii=False, indent=2))
        return

    s = metrics["summary"]
    lines = [
        f"Total: {s['total']} | Aplicadas: {s['aplicadas']} ({s['taxa_aplicacao_pct']}%) | Rejeitadas: {s['rejeitadas']} ({s['taxa_rejeicao_pct']}%) | Pendentes: {s['pendentes']}",
        f"Compatibilidade média: {s['compatibilidade_media']}%",
    ]
    if metrics["by_origem"]:
        lines.append("Por Origem:")
        for orig, vals in metrics["by_origem"].items():
            lines.append(f"  - {orig}: total={vals['total']}, aplicadas={vals['aplicadas']}, rejeitadas={vals['rejeitadas']}, pendentes={vals['pendentes']}")
    if metrics["top_rejection_reasons"]:
        lines.append("Top Motivos de Rejeição:")
        for r in metrics["top_rejection_reasons"]:
            lines.append(f"  - {r['motivo']}: {r['count']}")
    print("\n".join(lines))


def cmd_stats() -> None:
    data = load_historico()
    vagas = list(data["vagas"].values())
    by_status: dict[str, int] = {}
    by_frente: dict[str, int] = {}
    for v in vagas:
        st = v.get("Status") or "Sem Status"
        fr = v.get("Frente") or "Sem Frente"
        by_status[st] = by_status.get(st, 0) + 1
        by_frente[fr] = by_frente.get(fr, 0) + 1
    xlsx_path, csv_path = _effective_export_paths()
    print(
        json.dumps(
            {
                "total": len(vagas),
                "por_status": by_status,
                "por_frente": by_frente,
                "xlsx_exists": xlsx_path.exists(),
                "csv_exists": csv_path.exists(),
            },
            ensure_ascii=False,
            indent=2,
        )
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Tracker de vagas do LinkedIn")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init")

    p_check = sub.add_parser("check-seen")
    p_check.add_argument("--job-id", default="")
    p_check.add_argument("--url", default="")

    p_up = sub.add_parser("upsert")
    p_up.add_argument("--json", required=True, help="Caminho para arquivo JSON ou string JSON")
    p_up.add_argument("--no-export", action="store_true", help="Não regera XLSX/CSV ao final do upsert")
    p_up.add_argument(
        "--score",
        action="store_true",
        help="Calcula compatibilidade explicável quando ausente (preserva score pré-calculado)",
    )
    p_up.add_argument(
        "--force-rescore",
        action="store_true",
        help="Força recálculo e sobrescrita da compatibilidade e do bloco [Score ...]",
    )

    p_cache = sub.add_parser("import-company-cache")
    p_cache.add_argument("--json", required=True, help="Arquivo JSON ou string com mapa {empresa: url}")

    p_met = sub.add_parser("metrics")
    p_met.add_argument("--days", type=int, default=None, help="Filtrar últimos N dias")
    p_met.add_argument("--json", action="store_true", dest="as_json", help="Imprime saída estruturada em JSON")

    sub.add_parser("stats")

    args = parser.parse_args()
    if args.cmd == "init":
        cmd_init()
    elif args.cmd == "check-seen":
        cmd_check_seen(args.job_id, args.url)
    elif args.cmd == "upsert":
        cmd_upsert(
            args.json,
            no_export=args.no_export,
            auto_score=args.score,
            force_rescore=args.force_rescore,
        )
    elif args.cmd == "import-company-cache":
        cmd_import_company_cache(args.json)
    elif args.cmd == "metrics":
        cmd_metrics(days=args.days, as_json=args.as_json)
    elif args.cmd == "stats":
        cmd_stats()
    else:
        sys.exit(1)


if __name__ == "__main__":
    main()
