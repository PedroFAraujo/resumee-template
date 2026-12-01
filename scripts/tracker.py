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
import unicodedata
from pathlib import Path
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

PLANILHAS_DIR = common.PLANILHAS_DIR
XLSX_PATH = PLANILHAS_DIR / "vagas_linkedin.xlsx"
CSV_PATH = PLANILHAS_DIR / "vagas_linkedin.csv"
HISTORICO_PATH = common.HISTORICO_PATH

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
    norm = unicodedata.normalize("NFKD", str(text or ""))
    return norm.encode("ascii", "ignore").decode("ascii").lower()


GENERIC_COMPANIES = {
    "confidencial",
    "empresa confidencial",
    "nao informado",
    "sigilosa",
    "empresa sigilosa",
    "anonima",
    "anonimo",
}


def normalize_company_name(empresa: str) -> str:
    """Normaliza nome de empresa removendo acentos e sufixos societários."""
    emp_raw = _strip_accents_lower(empresa)
    emp_raw = re.sub(r"\bs\s*/\s*a\b|\bs\.?\s*a\.?\b", " ", emp_raw)
    emp_clean = re.sub(
        r"\b(ltda|eireli|epp|me|holding|participacoes)\b",
        " ",
        emp_raw,
    )
    emp = re.sub(r"[^a-z0-9]+", " ", emp_clean).strip()
    if not emp:
        emp = re.sub(r"[^a-z0-9]+", " ", emp_raw).strip()
    return emp


def job_fingerprint(empresa: str, cargo: str) -> str:
    """Gera chave normalizada empresa::cargo para deduplicação cross-portal."""
    emp = normalize_company_name(empresa)
    if not emp or emp in GENERIC_COMPANIES:
        return ""

    title_raw = _strip_accents_lower(cargo)
    title_raw = re.sub(r"\(\s*(remoto|remote|hibrido|hybrid|presencial|on[- ]site|pcd|sp|sao paulo)\s*\)", " ", title_raw)
    title_raw = re.sub(r"\s*[-|–—/]\s*(grande\s+sao\s+paulo|sao\s+paulo\s*/?\s*sp|sao\s+paulo|sp|remoto|hibrido|presencial|pcd)\b.*$", "", title_raw)
    title_raw = re.sub(r"\bpcd\b", " ", title_raw)
    title = re.sub(r"[^a-z0-9]+", " ", title_raw).strip()

    if not emp or not title:
        return ""
    return f"{emp}::{title}"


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

        if "pandape.infojobs.com.br" in low:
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


def load_historico() -> dict:
    PLANILHAS_DIR.mkdir(parents=True, exist_ok=True)
    if not HISTORICO_PATH.exists():
        return {"vagas": {}}
    data = json.loads(HISTORICO_PATH.read_text(encoding="utf-8"))
    if "vagas" not in data or not isinstance(data["vagas"], dict):
        data = {"vagas": {}}
    return data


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


def save_historico(data: dict) -> None:
    PLANILHAS_DIR.mkdir(parents=True, exist_ok=True)
    common.atomic_write_json(HISTORICO_PATH, data)


def infer_origem(tipo_candidatura: str, link_vaga: str = "", observacoes: str = "") -> str:
    """Identifica o portal/fonte de origem da vaga a partir do tipo, link e observações."""
    tipo = str(tipo_candidatura or "").strip()
    link = str(link_vaga or "").strip().lower()
    obs = str(observacoes or "").strip().lower()
    joined = f"{tipo.lower()} {link} {obs}"

    if "easy apply" in tipo.lower() or "linkedin.com" in link or "via linkedin" in joined:
        return "LinkedIn"
    if "gupy" in joined:
        return "Gupy"
    if "pandape" in joined or "pandapé" in joined:
        return "Pandapé"
    if "solides" in joined or "sólides" in joined:
        return "Sólides"
    if "indeed" in joined:
        return "Indeed"
    if "glassdoor" in joined:
        return "Glassdoor"
    if "vagas.com" in joined:
        return "Vagas.com"
    if "catho" in joined:
        return "Catho"
    if "infojobs" in joined:
        return "InfoJobs"
    if "trampos" in joined:
        return "Trampos"
    if "geekhunter" in joined:
        return "GeekHunter"
    if "google jobs" in joined or "google.com/search" in link:
        return "Google Jobs"
    if "adzuna" in joined:
        return "Adzuna"
    if "jooble" in joined:
        return "Jooble"

    m = re.search(r"externo\s*\(([^)]+)\)", tipo, flags=re.I)
    if m:
        inner = m.group(1).strip()
        if "." in inner or "site da empresa" in inner.lower():
            return inner
        return inner.title() if inner.islower() else inner
    if tipo.lower() == "externo":
        return "LinkedIn (Externo)"
    return "Site da Empresa" if link else "Não informado"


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
    tipo_cand = (item.get("Tipo de Candidatura") or item.get("tipo_candidatura") or "").strip()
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
        "Compatibilidade (%)": item.get("Compatibilidade (%)") if item.get("Compatibilidade (%)") is not None else item.get("compatibilidade", ""),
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
                    label, download_url = common.build_pdf_download_url(val, perfil)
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
    rows = list(data.get("vagas", {}).values())
    rows.sort(key=lambda r: (date_sort_key(r.get("Data", "")), r.get("Nome da Empresa", "")), reverse=True)

    # CSV com BOM UTF-8 para abertura perfeita no Excel
    with CSV_PATH.open("w", encoding="utf-8-sig", newline="") as f:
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

    wb.save(str(XLSX_PATH))


def cmd_init() -> None:
    data = load_historico()
    save_historico(data)
    export_tables(data)
    print(f"Planilhas inicializadas: {XLSX_PATH} e {CSV_PATH} ({len(data['vagas'])} vagas).")


def cmd_check_seen(job_id: str, url: str | None) -> None:
    data = load_historico()
    target_id = job_id or (extract_job_id(url or "") if url else "")
    seen = target_id in data["vagas"]
    print(json.dumps({"job_id": target_id, "seen": seen}, ensure_ascii=False))


def cmd_upsert(json_input: str) -> None:
    raw = json_input
    if not json_input.lstrip().startswith(("{", "[")):
        p = Path(json_input)
        try:
            if p.exists():
                raw = p.read_text(encoding="utf-8")
        except OSError:
            pass
    payload = json.loads(raw)
    items = payload if isinstance(payload, list) else [payload]

    data = load_historico()
    today = dt.date.today()
    active_fps: set[str] = set()
    for existing in data["vagas"].values():
        fp_ex = job_fingerprint(existing.get("Nome da Empresa", ""), existing.get("Cargo", ""))
        if not fp_ex:
            continue
        st_ex = existing.get("Status", "")
        d_ex = parse_date_any(existing.get("Data", ""))
        is_recent = d_ex is not None and (today - d_ex).days <= 30
        if st_ex in ("Aplicado", "Rejeitado") or is_recent:
            active_fps.add(fp_ex)

    added, updated, skipped_duplicates = 0, 0, 0
    for item in items:
        job_id, row = normalize_row(item)
        if job_id in data["vagas"]:
            updated += 1
            if not row["Currículo Personalizado (PDF)"]:
                row["Currículo Personalizado (PDF)"] = data["vagas"][job_id].get("Currículo Personalizado (PDF)", "")
            if not row["Motivo da Rejeição"]:
                row["Motivo da Rejeição"] = data["vagas"][job_id].get("Motivo da Rejeição", "")
            if not row.get("Origem"):
                row["Origem"] = data["vagas"][job_id].get("Origem", "")
        else:
            fp = job_fingerprint(row["Nome da Empresa"], row["Cargo"])
            if fp and fp in active_fps:
                skipped_duplicates += 1
                continue
            added += 1
            if fp:
                active_fps.add(fp)
        data["vagas"][job_id] = row

    save_historico(data)
    export_tables(data)
    print(
        json.dumps(
            {
                "added": added,
                "updated": updated,
                "skipped_duplicates": skipped_duplicates,
                "total": len(data["vagas"]),
                "xlsx": str(XLSX_PATH),
                "csv": str(CSV_PATH),
            },
            ensure_ascii=False,
        )
    )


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
    print(
        json.dumps(
            {
                "total": len(vagas),
                "por_status": by_status,
                "por_frente": by_frente,
                "xlsx_exists": XLSX_PATH.exists(),
                "csv_exists": CSV_PATH.exists(),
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

    sub.add_parser("stats")

    args = parser.parse_args()
    if args.cmd == "init":
        cmd_init()
    elif args.cmd == "check-seen":
        cmd_check_seen(args.job_id, args.url)
    elif args.cmd == "upsert":
        cmd_upsert(args.json)
    elif args.cmd == "stats":
        cmd_stats()
    else:
        sys.exit(1)


if __name__ == "__main__":
    main()
