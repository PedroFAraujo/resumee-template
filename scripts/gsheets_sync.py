#!/usr/bin/env python3
"""Sincronização bidirecional incremental entre SQLite local e Google Sheets."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import common  # noqa: E402
import storage  # noqa: E402
import tracker  # noqa: E402

TAB_PENDENTES = "Pendentes e Novas"
TAB_HISTORICO = "Histórico (Aplicadas)"
TAB_REJEITADAS = "Histórico (Rejeitadas)"
TAB_LEGENDA = "Legenda"
TAB_METRICAS = "Métricas"

# Colunas A–R idênticas a tracker.COLUMNS[:18] + Coluna S oculta para Job ID + Coluna T para Estágio
SHEET_COLUMNS = [*tracker.COLUMNS[:18], "Job ID", "Estágio"]
COL_JOB_ID_IDX = 18  # Coluna S (0-based)
COL_ESTAGIO_IDX = 19  # Coluna T (0-based)
COL_MOTIVO_IDX = 16  # Coluna Q (0-based)
COL_WIDTHS_PX = [95, 95, 95, 145, 220, 270, 210, 125, 240, 195, 280, 320, 380, 290, 250, 260, 280, 160, 110, 165]
POST_APPLY_STAGES = list(tracker.POST_APPLY_STAGES)

DEFAULT_REJECTION_REASONS = [
    "Salário abaixo do esperado",
    "Distância / modelo presencial",
    "Requisito técnico ausente",
    "Idioma exigido",
    "Tipo de contrato (PJ/Temporário)",
    "Escala / fins de semana",
    "Empresa / setor não interessa",
]


def _hex_to_rgb(hex_str: str) -> dict[str, float]:
    h = hex_str.lstrip("#")
    return {
        "red": round(int(h[0:2], 16) / 255.0, 4),
        "green": round(int(h[2:4], 16) / 255.0, 4),
        "blue": round(int(h[4:6], 16) / 255.0, 4),
    }


def _run_gsheets(args: list[str], account: str, timeout: int = 60) -> dict | list | str:
    env = dict(os.environ)
    if account:
        env["AGY_ACCOUNT"] = account
    cmd = ["gsheets", *args]
    try:
        res = subprocess.run(cmd, env=env, capture_output=True, text=True, check=False, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"gsheets {' '.join(args)} excedeu timeout ({timeout}s)") from exc
    if res.returncode != 0:
        raise RuntimeError(f"gsheets {' '.join(args)} falhou: {res.stderr or res.stdout}")
    out = res.stdout.strip()
    if "--json" in args and out:
        try:
            return json.loads(out)
        except json.JSONDecodeError:
            return out
    return out


def _resolve_gsheets_account(perfil: dict) -> str:
    gs_cfg = perfil.get("google_sheets", {})
    notif_cfg = perfil.get("notificacao_email", {})
    candidate = str(gs_cfg.get("conta_google") or notif_cfg.get("remetente") or "").strip()
    return "" if common.is_placeholder(candidate) else candidate


def _rejection_reasons(perfil: dict | None = None) -> list[str]:
    custom = (perfil or {}).get("google_sheets", {}).get("motivos_rejeicao_rapidos")
    if isinstance(custom, list):
        cleaned = [str(item).strip() for item in custom if str(item).strip()]
        if cleaned:
            return cleaned
    return list(DEFAULT_REJECTION_REASONS)


def _cell_str(
    val: str,
    bg_hex: str | None = None,
    fg_hex: str = "1F2937",
    bold: bool = False,
    wrap: bool = False,
    halign: str = "LEFT",
    formula: str | None = None,
    bool_val: bool | None = None,
    underline: bool = False,
    font_size: int = 10,
    valign: str = "TOP",
) -> dict:
    user_val: dict[str, Any]
    if bool_val is not None:
        user_val = {"boolValue": bool_val}
    elif formula is not None:
        user_val = {"formulaValue": formula}
    else:
        user_val = {"stringValue": str(val or "")}

    text_fmt: dict = {
        "fontFamily": "Calibri",
        "fontSize": font_size,
        "bold": bold,
        "foregroundColor": _hex_to_rgb(fg_hex),
    }
    if underline:
        text_fmt["underline"] = True

    fmt: dict = {
        "textFormat": text_fmt,
        "horizontalAlignment": halign,
        "verticalAlignment": valign,
        "wrapStrategy": "WRAP" if wrap else "CLIP",
    }
    if bg_hex:
        fmt["backgroundColor"] = _hex_to_rgb(bg_hex)
    return {"userEnteredValue": user_val, "userEnteredFormat": fmt}


def _cell_num(
    val: int | float,
    *,
    bg_hex: str | None = None,
    fg_hex: str = "1F2937",
    bold: bool = False,
    halign: str = "RIGHT",
    font_size: int = 10,
    valign: str = "MIDDLE",
    num_type: str = "NUMBER",
    num_pattern: str = "#,##0",
) -> dict:
    fmt: dict[str, Any] = {
        "textFormat": {
            "fontFamily": "Calibri",
            "fontSize": font_size,
            "bold": bold,
            "foregroundColor": _hex_to_rgb(fg_hex),
        },
        "horizontalAlignment": halign,
        "verticalAlignment": valign,
        "numberFormat": {"type": num_type, "pattern": num_pattern},
    }
    if bg_hex:
        fmt["backgroundColor"] = _hex_to_rgb(bg_hex)
    return {"userEnteredValue": {"numberValue": val}, "userEnteredFormat": fmt}


def _border_spec(hex_color: str, style: str = "SOLID") -> dict[str, Any]:
    return {"style": style, "color": _hex_to_rgb(hex_color)}


def _row_job_id(r: dict) -> str:
    explicit = str(r.get("job_id") or r.get("Job ID") or "").strip()
    if explicit:
        return explicit
    return tracker.extract_job_id(
        str(r.get("Link da Vaga") or ""),
        str(r.get("Nome da Empresa") or ""),
        str(r.get("Cargo") or ""),
    )


def _build_single_sheet_row(r: dict, perfil: dict) -> dict:
    st = r.get("Status", "")
    status_bg = {
        "Aplicado": "C8E6C9",
        "Rejeitado": "FFCDD2",
        "Não Aplicado (Externo)": "FFF8E1",
        "Pendente - Ação Manual": "FFCC80",
    }
    bg = status_bg.get(st)
    concluido = bool(r.get("Concluído")) if "Concluído" in r else (st == "Aplicado")
    rejeitado = bool(r.get("Rejeitado")) if "Rejeitado" in r else (st == "Rejeitado")
    cells = []
    for col in SHEET_COLUMNS:
        if col == "Concluído":
            cells.append(_cell_str("", bg_hex=bg, halign="CENTER", bool_val=concluido))
        elif col == "Rejeitado":
            cells.append(_cell_str("", bg_hex=bg, halign="CENTER", bool_val=rejeitado))
        elif col == "Currículo Personalizado (PDF)":
            raw = str(r.get(col) or "").strip()
            if raw.endswith(".pdf"):
                label, url = common.build_pdf_download_url(raw, perfil, job=r)
                if url:
                    safe_url = url.replace("\r", "").replace("\n", "").replace('"', '""')
                    safe_label = label.replace("\r", "").replace("\n", "").replace('"', '""')
                    cells.append(
                        _cell_str(
                            "",
                            bg_hex=bg,
                            fg_hex="1155CC",
                            formula=f'=HYPERLINK("{safe_url}", "{safe_label}")',
                            underline=True,
                        )
                    )
                else:
                    cells.append(_cell_str(label, bg_hex=bg, wrap=True))
            else:
                cells.append(_cell_str(raw, bg_hex=bg, wrap=True))
        elif col in ("Link da Vaga", "Link do Site da Empresa"):
            raw = str(r.get(col) or "").strip()
            if raw.startswith(("http://", "https://")):
                safe_url = raw.replace("\r", "").replace("\n", "").replace('"', '""')
                cells.append(
                    _cell_str(
                        "",
                        bg_hex=bg,
                        fg_hex="1155CC",
                        formula=f'=HYPERLINK("{safe_url}", "{safe_url}")',
                        underline=True,
                    )
                )
            else:
                cells.append(_cell_str(raw, bg_hex=bg, fg_hex="1F2937"))
        elif col == "Status":
            fg = (
                "1B5E20"
                if st == "Aplicado"
                else ("B71C1C" if st == "Rejeitado" else ("E65100" if st == "Pendente - Ação Manual" else "1F2937"))
            )
            cells.append(
                _cell_str(
                    st,
                    bg_hex=bg,
                    fg_hex=fg,
                    bold=(st in ("Aplicado", "Rejeitado", "Pendente - Ação Manual")),
                    wrap=True,
                )
            )
        elif col == "Data":
            cells.append(_cell_str(tracker.format_date_br(str(r.get(col) or "")), bg_hex=bg, halign="CENTER"))
        elif col in ("Compatibilidade (%)", "Tipo de Candidatura"):
            cells.append(_cell_str(str(r.get(col) or ""), bg_hex=bg, halign="CENTER", wrap=(col == "Tipo de Candidatura")))
        elif col == "Origem":
            origem_val = (
                str(r.get("Origem") or "").strip()
                or tracker.infer_origem(
                    str(r.get("Tipo de Candidatura") or ""),
                    str(r.get("Link da Vaga") or ""),
                    str(r.get("Observações") or ""),
                )
            )
            cells.append(_cell_str(origem_val, bg_hex=bg, halign="CENTER", wrap=True))
        elif col == "Job ID":
            cells.append(_cell_str(_row_job_id(r), bg_hex=bg, halign="LEFT", wrap=False))
        elif col == "Estágio":
            est_val = str(r.get("Estágio") or "").strip() or ("Aguardando" if st == "Aplicado" else "")
            cells.append(_cell_str(est_val, bg_hex=bg, halign="CENTER", wrap=True))
        elif col in ("Descrição Resumida", "Observações", "Motivo da Rejeição"):
            cells.append(_cell_str(str(r.get(col) or ""), bg_hex=bg, wrap=True))
        else:
            cells.append(_cell_str(str(r.get(col) or ""), bg_hex=bg, wrap=True))
    return {"values": cells}


def _build_sheet_rows(rows: list[dict], perfil: dict) -> list[dict]:
    header_cells = [
        _cell_str(col, bg_hex="164E78", fg_hex="FFFFFF", bold=True, wrap=True, halign="CENTER")
        for col in SHEET_COLUMNS
    ]
    grid_rows = [{"values": header_cells}]
    for r in rows:
        grid_rows.append(_build_single_sheet_row(r, perfil))
    return grid_rows


def _build_legend_rows() -> list[dict]:
    headers = ["Cor", "Status", "Significado e O Que Fazer"]
    grid_rows = [{
        "values": [
            _cell_str(h, bg_hex="164E78", fg_hex="FFFFFF", bold=True, halign="CENTER")
            for h in headers
        ]
    }]
    items = [
        ("Verde", "Aplicado", "C8E6C9", "Candidatura concluída (via Easy Apply ou marcada na caixa 'Concluído'). Fica na aba 'Histórico (Aplicadas)'."),
        ("Vermelho", "Rejeitado", "FFCDD2", "Vaga recusada pelo candidato (marcada na caixa 'Rejeitado'). Fica na aba 'Histórico (Rejeitadas)' e não volta como pendente."),
        ("Amarelo", "Não Aplicado (Externo)", "FFF8E1", "Portal externo (Gupy, Pandapé, Sólides, Indeed, Glassdoor, etc.). Baixe o PDF, conclua no 'Link da Vaga' e marque 'Concluído' (ou 'Rejeitado' se não quiser)."),
        ("Laranja", "Pendente - Ação Manual", "FFCC80", "Easy Apply pausado por pergunta específica (ex.: pretensão salarial ou viagem). Conclua pelo 'Link da Vaga' e marque 'Concluído' (ou 'Rejeitado' se não quiser)."),
    ]
    for cor, st, bg, desc in items:
        grid_rows.append({
            "values": [
                _cell_str(cor, bg_hex=bg, bold=True, wrap=True),
                _cell_str(st, bg_hex=bg, bold=True, wrap=True),
                _cell_str(desc, bg_hex=bg, wrap=True),
            ]
        })
    return grid_rows


def _empty_cell() -> dict:
    return {"userEnteredValue": {"stringValue": ""}, "userEnteredFormat": {"backgroundColor": _hex_to_rgb("FFFFFF")}}


def _metrics_table_spec(
    rows_out: list[list[dict]],
    merges: list[tuple[int, int, int, int]],
    borders: list[tuple[int, int, int, int, str, str | None]],
    *,
    section_title: str,
    headers: list[str],
    records: list[list[dict]],
) -> tuple[int, int]:
    """Adiciona uma tabela numérica tipada no bloco esquerdo do dashboard e retorna (header_row, end_row)."""
    sec_row = len(rows_out)
    num_cols = len(headers)
    sec_cells = [_cell_str(section_title, bg_hex="FFFFFF", fg_hex="164E78", bold=True, font_size=11, valign="MIDDLE")]
    sec_cells.extend(_empty_cell() for _ in range(num_cols - 1))
    rows_out.append(sec_cells)
    if num_cols > 1:
        merges.append((sec_row, sec_row + 1, 0, num_cols))

    hdr_row = len(rows_out)
    rows_out.append([
        _cell_str(
            h,
            bg_hex="164E78",
            fg_hex="FFFFFF",
            bold=True,
            halign=("LEFT" if idx == 0 else "RIGHT"),
            font_size=10,
            valign="MIDDLE",
        )
        for idx, h in enumerate(headers)
    ])

    for i, rec_cells in enumerate(records):
        bg = "FFFFFF" if i % 2 == 0 else "F8FAFC"
        for cell in rec_cells:
            cell.setdefault("userEnteredFormat", {})["backgroundColor"] = _hex_to_rgb(bg)
        rows_out.append(rec_cells)

    end_row = len(rows_out)
    borders.append((hdr_row, end_row, 0, num_cols, "CBD5E1", None))
    rows_out.append([])
    return hdr_row, end_row


def _build_metrics_charts(
    sid: int,
    *,
    total: int,
    status_bounds: tuple[int, int],
    origem_bounds: tuple[int, int],
    frente_bounds: tuple[int, int],
    reasons_bounds: tuple[int, int],
    timeline_bounds: tuple[int, int] | None = None,
    has_origem: bool,
    has_frente: bool,
    has_reasons: bool,
    has_timeline: bool = False,
) -> tuple[list[dict], int]:
    """Gera especificações addChart nativas com ancoragem dinâmica livre de colisões."""
    charts: list[dict] = []
    data_row_px = 24
    bottom_row = 6

    def _src(r0: int, r1: int, c0: int, c1: int) -> dict:
        return {"sourceRange": {"sources": [{"sheetId": sid, "startRowIndex": r0, "endRowIndex": r1, "startColumnIndex": c0, "endColumnIndex": c1}]}}

    def _pos(row_idx: int, col_idx: int, width: int, height: int) -> dict:
        nonlocal bottom_row
        bottom_row = max(bottom_row, row_idx + math.ceil(height / data_row_px))
        return {
            "overlayPosition": {
                "anchorCell": {"sheetId": sid, "rowIndex": row_idx, "columnIndex": col_idx},
                "offsetXPixels": 0,
                "offsetYPixels": 0,
                "widthPixels": width,
                "heightPixels": height,
            }
        }

    row0_anchor = 6
    row0_height = 260
    has_row0 = (total > 0) or has_frente

    # 1) Rosca (Donut — PIE com pieHole=0.55): Distribuição de Status
    if total > 0:
        st_hdr, st_end = status_bounds
        st_data_start = st_hdr + 1
        charts.append({
            "addChart": {
                "chart": {
                    "spec": {
                        "title": "Distribuição de Status",
                        "pieChart": {
                            "legendPosition": "RIGHT_LEGEND",
                            "pieHole": 0.55,
                            "domain": _src(st_data_start, st_end, 0, 1),
                            "series": _src(st_data_start, st_end, 1, 2),
                        },
                    },
                    "position": _pos(row0_anchor, 7, 425, row0_height),
                }
            }
        })

    # 2) Colunas Empilhadas (COLUMN stacked): Distribuição por Frente
    if has_frente:
        fr_hdr, fr_end = frente_bounds
        charts.append({
            "addChart": {
                "chart": {
                    "spec": {
                        "title": "Distribuição por Frente",
                        "basicChart": {
                            "chartType": "COLUMN",
                            "legendPosition": "BOTTOM_LEGEND",
                            "stackedType": "STACKED",
                            "headerCount": 1,
                            "axis": [
                                {"position": "BOTTOM_AXIS", "title": "Frente"},
                                {"position": "LEFT_AXIS", "title": "Vagas"},
                            ],
                            "domains": [{"domain": _src(fr_hdr, fr_end, 0, 1)}],
                            "series": [
                                {"series": _src(fr_hdr, fr_end, 2, 3), "targetAxis": "LEFT_AXIS", "color": _hex_to_rgb("16A34A")},
                                {"series": _src(fr_hdr, fr_end, 3, 4), "targetAxis": "LEFT_AXIS", "color": _hex_to_rgb("DC2626")},
                                {"series": _src(fr_hdr, fr_end, 4, 5), "targetAxis": "LEFT_AXIS", "color": _hex_to_rgb("D97706")},
                            ],
                        },
                    },
                    "position": _pos(row0_anchor, 11, 425, row0_height),
                }
            }
        })

    row1_anchor = (row0_anchor + math.ceil(row0_height / data_row_px) + 2) if has_row0 else row0_anchor
    orig_cnt = max(1, origem_bounds[1] - origem_bounds[0] - 1)
    rs_cnt = max(1, reasons_bounds[1] - reasons_bounds[0] - 1)
    orig_height = max(280, min(460, 110 + orig_cnt * data_row_px))
    reasons_height = max(280, min(460, 110 + rs_cnt * data_row_px))
    row1_heights: list[int] = []

    # 3) Barras Empilhadas (BAR stacked): Funil por Origem
    if has_origem:
        or_hdr, or_end = origem_bounds
        row1_heights.append(orig_height)
        charts.append({
            "addChart": {
                "chart": {
                    "spec": {
                        "title": "Funil por Origem",
                        "basicChart": {
                            "chartType": "BAR",
                            "legendPosition": "BOTTOM_LEGEND",
                            "stackedType": "STACKED",
                            "headerCount": 1,
                            "axis": [
                                {"position": "LEFT_AXIS", "title": "Origem"},
                                {"position": "BOTTOM_AXIS", "title": "Vagas"},
                            ],
                            "domains": [{"domain": _src(or_hdr, or_end, 0, 1)}],
                            "series": [
                                {"series": _src(or_hdr, or_end, 2, 3), "targetAxis": "BOTTOM_AXIS", "color": _hex_to_rgb("16A34A")},
                                {"series": _src(or_hdr, or_end, 3, 4), "targetAxis": "BOTTOM_AXIS", "color": _hex_to_rgb("DC2626")},
                                {"series": _src(or_hdr, or_end, 4, 5), "targetAxis": "BOTTOM_AXIS", "color": _hex_to_rgb("D97706")},
                            ],
                        },
                    },
                    "position": _pos(row1_anchor, 7, 425, orig_height),
                }
            }
        })

    # 4) Barras Horizontais (BAR): Top Motivos de Rejeição
    if has_reasons:
        rs_hdr, rs_end = reasons_bounds
        row1_heights.append(reasons_height)
        charts.append({
            "addChart": {
                "chart": {
                    "spec": {
                        "title": "Top Motivos de Rejeição",
                        "basicChart": {
                            "chartType": "BAR",
                            "legendPosition": "NO_LEGEND",
                            "stackedType": "NOT_STACKED",
                            "headerCount": 1,
                            "axis": [
                                {"position": "LEFT_AXIS", "title": "Motivo"},
                                {"position": "BOTTOM_AXIS", "title": "Quantidade"},
                            ],
                            "domains": [{"domain": _src(rs_hdr, rs_end, 0, 1)}],
                            "series": [
                                {"series": _src(rs_hdr, rs_end, 1, 2), "targetAxis": "BOTTOM_AXIS", "color": _hex_to_rgb("164E78")},
                            ],
                        },
                    },
                    "position": _pos(row1_anchor, 11, 425, reasons_height),
                }
            }
        })

    row2_anchor = (row1_anchor + math.ceil(max(row1_heights) / data_row_px) + 2) if row1_heights else row1_anchor

    # 5) Evolução Semanal (COLUMN empilhada): Série Temporal
    if has_timeline and timeline_bounds is not None:
        tl_hdr, tl_end = timeline_bounds
        charts.append({
            "addChart": {
                "chart": {
                    "spec": {
                        "title": "Evolução Semanal",
                        "basicChart": {
                            "chartType": "COLUMN",
                            "legendPosition": "BOTTOM_LEGEND",
                            "stackedType": "STACKED",
                            "headerCount": 1,
                            "axis": [
                                {"position": "BOTTOM_AXIS", "title": "Semana"},
                                {"position": "LEFT_AXIS", "title": "Vagas"},
                            ],
                            "domains": [{"domain": _src(tl_hdr, tl_end, 0, 1)}],
                            "series": [
                                {"series": _src(tl_hdr, tl_end, 2, 3), "targetAxis": "LEFT_AXIS", "color": _hex_to_rgb("16A34A")},
                                {"series": _src(tl_hdr, tl_end, 3, 4), "targetAxis": "LEFT_AXIS", "color": _hex_to_rgb("DC2626")},
                                {"series": _src(tl_hdr, tl_end, 4, 5), "targetAxis": "LEFT_AXIS", "color": _hex_to_rgb("D97706")},
                            ],
                        },
                    },
                    "position": _pos(row2_anchor, 7, 865, 280),
                }
            }
        })

    return charts, bottom_row


def _build_metrics_dashboard_requests(
    sid: int,
    sheet_info: dict,
    data: dict,
    perfil: dict,
) -> list[dict]:
    """Constrói batchUpdate completo para o dashboard visual da aba Métricas (idempotente)."""
    prop = sheet_info.get("properties") or {}
    cur_rows = int(prop.get("gridProperties", {}).get("rowCount") or 100)
    cur_cols = int(prop.get("gridProperties", {}).get("columnCount") or 26)

    db_path = tracker._effective_db_path(perfil)
    runs = storage.get_latest_runs(db_path, limit=10)
    metrics: dict[str, Any] = tracker.compute_metrics(data, runs=runs)
    summary: dict[str, Any] = metrics.get("summary") or {}
    by_origem: dict[str, dict[str, Any]] = metrics.get("by_origem") or {}
    by_frente: dict[str, dict[str, Any]] = metrics.get("by_frente") or {}
    por_semana: list[dict[str, Any]] = metrics.get("por_semana") or []
    por_estagio: dict[str, int] = metrics.get("por_estagio") or {}
    top_reasons: list[dict[str, Any]] = metrics.get("top_rejection_reasons") or []
    connectors_health: dict[str, dict[str, Any]] = metrics.get("connectors_health") or {}

    total = int(summary.get("total") or 0)
    aplicadas = int(summary.get("aplicadas") or 0)
    rejeitadas = int(summary.get("rejeitadas") or 0)
    pendentes = int(summary.get("pendentes") or 0)
    externas = int(summary.get("externas") or 0)
    pendentes_manual = int(summary.get("pendentes_manual") or 0)
    taxa_aplic = float(summary.get("taxa_aplicacao_pct") or 0.0)
    taxa_rejeic = float(summary.get("taxa_rejeicao_pct") or 0.0)
    taxa_avanco = float(summary.get("taxa_avanco_pct") or 0.0)
    comp_media = float(summary.get("compatibilidade_media") or 0.0)

    target_cols = 15  # Colunas A–O
    requests: list[dict] = []

    # 1) Limpeza idempotente: remover gráficos existentes, desmesclar e limpar células
    for chart in sheet_info.get("charts") or []:
        if isinstance(chart, dict) and chart.get("chartId") is not None:
            requests.append({"deleteEmbeddedObject": {"objectId": chart["chartId"]}})

    requests.append({
        "unmergeCells": {
            "range": {"sheetId": sid, "startRowIndex": 0, "endRowIndex": cur_rows, "startColumnIndex": 0, "endColumnIndex": cur_cols}
        }
    })
    requests.append({
        "updateCells": {
            "range": {"sheetId": sid, "startRowIndex": 0, "endRowIndex": cur_rows, "startColumnIndex": 0, "endColumnIndex": cur_cols},
            "fields": "userEnteredValue,userEnteredFormat,dataValidation",
        }
    })

    # 2) Construção da grade (Topo: Linhas 0..4 | Espaçador: 5 | Tabelas A..F a partir da Linha 6)
    merges: list[tuple[int, int, int, int]] = []
    borders: list[tuple[int, int, int, int, str, str | None]] = []

    ts_label = f"Atualizado em {dt.datetime.now().strftime('%d/%m/%Y %H:%M')}"
    row0 = [_empty_cell() for _ in range(target_cols)]
    row0[0] = _cell_str("Dashboard de Vagas — Métricas", bg_hex="F8FAFC", fg_hex="164E78", bold=True, font_size=13, valign="MIDDLE")
    for c in range(1, 11):
        row0[c] = _cell_str("", bg_hex="F8FAFC", valign="MIDDLE")
    row0[11] = _cell_str(ts_label, bg_hex="F8FAFC", fg_hex="64748B", halign="RIGHT", font_size=9, valign="MIDDLE")
    for c in range(12, target_cols):
        row0[c] = _cell_str("", bg_hex="F8FAFC", valign="MIDDLE")
    merges.append((0, 1, 0, 11))
    merges.append((0, 1, 11, target_cols))

    row1: list[dict] = []
    row2 = [_empty_cell() for _ in range(target_cols)]
    row3 = [_empty_cell() for _ in range(target_cols)]
    row4 = [_empty_cell() for _ in range(target_cols)]

    aplic_sub = f"{taxa_aplic:.1f}% total • {taxa_avanco:.1f}% avanço" if aplicadas > 0 else f"{taxa_aplic:.1f}% do total"
    cards = [
        (0, 2, "TOTAL DE VAGAS", total, "NUMBER", "#,##0", f"{len(by_origem)} origens • {len(by_frente)} frentes", "F8FAFC", "164E78", "164E78"),
        (2, 4, "APLICADAS", aplicadas, "NUMBER", "#,##0", aplic_sub, "F0FDF4", "15803D", "15803D"),
        (4, 6, "REJEITADAS", rejeitadas, "NUMBER", "#,##0", f"{taxa_rejeic:.1f}% do total", "FEF2F2", "B91C1C", "B91C1C"),
        (7, 11, "PENDENTES / EXTERNAS", pendentes, "NUMBER", "#,##0", f"{externas} externas • {pendentes_manual} manual", "FFFBEB", "B45309", "B45309"),
        (11, 15, "COMPATIBILIDADE MÉDIA", round(comp_media / 100.0, 4), "PERCENT", "0.0%", "média das vagas", "F8FAFC", "0F172A", "334155"),
    ]
    for c0, c1, title_txt, val, n_type, n_pat, sub_txt, bg, fg, accent in cards:
        row2[c0] = _cell_str(title_txt, bg_hex=bg, fg_hex="64748B", bold=True, halign="CENTER", font_size=8, valign="BOTTOM")
        row3[c0] = _cell_num(val, bg_hex=bg, fg_hex=fg, bold=True, halign="CENTER", font_size=18, valign="MIDDLE", num_type=n_type, num_pattern=n_pat)
        row4[c0] = _cell_str(sub_txt, bg_hex=bg, fg_hex="475569", halign="CENTER", font_size=9, valign="TOP")
        for c in range(c0 + 1, c1):
            row2[c] = _cell_str("", bg_hex=bg)
            row3[c] = _cell_str("", bg_hex=bg)
            row4[c] = _cell_str("", bg_hex=bg)
        if c1 - c0 > 1:
            merges.append((2, 3, c0, c1))
            merges.append((3, 4, c0, c1))
            merges.append((4, 5, c0, c1))
        borders.append((2, 5, c0, c1, "E2E8F0", accent))

    rows_out: list[list[dict]] = [row0, row1, row2, row3, row4, []]

    # 3) Tabelas numéricas reais na esquerda (Colunas A..F)
    orig_records = [
        [
            _cell_str(str(orig), bold=True, valign="MIDDLE"),
            _cell_num(int(vals.get("total") or 0)),
            _cell_num(int(vals.get("aplicadas") or 0), fg_hex="15803D"),
            _cell_num(int(vals.get("rejeitadas") or 0), fg_hex="B91C1C"),
            _cell_num(int(vals.get("pendentes") or 0), fg_hex="B45309"),
            _cell_num(
                round(int(vals.get("aplicadas") or 0) / max(1, int(vals.get("total") or 0)), 4) if int(vals.get("total") or 0) else 0.0,
                num_type="PERCENT",
                num_pattern="0.0%",
            ),
        ]
        for orig, vals in by_origem.items()
    ]
    origem_bounds = _metrics_table_spec(
        rows_out,
        merges,
        borders,
        section_title="Funil por Origem",
        headers=["Origem", "Total", "Aplicadas", "Rejeitadas", "Pendentes", "Taxa Aplic. (%)"],
        records=orig_records,
    )

    frente_records = [
        [
            _cell_str(str(fr), bold=True, valign="MIDDLE"),
            _cell_num(int(vals.get("total") or 0)),
            _cell_num(int(vals.get("aplicadas") or 0), fg_hex="15803D"),
            _cell_num(int(vals.get("rejeitadas") or 0), fg_hex="B91C1C"),
            _cell_num(int(vals.get("pendentes") or 0), fg_hex="B45309"),
            _cell_num(
                round(int(vals.get("aplicadas") or 0) / max(1, int(vals.get("total") or 0)), 4) if int(vals.get("total") or 0) else 0.0,
                num_type="PERCENT",
                num_pattern="0.0%",
            ),
        ]
        for fr, vals in by_frente.items()
    ]
    frente_bounds = _metrics_table_spec(
        rows_out,
        merges,
        borders,
        section_title="Funil por Frente",
        headers=["Frente", "Total", "Aplicadas", "Rejeitadas", "Pendentes", "Taxa Aplic. (%)"],
        records=frente_records,
    )

    reason_records = [
        [
            _cell_str(str(item.get("motivo") or ""), valign="MIDDLE"),
            _cell_num(int(item.get("count") or 0), fg_hex="B91C1C", bold=True),
        ]
        for item in top_reasons[:10]
    ]
    reasons_bounds = _metrics_table_spec(
        rows_out,
        merges,
        borders,
        section_title="Top Motivos de Rejeição",
        headers=["Motivo", "Quantidade"],
        records=reason_records,
    )

    status_records = [
        [_cell_str("Aplicadas", fg_hex="15803D", bold=True, valign="MIDDLE"), _cell_num(aplicadas)],
        [_cell_str("Rejeitadas", fg_hex="B91C1C", bold=True, valign="MIDDLE"), _cell_num(rejeitadas)],
        [_cell_str("Pendentes / Externas", fg_hex="B45309", bold=True, valign="MIDDLE"), _cell_num(pendentes)],
    ]
    status_bounds = _metrics_table_spec(
        rows_out,
        merges,
        borders,
        section_title="Distribuição de Status",
        headers=["Status", "Quantidade"],
        records=status_records,
    )

    weeks_tail = por_semana[-12:]
    timeline_records = [
        [
            _cell_str(str(w.get("semana") or w.get("inicio") or ""), bold=True, valign="MIDDLE"),
            _cell_num(int(w.get("total") or 0)),
            _cell_num(int(w.get("aplicadas") or 0), fg_hex="15803D"),
            _cell_num(int(w.get("rejeitadas") or 0), fg_hex="B91C1C"),
            _cell_num(int(w.get("pendentes") or 0), fg_hex="B45309"),
        ]
        for w in weeks_tail
    ]
    timeline_bounds = _metrics_table_spec(
        rows_out,
        merges,
        borders,
        section_title="Evolução Semanal",
        headers=["Semana", "Total", "Aplicadas", "Rejeitadas", "Pendentes"],
        records=timeline_records,
    )

    conn_records = [
        [
            _cell_str(str(src), bold=True, valign="MIDDLE"),
            _cell_num(int(ch.get("runs") or 0)),
            _cell_num(int(ch.get("ok") or 0), fg_hex="15803D"),
            _cell_num(int(ch.get("partial") or 0) + int(ch.get("error") or 0), fg_hex="B91C1C"),
            _cell_num(int(ch.get("total_raw") or 0)),
            _cell_num(int(ch.get("avg_duration_ms") or 0)),
        ]
        for src, ch in sorted(connectors_health.items(), key=lambda it: it[0])
    ]
    _metrics_table_spec(
        rows_out,
        merges,
        borders,
        section_title="Saúde dos Conectores",
        headers=["Conector", "Execuções", "OK", "Parcial/Erro", "Brutas", "Média (ms)"],
        records=conn_records,
    )

    stage_records = [
        [
            _cell_str(str(stg), bold=True, valign="MIDDLE"),
            _cell_num(int(cnt)),
            _cell_num(
                round(int(cnt) / max(1, aplicadas), 4) if aplicadas else 0.0,
                num_type="PERCENT",
                num_pattern="0.0%",
            ),
        ]
        for stg, cnt in por_estagio.items()
    ]
    _metrics_table_spec(
        rows_out,
        merges,
        borders,
        section_title="Funil Pós-Aplicação",
        headers=["Estágio", "Vagas", "% Aplicadas"],
        records=stage_records,
    )

    chart_reqs, charts_bottom_row = _build_metrics_charts(
        sid,
        total=total,
        status_bounds=status_bounds,
        origem_bounds=origem_bounds,
        frente_bounds=frente_bounds,
        reasons_bounds=reasons_bounds,
        timeline_bounds=timeline_bounds,
        has_origem=bool(by_origem),
        has_frente=bool(by_frente),
        has_reasons=bool(top_reasons),
        has_timeline=bool(weeks_tail),
    )
    target_rows = max(len(rows_out) + 2, charts_bottom_row + 2, 38)
    requests.append({
        "updateSheetProperties": {
            "properties": {
                "sheetId": sid,
                "gridProperties": {
                    "rowCount": target_rows,
                    "columnCount": target_cols,
                    "frozenRowCount": 0,
                    "hideGridlines": True,
                },
            },
            "fields": "gridProperties(rowCount,columnCount,frozenRowCount,hideGridlines)",
        }
    })
    requests.append({
        "updateCells": {
            "rows": [{"values": r} for r in rows_out],
            "fields": "userEnteredValue,userEnteredFormat",
            "start": {"sheetId": sid, "rowIndex": 0, "columnIndex": 0},
        }
    })

    for r0, r1, c0, c1 in merges:
        requests.append({
            "mergeCells": {
                "range": {"sheetId": sid, "startRowIndex": r0, "endRowIndex": r1, "startColumnIndex": c0, "endColumnIndex": c1},
                "mergeType": "MERGE_ALL",
            }
        })

    # Linha divisória sutil no topo + bordas dos cards e tabelas
    requests.append({
        "updateBorders": {
            "range": {"sheetId": sid, "startRowIndex": 0, "endRowIndex": 1, "startColumnIndex": 0, "endColumnIndex": target_cols},
            "bottom": _border_spec("CBD5E1", "SOLID"),
        }
    })
    for r0, r1, c0, c1, border_hex, top_accent in borders:
        thin = _border_spec(border_hex, "SOLID")
        top_b = _border_spec(top_accent, "SOLID_MEDIUM") if top_accent else thin
        border_req: dict[str, Any] = {
            "range": {"sheetId": sid, "startRowIndex": r0, "endRowIndex": r1, "startColumnIndex": c0, "endColumnIndex": c1},
            "top": top_b,
            "bottom": thin,
            "left": thin,
            "right": thin,
        }
        if not top_accent:
            border_req["innerHorizontal"] = _border_spec("E2E8F0", "SOLID")
            border_req["innerVertical"] = _border_spec("E2E8F0", "SOLID")
        requests.append({"updateBorders": border_req})

    # Larguras e alturas
    col_widths = [220, 95, 95, 95, 95, 115, 24, 108, 108, 108, 108, 108, 108, 108, 108]
    for c_idx, px in enumerate(col_widths):
        requests.append({
            "updateDimensionProperties": {
                "range": {"sheetId": sid, "dimension": "COLUMNS", "startIndex": c_idx, "endIndex": c_idx + 1},
                "properties": {"pixelSize": px},
                "fields": "pixelSize",
            }
        })
    row_heights = [36, 12, 22, 38, 22, 16]
    for r_idx, px in enumerate(row_heights):
        requests.append({
            "updateDimensionProperties": {
                "range": {"sheetId": sid, "dimension": "ROWS", "startIndex": r_idx, "endIndex": r_idx + 1},
                "properties": {"pixelSize": px},
                "fields": "pixelSize",
            }
        })
    requests.append({
        "updateDimensionProperties": {
            "range": {"sheetId": sid, "dimension": "ROWS", "startIndex": 6, "endIndex": target_rows},
            "properties": {"pixelSize": 24},
            "fields": "pixelSize",
        }
    })

    # 4) Gráficos nativos à direita (H+)
    requests.extend(chart_reqs)
    return requests


def _ensure_tabs(spreadsheet_id: str, account: str, *, include_metrics: bool = False) -> tuple[dict[str, dict], dict]:
    info = _run_gsheets(["readonly", "info", spreadsheet_id, "--json"], account)
    sheets = info.get("sheets", []) if isinstance(info, dict) else []
    by_title = {s["properties"]["title"]: s["properties"] for s in sheets}

    requests: list[dict] = []
    if TAB_PENDENTES not in by_title and len(sheets) == 1:
        first_prop = sheets[0]["properties"]
        first_sid = first_prop.get("sheetId", 0)
        requests.append({
            "updateSheetProperties": {
                "properties": {"sheetId": first_sid, "title": TAB_PENDENTES},
                "fields": "title",
            }
        })
        by_title[TAB_PENDENTES] = first_prop

    required_tabs = [TAB_PENDENTES, TAB_HISTORICO, TAB_REJEITADAS, TAB_LEGENDA]
    if include_metrics:
        required_tabs.append(TAB_METRICAS)

    for idx, title in enumerate(required_tabs):
        if title not in by_title:
            requests.append({
                "addSheet": {
                    "properties": {"title": title, "index": idx}
                }
            })

    if requests:
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
            json.dump({"requests": requests}, tf, ensure_ascii=False)
            tmp_path = tf.name
        try:
            _run_gsheets(["mutate", "raw-batch", spreadsheet_id, "-f", tmp_path, "--json"], account)
        finally:
            Path(tmp_path).unlink(missing_ok=True)
        info = _run_gsheets(["readonly", "info", spreadsheet_id, "--json"], account)
        sheets = info.get("sheets", []) if isinstance(info, dict) else []
        by_title = {s["properties"]["title"]: s["properties"] for s in sheets}

    return by_title, (info if isinstance(info, dict) else {})


def export_rejection_feedback(vagas: dict) -> list[dict]:
    """Exporta todas as vagas rejeitadas e seus motivos para orientar a triagem das próximas buscas."""
    rejeitadas = []
    for jid, v in vagas.items():
        if v.get("Status") == "Rejeitado" or v.get("Rejeitado") is True:
            rejeitadas.append({
                "job_id": jid,
                "data": tracker.format_date_br(v.get("Data", "")),
                "frente": v.get("Frente", ""),
                "empresa": v.get("Nome da Empresa", ""),
                "cargo": v.get("Cargo", ""),
                "localidade": v.get("Localidade / Modelo", ""),
                "motivo_rejeicao": (v.get("Motivo da Rejeição") or "").strip(),
                "descricao_resumida": v.get("Descrição Resumida", ""),
            })
    rejeitadas.sort(key=lambda r: (tracker.date_sort_key(r.get("data", "")), r.get("empresa", "")), reverse=True)
    payload = {
        "instrucao": "Use os motivos abaixo para evitar vagas similares (mesmo padrão de cargo, requisito, localidade, salário, setor ou empresa) nas próximas triagens e candidaturas.",
        "total_rejeitadas": len(rejeitadas),
        "rejeicoes": rejeitadas,
    }
    common.atomic_write_json(common.FEEDBACK_PATH, payload)
    return rejeitadas


def _parse_read_all(raw: dict | list | str) -> dict[str, list]:
    """Interpreta a saída de `gsheets readonly read-all --json` (JSON único ou blocos `--- Aba ---`)."""
    if isinstance(raw, dict):
        if isinstance(raw.get("sheets"), dict):
            return raw["sheets"]
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return {}

    sheets_data: dict[str, list] = {}
    parts = re.split(r"(?m)^--- (.+?) ---\s*$", raw)
    for i in range(1, len(parts), 2):
        tab_name = parts[i].strip()
        body = parts[i + 1].strip()
        if not body or body.lower() in ("null", "(empty)"):
            sheets_data[tab_name] = []
            continue
        try:
            parsed = json.loads(body)
            sheets_data[tab_name] = parsed if isinstance(parsed, list) else []
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"Falha ao interpretar aba '{tab_name}' de read-all: {exc}") from exc

    if not sheets_data:
        raise RuntimeError("Saída inesperada de `gsheets readonly read-all --json`: nenhuma aba identificada.")
    return sheets_data


def _revert_pending_status(vaga: dict, sheet_status: str) -> str:
    st_low = sheet_status.strip().lower()
    if st_low == "não aplicado (externo)":
        return "Não Aplicado (Externo)"
    if st_low == "pendente - ação manual":
        return "Pendente - Ação Manual"
    tipo = str(vaga.get("Tipo de Candidatura") or "").lower()
    if "easy apply" in tipo:
        return "Pendente - Ação Manual"
    return "Não Aplicado (Externo)"


def pull_updates(spreadsheet_id: str, account: str, *, no_export: bool = False) -> dict:
    """Lê alterações feitas pelo usuário no Google Sheets (incluindo Observações e reversões) e reflete localmente."""
    raw = _run_gsheets(["readonly", "read-all", spreadsheet_id, "--json"], account)
    sheets_data = _parse_read_all(raw)

    data = tracker.load_historico()
    vagas = data.get("vagas", {})
    by_link = {
        str(v.get("Link da Vaga") or "").strip(): jid
        for jid, v in vagas.items()
        if str(v.get("Link da Vaga") or "").strip()
    }
    updated_applied = 0
    updated_rejected = 0
    updated_reasons = 0
    updated_obs = 0
    updated_stages = 0
    reverted_count = 0
    updated_ids: list[str] = []

    tab_priority = {TAB_PENDENTES: 1, TAB_HISTORICO: 2, TAB_REJEITADAS: 3}
    resolved_by_jid: dict[str, dict[str, Any]] = {}

    for tab_name in (TAB_PENDENTES, TAB_HISTORICO, TAB_REJEITADAS):
        rows = sheets_data.get(tab_name) or []
        if len(rows) < 2:
            continue
        headers = [str(h).strip() for h in rows[0]]
        col_idx = {name: i for i, name in enumerate(headers)}
        idx_done = col_idx.get("Concluído", 0)
        idx_rej = col_idx.get("Rejeitado", -1)
        idx_status = col_idx.get("Status", 9 if idx_rej >= 0 else 8)
        idx_link = col_idx.get("Link da Vaga", 13 if idx_rej >= 0 else 12)
        idx_empresa = col_idx.get("Nome da Empresa", 4 if idx_rej >= 0 else 3)
        idx_cargo = col_idx.get("Cargo", 5 if idx_rej >= 0 else 4)
        idx_obs = col_idx.get("Observações", -1)
        idx_motivo = col_idx.get("Motivo da Rejeição", -1)
        idx_job_id = col_idx.get("Job ID", -1)
        idx_estagio = col_idx.get("Estágio", -1)

        for r in rows[1:]:
            if not r:
                continue
            sheet_jid = str(r[idx_job_id]).strip() if (0 <= idx_job_id < len(r)) else ""
            link = str(r[idx_link]).strip() if idx_link < len(r) else ""
            empresa = str(r[idx_empresa]).strip() if idx_empresa < len(r) else ""
            cargo = str(r[idx_cargo]).strip() if idx_cargo < len(r) else ""
            if not sheet_jid and not link and not empresa:
                continue

            jid = sheet_jid if (sheet_jid and sheet_jid in vagas) else tracker.extract_job_id(link, empresa, cargo)
            if jid not in vagas and link in by_link:
                jid = by_link[link]
            if jid not in vagas:
                continue

            done_val = str(r[idx_done]).strip().upper() if idx_done < len(r) else ""
            rej_val = str(r[idx_rej]).strip().upper() if (0 <= idx_rej < len(r)) else ""
            status_val = str(r[idx_status]).strip() if idx_status < len(r) else ""
            obs_val = str(r[idx_obs]).strip() if (0 <= idx_obs < len(r)) else ""
            motivo_val = str(r[idx_motivo]).strip() if (0 <= idx_motivo < len(r)) else ""
            estagio_val = str(r[idx_estagio]).strip() if (0 <= idx_estagio < len(r)) else ""

            is_rejected = (tab_name == TAB_REJEITADAS) or (rej_val == "TRUE") or (status_val.lower() == "rejeitado")
            is_done = (not is_rejected) and ((tab_name == TAB_HISTORICO) or (done_val == "TRUE") or (status_val.lower() == "aplicado"))
            prio = tab_priority.get(tab_name, 0) + (10 if (is_rejected or is_done) else 0)

            prev_entry = resolved_by_jid.get(jid)
            if prev_entry is None:
                resolved_by_jid[jid] = {
                    "prio": prio,
                    "tab_name": tab_name,
                    "is_rejected": is_rejected,
                    "is_done": is_done,
                    "status_val": status_val,
                    "obs_val": obs_val,
                    "motivo_val": motivo_val,
                    "estagio_val": estagio_val,
                }
            else:
                if prio >= prev_entry["prio"]:
                    merged_obs = obs_val or prev_entry["obs_val"]
                    merged_motivo = motivo_val or prev_entry["motivo_val"]
                    merged_estagio = estagio_val or prev_entry["estagio_val"]
                    resolved_by_jid[jid] = {
                        "prio": prio,
                        "tab_name": tab_name,
                        "is_rejected": is_rejected,
                        "is_done": is_done,
                        "status_val": status_val,
                        "obs_val": merged_obs,
                        "motivo_val": merged_motivo,
                        "estagio_val": merged_estagio,
                    }
                else:
                    if not prev_entry["obs_val"] and obs_val:
                        prev_entry["obs_val"] = obs_val
                    if not prev_entry["motivo_val"] and motivo_val:
                        prev_entry["motivo_val"] = motivo_val
                    if not prev_entry["estagio_val"] and estagio_val:
                        prev_entry["estagio_val"] = estagio_val

    for jid, entry in resolved_by_jid.items():
        tab_name = entry["tab_name"]
        is_rejected = entry["is_rejected"]
        is_done = entry["is_done"]
        status_val = entry["status_val"]
        obs_val = entry["obs_val"]
        motivo_val = entry["motivo_val"]
        estagio_val = entry["estagio_val"]

        if obs_val and obs_val != (vagas[jid].get("Observações") or "").strip():
            vagas[jid]["Observações"] = obs_val
            updated_obs += 1
            if jid not in updated_ids:
                updated_ids.append(jid)

        if estagio_val and estagio_val != (vagas[jid].get("Estágio") or "").strip():
            vagas[jid]["Estágio"] = estagio_val
            updated_stages += 1
            if jid not in updated_ids:
                updated_ids.append(jid)

        if is_rejected:
            changed = False
            if vagas[jid].get("Status") != "Rejeitado":
                vagas[jid]["Status"] = "Rejeitado"
                vagas[jid]["Concluído"] = False
                vagas[jid]["Rejeitado"] = True
                obs = (vagas[jid].get("Observações") or "").strip()
                nota = "Marcada como rejeitada pelo candidato no Google Sheets."
                if nota not in obs:
                    vagas[jid]["Observações"] = f"{obs} {nota}".strip()
                updated_rejected += 1
                changed = True
            if motivo_val and motivo_val != (vagas[jid].get("Motivo da Rejeição") or "").strip():
                vagas[jid]["Motivo da Rejeição"] = motivo_val
                updated_reasons += 1
                changed = True
            if changed and jid not in updated_ids:
                updated_ids.append(jid)
        elif is_done:
            if vagas[jid].get("Status") != "Aplicado":
                vagas[jid]["Status"] = "Aplicado"
                vagas[jid]["Concluído"] = True
                vagas[jid]["Rejeitado"] = False
                obs = (vagas[jid].get("Observações") or "").strip()
                nota = "Marcada como concluída pelo candidato no Google Sheets."
                if nota not in obs:
                    vagas[jid]["Observações"] = f"{obs} {nota}".strip()
                updated_applied += 1
                if jid not in updated_ids:
                    updated_ids.append(jid)
        elif tab_name == TAB_PENDENTES and vagas[jid].get("Status") in ("Aplicado", "Rejeitado"):
            prev_status = vagas[jid].get("Status")
            vagas[jid]["Status"] = _revert_pending_status(vagas[jid], status_val)
            vagas[jid]["Concluído"] = False
            vagas[jid]["Rejeitado"] = False
            if prev_status == "Rejeitado":
                vagas[jid]["Motivo da Rejeição"] = ""
            reverted_count += 1
            if jid not in updated_ids:
                updated_ids.append(jid)

    if updated_applied + updated_rejected + updated_reasons + updated_obs + updated_stages + reverted_count > 0:
        tracker.save_historico(data)
        if not no_export:
            tracker.export_tables(data)

    rejeitadas = export_rejection_feedback(vagas)
    com_motivo = [r for r in rejeitadas if r.get("motivo_rejeicao")]

    return {
        "pulled_completed": updated_applied,
        "pulled_rejected": updated_rejected,
        "updated_reasons": updated_reasons,
        "updated_observations": updated_obs,
        "updated_stages": updated_stages,
        "reverted_status": reverted_count,
        "updated_job_ids": updated_ids,
        "active_rejections_count": len(rejeitadas),
        "active_rejection_reasons_count": len(com_motivo),
        "feedback_file": str(common.FEEDBACK_PATH),
    }


def _desired_display_tuple(r: dict, perfil: dict) -> tuple[str, ...]:
    st = str(r.get("Status") or "")
    concluido = bool(r.get("Concluído")) if "Concluído" in r else (st == "Aplicado")
    rejeitado = bool(r.get("Rejeitado")) if "Rejeitado" in r else (st == "Rejeitado")
    raw_pdf = str(r.get("Currículo Personalizado (PDF)") or "").strip()
    if raw_pdf.endswith(".pdf"):
        pdf_label, _ = common.build_pdf_download_url(raw_pdf, perfil, job=r)
    else:
        pdf_label = raw_pdf
    origem_val = (
        str(r.get("Origem") or "").strip()
        or tracker.infer_origem(
            str(r.get("Tipo de Candidatura") or ""),
            str(r.get("Link da Vaga") or ""),
            str(r.get("Observações") or ""),
        )
    )
    vals: list[str] = []
    for col in SHEET_COLUMNS:
        if col == "Concluído":
            vals.append("TRUE" if concluido else "FALSE")
        elif col == "Rejeitado":
            vals.append("TRUE" if rejeitado else "FALSE")
        elif col == "Data":
            vals.append(tracker.format_date_br(str(r.get("Data") or "")))
        elif col == "Currículo Personalizado (PDF)":
            vals.append(pdf_label)
        elif col == "Origem":
            vals.append(origem_val)
        elif col == "Job ID":
            vals.append(_row_job_id(r))
        elif col == "Estágio":
            vals.append(str(r.get("Estágio") or "").strip() or ("Aguardando" if st == "Aplicado" else ""))
        else:
            vals.append(str(r.get(col) or "").strip())
    return tuple(vals)


def _normalize_existing_row(raw_row: list[Any]) -> tuple[str, ...]:
    vals: list[str] = []
    for idx in range(len(SHEET_COLUMNS)):
        cell = raw_row[idx] if idx < len(raw_row) else ""
        if idx in (0, 1):
            b = str(cell or "").strip().upper()
            vals.append("TRUE" if b == "TRUE" else "FALSE")
        else:
            vals.append(str(cell or "").strip())
    return tuple(vals)


def _append_tab_formatting_requests(
    requests: list[dict],
    sid: int,
    row_count: int,
    target_cols: int,
    perfil: dict,
    *,
    is_job_tab: bool,
    tab_title: str = "",
) -> None:
    if not is_job_tab:
        return
    requests.append({
        "updateDimensionProperties": {
            "range": {
                "sheetId": sid,
                "dimension": "COLUMNS",
                "startIndex": COL_JOB_ID_IDX,
                "endIndex": COL_JOB_ID_IDX + 1,
            },
            "properties": {"hiddenByUser": True},
            "fields": "hiddenByUser",
        }
    })
    if row_count > 1:
        requests.append({
            "setDataValidation": {
                "range": {"sheetId": sid, "startRowIndex": 1, "endRowIndex": row_count, "startColumnIndex": 0, "endColumnIndex": 2},
                "rule": {"condition": {"type": "BOOLEAN"}, "strict": True, "showCustomUi": True},
            }
        })
        reasons = _rejection_reasons(perfil)
        requests.append({
            "setDataValidation": {
                "range": {
                    "sheetId": sid,
                    "startRowIndex": 1,
                    "endRowIndex": row_count,
                    "startColumnIndex": COL_MOTIVO_IDX,
                    "endColumnIndex": COL_MOTIVO_IDX + 1,
                },
                "rule": {
                    "condition": {
                        "type": "ONE_OF_LIST",
                        "values": [{"userEnteredValue": r} for r in reasons],
                    },
                    "strict": False,
                    "showCustomUi": True,
                },
            }
        })
        if tab_title == TAB_HISTORICO:
            requests.append({
                "setDataValidation": {
                    "range": {
                        "sheetId": sid,
                        "startRowIndex": 1,
                        "endRowIndex": row_count,
                        "startColumnIndex": COL_ESTAGIO_IDX,
                        "endColumnIndex": COL_ESTAGIO_IDX + 1,
                    },
                    "rule": {
                        "condition": {
                            "type": "ONE_OF_LIST",
                            "values": [{"userEnteredValue": s} for s in POST_APPLY_STAGES],
                        },
                        "strict": False,
                        "showCustomUi": True,
                    },
                }
            })
        requests.append({
            "setBasicFilter": {
                "filter": {
                    "range": {"sheetId": sid, "startRowIndex": 0, "endRowIndex": row_count, "startColumnIndex": 0, "endColumnIndex": target_cols}
                }
            }
        })


def _build_incremental_tab_requests(
    sheet_id: int,
    existing_sheet_rows: list[list[Any]],
    desired_rows: list[dict],
    perfil: dict,
    *,
    tab_title: str = "",
    grid_col_count: int | None = None,
) -> tuple[list[dict], dict[str, Any]]:
    """Gera requests incrementais na ordem estrita: migração opcional + (a) updateCells, (b) deleteDimension DESC, (c) appendCells."""
    existing_col_count = len(existing_sheet_rows[0]) if existing_sheet_rows else 0
    needs_col_migration = existing_col_count < len(SHEET_COLUMNS) or (
        grid_col_count is not None and grid_col_count < len(SHEET_COLUMNS)
    )

    desired_by_id: dict[str, dict] = {_row_job_id(r): r for r in desired_rows}
    seen_existing: set[str] = set()
    updates: list[tuple[int, dict]] = []
    deletes: list[int] = []

    for row_idx_0 in range(1, len(existing_sheet_rows)):
        raw_row = existing_sheet_rows[row_idx_0]
        if not raw_row:
            deletes.append(row_idx_0)
            continue
        jid = str(raw_row[COL_JOB_ID_IDX]).strip() if COL_JOB_ID_IDX < len(raw_row) else ""
        if not jid or jid in seen_existing or jid not in desired_by_id:
            deletes.append(row_idx_0)
            continue
        seen_existing.add(jid)
        target_row = desired_by_id[jid]
        if _normalize_existing_row(raw_row) != _desired_display_tuple(target_row, perfil):
            updates.append((row_idx_0, target_row))

    inserts = [r for r in desired_rows if _row_job_id(r) not in seen_existing]

    requests: list[dict] = []
    if needs_col_migration:
        if grid_col_count is None or grid_col_count < len(SHEET_COLUMNS):
            requests.append({
                "updateSheetProperties": {
                    "properties": {
                        "sheetId": sheet_id,
                        "gridProperties": {"columnCount": len(SHEET_COLUMNS)},
                    },
                    "fields": "gridProperties.columnCount",
                }
            })
        requests.append({
            "updateCells": {
                "rows": [
                    {
                        "values": [
                            _cell_str(SHEET_COLUMNS[COL_ESTAGIO_IDX], bg_hex="164E78", fg_hex="FFFFFF", bold=True, wrap=True, halign="CENTER")
                        ]
                    }
                ],
                "fields": "userEnteredValue,userEnteredFormat",
                "start": {"sheetId": sheet_id, "rowIndex": 0, "columnIndex": COL_ESTAGIO_IDX},
            }
        })
        requests.append({
            "updateDimensionProperties": {
                "range": {
                    "sheetId": sheet_id,
                    "dimension": "COLUMNS",
                    "startIndex": COL_ESTAGIO_IDX,
                    "endIndex": COL_ESTAGIO_IDX + 1,
                },
                "properties": {"pixelSize": COL_WIDTHS_PX[COL_ESTAGIO_IDX]},
                "fields": "pixelSize",
            }
        })

    # (a) updateCells usando índices atuais antes de qualquer exclusão
    for row_idx_0, target_row in updates:
        requests.append({
            "updateCells": {
                "rows": [_build_single_sheet_row(target_row, perfil)],
                "fields": "userEnteredValue,userEnteredFormat",
                "start": {"sheetId": sheet_id, "rowIndex": row_idx_0, "columnIndex": 0},
            }
        })

    # (b) deleteDimension estritamente de baixo para cima (índice decrescente)
    for row_idx_0 in sorted(deletes, reverse=True):
        requests.append({
            "deleteDimension": {
                "range": {
                    "sheetId": sheet_id,
                    "dimension": "ROWS",
                    "startIndex": row_idx_0,
                    "endIndex": row_idx_0 + 1,
                }
            }
        })

    # (c) appendCells para novas linhas
    if inserts:
        requests.append({
            "appendCells": {
                "sheetId": sheet_id,
                "rows": [_build_single_sheet_row(r, perfil) for r in inserts],
                "fields": "userEnteredValue,userEnteredFormat",
            }
        })

    final_row_count = 1 + len(desired_rows)
    if requests or needs_col_migration:
        _append_tab_formatting_requests(
            requests,
            sheet_id,
            final_row_count,
            len(SHEET_COLUMNS),
            perfil,
            is_job_tab=True,
            tab_title=tab_title,
        )

    stats_out: dict[str, Any] = {
        "updated": len(updates),
        "deleted": len(deletes),
        "inserted": len(inserts),
    }
    if needs_col_migration:
        stats_out["migrated_columns"] = True
    return requests, stats_out


def _supports_incremental_tab(existing_rows: list[list[Any]]) -> bool:
    if not existing_rows:
        return False
    headers = [str(h).strip() for h in existing_rows[0]]
    return len(headers) >= (COL_JOB_ID_IDX + 1) and headers[COL_JOB_ID_IDX] == "Job ID"


def push_all(
    spreadsheet_id: str,
    account: str,
    perfil: dict,
    *,
    full_rebuild: bool = False,
    with_metrics: bool = False,
) -> dict:
    """Sincroniza a base local para o Google Sheets (modo incremental por Job ID quando compatível)."""
    include_metrics = bool(with_metrics or perfil.get("google_sheets", {}).get("aba_metricas") is True)
    by_title, info_full = _ensure_tabs(spreadsheet_id, account, include_metrics=include_metrics)
    data = tracker.load_historico()
    all_rows = list(data.get("vagas", {}).values())
    all_rows.sort(key=lambda r: (tracker.date_sort_key(r.get("Data", "")), r.get("Nome da Empresa", "")), reverse=True)

    pendentes = [r for r in all_rows if r.get("Status") not in ("Aplicado", "Rejeitado")]
    historico = [r for r in all_rows if r.get("Status") == "Aplicado"]
    rejeitadas = [r for r in all_rows if r.get("Status") == "Rejeitado"]

    existing_tabs: dict[str, list[Any]] = {}
    if not full_rebuild:
        last_read_err: Exception | None = None
        for _attempt in range(2):
            try:
                raw_existing = _run_gsheets(["readonly", "read-all", spreadsheet_id, "--json"], account)
                existing_tabs = _parse_read_all(raw_existing) if raw_existing else {}
                last_read_err = None
                break
            except Exception as exc:
                last_read_err = exc
        if last_read_err is not None:
            raise RuntimeError(
                f"Falha ao ler estado atual da planilha ({spreadsheet_id}) para sync incremental; "
                f"abortei para evitar reconstrução destrutiva (use --full-rebuild se intencional): {last_read_err}"
            ) from last_read_err

    requests: list[dict] = []
    incremental_summary: dict[str, Any] = {}

    def add_full_rebuild_tab_requests(title: str, grid_rows: list[dict], is_job_tab: bool) -> None:
        prop = by_title[title]
        sid = prop.get("sheetId", 0)
        cur_rows = prop.get("gridProperties", {}).get("rowCount", 1000)
        cur_cols = prop.get("gridProperties", {}).get("columnCount", 26)
        target_cols = len(SHEET_COLUMNS) if is_job_tab else 3
        target_rows = max(len(grid_rows) + (20 if is_job_tab else 2), 10)

        requests.append({
            "updateCells": {
                "range": {"sheetId": sid, "startRowIndex": 0, "endRowIndex": cur_rows, "startColumnIndex": 0, "endColumnIndex": cur_cols},
                "fields": "userEnteredValue,userEnteredFormat,dataValidation",
            }
        })
        requests.append({
            "updateSheetProperties": {
                "properties": {
                    "sheetId": sid,
                    "gridProperties": {"rowCount": target_rows, "columnCount": target_cols, "frozenRowCount": 1},
                },
                "fields": "gridProperties(rowCount,columnCount,frozenRowCount)",
            }
        })
        requests.append({
            "updateCells": {
                "rows": grid_rows,
                "fields": "userEnteredValue,userEnteredFormat",
                "start": {"sheetId": sid, "rowIndex": 0, "columnIndex": 0},
            }
        })

        widths = COL_WIDTHS_PX if is_job_tab else [140, 260, 560]
        for c_idx, px in enumerate(widths):
            requests.append({
                "updateDimensionProperties": {
                    "range": {"sheetId": sid, "dimension": "COLUMNS", "startIndex": c_idx, "endIndex": c_idx + 1},
                    "properties": {"pixelSize": px},
                    "fields": "pixelSize",
                }
            })

        _append_tab_formatting_requests(requests, sid, len(grid_rows), target_cols, perfil, is_job_tab=is_job_tab, tab_title=title)

        if title == TAB_PENDENTES:
            requests.append({
                "addConditionalFormatRule": {
                    "index": 0,
                    "rule": {
                        "ranges": [{"sheetId": sid, "startRowIndex": 1, "endRowIndex": target_rows, "startColumnIndex": 0, "endColumnIndex": target_cols}],
                        "booleanRule": {
                            "condition": {"type": "CUSTOM_FORMULA", "values": [{"userEnteredValue": "=$B2=TRUE"}]},
                            "format": {
                                "backgroundColor": _hex_to_rgb("FFCDD2"),
                                "textFormat": {"foregroundColor": _hex_to_rgb("B71C1C"), "bold": True},
                            },
                        },
                    },
                }
            })
            requests.append({
                "addConditionalFormatRule": {
                    "index": 1,
                    "rule": {
                        "ranges": [{"sheetId": sid, "startRowIndex": 1, "endRowIndex": target_rows, "startColumnIndex": 0, "endColumnIndex": target_cols}],
                        "booleanRule": {
                            "condition": {"type": "CUSTOM_FORMULA", "values": [{"userEnteredValue": "=$A2=TRUE"}]},
                            "format": {
                                "backgroundColor": _hex_to_rgb("C8E6C9"),
                                "textFormat": {"foregroundColor": _hex_to_rgb("1B5E20"), "bold": True},
                            },
                        },
                    },
                }
            })

    rebuilt_tabs: set[str] = set()
    for title, row_list in (
        (TAB_PENDENTES, pendentes),
        (TAB_HISTORICO, historico),
        (TAB_REJEITADAS, rejeitadas),
    ):
        existing_rows = existing_tabs.get(title) or []
        if not full_rebuild and _supports_incremental_tab(existing_rows):
            sid = by_title[title].get("sheetId", 0)
            grid_cols = int(by_title[title].get("gridProperties", {}).get("columnCount") or 0)
            inc_reqs, inc_stats = _build_incremental_tab_requests(
                sid,
                existing_rows,
                row_list,
                perfil,
                tab_title=title,
                grid_col_count=grid_cols,
            )
            requests.extend(inc_reqs)
            incremental_summary[title] = {"mode": "incremental", **inc_stats}
        else:
            rebuilt_tabs.add(title)
            add_full_rebuild_tab_requests(title, _build_sheet_rows(row_list, perfil), is_job_tab=True)
            incremental_summary[title] = {"mode": "rebuild", "rows": len(row_list)}

    add_full_rebuild_tab_requests(TAB_LEGENDA, _build_legend_rows(), is_job_tab=False)
    if include_metrics and TAB_METRICAS in by_title:
        metrics_info: dict[str, Any] = next(
            (s for s in info_full.get("sheets", []) if s.get("properties", {}).get("title") == TAB_METRICAS),
            {},
        )
        sid_met = int(by_title[TAB_METRICAS].get("sheetId", 0))
        requests.extend(_build_metrics_dashboard_requests(sid_met, metrics_info, data, perfil))

    if rebuilt_tabs:
        cf_del_reqs: list[dict] = []
        for tab_name in rebuilt_tabs:
            tab_info: dict[str, Any] = next(
                (s for s in info_full.get("sheets", []) if s.get("properties", {}).get("title") == tab_name),
                {},
            )
            old_cf_count = len(tab_info.get("conditionalFormats", []))
            if old_cf_count:
                sid_tab = by_title[tab_name].get("sheetId", 0)
                cf_del_reqs.extend(
                    {"deleteConditionalFormatRule": {"sheetId": sid_tab, "index": 0}}
                    for _ in range(old_cf_count)
                )
        if cf_del_reqs:
            add_indices = [i for i, req in enumerate(requests) if "addConditionalFormatRule" in req]
            insert_pos = add_indices[0] if add_indices else len(requests)
            requests[insert_pos:insert_pos] = cf_del_reqs

    if requests:
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
            json.dump({"requests": requests}, tf, ensure_ascii=False)
            tmp_path = tf.name
        try:
            _run_gsheets(["mutate", "raw-batch", spreadsheet_id, "-f", tmp_path, "--json"], account)
        finally:
            Path(tmp_path).unlink(missing_ok=True)

    return {
        "pushed": True,
        "pendentes_count": len(pendentes),
        "historico_count": len(historico),
        "rejeitadas_count": len(rejeitadas),
        "sync_modes": incremental_summary,
        "spreadsheet_id": spreadsheet_id,
    }


def cmd_init(perfil: dict, account: str, *, with_metrics: bool = False) -> None:
    gs_cfg = perfil.get("google_sheets", {})
    spreadsheet_id = (gs_cfg.get("spreadsheet_id") or "").strip()
    cand_name = str(perfil.get("candidato", {}).get("nome") or "Candidato").strip()
    title = str(gs_cfg.get("titulo_planilha") or f"Vagas LinkedIn - {cand_name}").strip()
    raw_dest = str(gs_cfg.get("compartilhado_com") or perfil.get("candidato", {}).get("email") or "").strip()
    dest_email = "" if common.is_placeholder(raw_dest) else raw_dest
    spreadsheet_url = str(gs_cfg.get("spreadsheet_url") or "").strip()

    if not spreadsheet_id:
        created = _run_gsheets(["mutate", "create", "--title", title, "--json"], account)
        if isinstance(created, dict):
            spreadsheet_id = created.get("spreadsheetId") or created.get("id") or ""
            spreadsheet_url = created.get("spreadsheetUrl") or created.get("url") or ""
        if not spreadsheet_id:
            found = _run_gsheets(["readonly", "list", title, "--json"], account)
            if isinstance(found, list) and found:
                spreadsheet_id = found[0]["id"]
        spreadsheet_url = spreadsheet_url or f"https://docs.google.com/spreadsheets/d/{spreadsheet_id}/edit"
        perfil["google_sheets"] = {
            "habilitado": True,
            "conta_google": gs_cfg.get("conta_google", ""),
            "titulo_planilha": title,
            "spreadsheet_id": spreadsheet_id,
            "spreadsheet_url": spreadsheet_url,
            "compartilhado_com": dest_email,
        }
        common.save_perfil(perfil)
        if dest_email and (not account or dest_email.lower() != account.lower()):
            _run_gsheets(["mutate", "share", spreadsheet_id, "--email", dest_email, "--role", "writer"], account)

    res = push_all(spreadsheet_id, account, perfil, full_rebuild=True, with_metrics=with_metrics)
    res["spreadsheet_url"] = perfil["google_sheets"].get("spreadsheet_url") or f"https://docs.google.com/spreadsheets/d/{spreadsheet_id}/edit"
    res["shared_with"] = dest_email
    print(json.dumps(res, ensure_ascii=False))


def main() -> None:
    parser = argparse.ArgumentParser(description="Sincronização com Google Sheets")
    parser.add_argument("action", choices=["init", "pull", "push"], help="Ação de sincronização")
    parser.add_argument("--no-export", action="store_true", help="No pull, não regera XLSX/CSV locais")
    parser.add_argument("--full-rebuild", action="store_true", help="No push, força reconstrução completa das abas")
    parser.add_argument("--with-metrics", action="store_true", help="Inclui a aba Métricas no push/init")
    args = parser.parse_args()

    perfil = common.load_perfil()
    gs_cfg = perfil.get("google_sheets", {})
    if gs_cfg.get("habilitado") is False:
        if args.action == "pull":
            data = tracker.load_historico()
            rejeitadas = export_rejection_feedback(data.get("vagas", {}))
            print(json.dumps({
                "status": "disabled",
                "reason": "google_sheets.habilitado=false",
                "active_rejections_count": len(rejeitadas),
                "feedback_file": str(common.FEEDBACK_PATH),
            }, ensure_ascii=False))
            return
        print(json.dumps({"status": "disabled", "reason": "google_sheets.habilitado=false"}, ensure_ascii=False))
        return

    account = _resolve_gsheets_account(perfil)

    if args.action == "init":
        cmd_init(perfil, account, with_metrics=args.with_metrics)
        return

    spreadsheet_id = (gs_cfg.get("spreadsheet_id") or "").strip()
    if not spreadsheet_id:
        print(
            "Google Sheets ainda não inicializado em config/perfil_busca.json. "
            "Execute `uv run --with openpyxl python3 scripts/gsheets_sync.py init` primeiro.",
            file=sys.stderr,
        )
        sys.exit(1)

    if args.action == "pull":
        print(json.dumps(pull_updates(spreadsheet_id, account, no_export=args.no_export), ensure_ascii=False))
    elif args.action == "push":
        pull_res = pull_updates(spreadsheet_id, account, no_export=args.no_export)
        push_res = push_all(
            spreadsheet_id,
            account,
            perfil,
            full_rebuild=args.full_rebuild,
            with_metrics=args.with_metrics,
        )
        print(json.dumps({**pull_res, **push_res}, ensure_ascii=False))


if __name__ == "__main__":
    main()
