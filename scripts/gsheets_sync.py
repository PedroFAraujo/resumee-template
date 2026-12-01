#!/usr/bin/env python3
"""Sincronização bidirecional entre a base local (historico_vagas.json) e o Google Sheets."""

from __future__ import annotations

import argparse
import json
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
import tracker  # noqa: E402

TAB_PENDENTES = "Pendentes e Novas"
TAB_HISTORICO = "Histórico (Aplicadas)"
TAB_REJEITADAS = "Histórico (Rejeitadas)"
TAB_LEGENDA = "Legenda"

COL_WIDTHS_PX = [95, 95, 95, 145, 220, 270, 210, 125, 240, 195, 280, 320, 380, 290, 250, 260, 280, 160]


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
        "fontSize": 10,
        "bold": bold,
        "foregroundColor": _hex_to_rgb(fg_hex),
    }
    if underline:
        text_fmt["underline"] = True

    fmt: dict = {
        "textFormat": text_fmt,
        "horizontalAlignment": halign,
        "verticalAlignment": "TOP",
        "wrapStrategy": "WRAP" if wrap else "CLIP",
    }
    if bg_hex:
        fmt["backgroundColor"] = _hex_to_rgb(bg_hex)
    return {"userEnteredValue": user_val, "userEnteredFormat": fmt}


def _build_sheet_rows(rows: list[dict], perfil: dict) -> list[dict]:
    header_cells = [
        _cell_str(col, bg_hex="164E78", fg_hex="FFFFFF", bold=True, wrap=True, halign="CENTER")
        for col in tracker.COLUMNS
    ]
    grid_rows = [{"values": header_cells}]

    status_bg = {
        "Aplicado": "C8E6C9",
        "Rejeitado": "FFCDD2",
        "Não Aplicado (Externo)": "FFF8E1",
        "Pendente - Ação Manual": "FFCC80",
    }

    for r in rows:
        st = r.get("Status", "")
        bg = status_bg.get(st)
        concluido = bool(r.get("Concluído")) if "Concluído" in r else (st == "Aplicado")
        rejeitado = bool(r.get("Rejeitado")) if "Rejeitado" in r else (st == "Rejeitado")
        cells = []
        for col in tracker.COLUMNS:
            if col == "Concluído":
                cells.append(_cell_str("", bg_hex=bg, halign="CENTER", bool_val=concluido))
            elif col == "Rejeitado":
                cells.append(_cell_str("", bg_hex=bg, halign="CENTER", bool_val=rejeitado))
            elif col == "Currículo Personalizado (PDF)":
                raw = str(r.get(col) or "").strip()
                if raw.endswith(".pdf"):
                    label, url = common.build_pdf_download_url(raw, perfil)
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
            elif col in ("Descrição Resumida", "Observações", "Motivo da Rejeição"):
                cells.append(_cell_str(str(r.get(col) or ""), bg_hex=bg, wrap=True))
            else:
                cells.append(_cell_str(str(r.get(col) or ""), bg_hex=bg, wrap=True))
        grid_rows.append({"values": cells})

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


def _ensure_tabs(spreadsheet_id: str, account: str) -> tuple[dict[str, dict], dict]:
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

    for idx, title in enumerate([TAB_PENDENTES, TAB_HISTORICO, TAB_REJEITADAS, TAB_LEGENDA]):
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


def pull_updates(spreadsheet_id: str, account: str) -> dict:
    """Lê alterações feitas pelo usuário no Google Sheets (incluindo Motivo da Rejeição) e reflete localmente."""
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
    updated_ids: list[str] = []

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
        idx_motivo = col_idx.get("Motivo da Rejeição", -1)

        for r in rows[1:]:
            if not r:
                continue
            link = str(r[idx_link]).strip() if idx_link < len(r) else ""
            empresa = str(r[idx_empresa]).strip() if idx_empresa < len(r) else ""
            cargo = str(r[idx_cargo]).strip() if idx_cargo < len(r) else ""
            if not link and not empresa:
                continue
            jid = tracker.extract_job_id(link, empresa, cargo)
            if jid not in vagas and link in by_link:
                jid = by_link[link]
            if jid not in vagas:
                continue

            done_val = str(r[idx_done]).strip().upper() if idx_done < len(r) else ""
            rej_val = str(r[idx_rej]).strip().upper() if (0 <= idx_rej < len(r)) else ""
            status_val = str(r[idx_status]).strip() if idx_status < len(r) else ""
            motivo_val = str(r[idx_motivo]).strip() if (0 <= idx_motivo < len(r)) else ""

            is_rejected = (tab_name == TAB_REJEITADAS) or (rej_val == "TRUE") or (status_val.lower() == "rejeitado")
            is_done = (not is_rejected) and ((tab_name == TAB_HISTORICO) or (done_val == "TRUE") or (status_val.lower() == "aplicado"))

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
            elif is_done and vagas[jid].get("Status") != "Aplicado":
                vagas[jid]["Status"] = "Aplicado"
                vagas[jid]["Concluído"] = True
                vagas[jid]["Rejeitado"] = False
                obs = (vagas[jid].get("Observações") or "").strip()
                nota = "Marcada como concluída pelo candidato no Google Sheets."
                if nota not in obs:
                    vagas[jid]["Observações"] = f"{obs} {nota}".strip()
                updated_applied += 1
                updated_ids.append(jid)

    if updated_applied + updated_rejected + updated_reasons > 0:
        tracker.save_historico(data)
        tracker.export_tables(data)

    rejeitadas = export_rejection_feedback(vagas)
    com_motivo = [r for r in rejeitadas if r.get("motivo_rejeicao")]

    return {
        "pulled_completed": updated_applied,
        "pulled_rejected": updated_rejected,
        "updated_reasons": updated_reasons,
        "updated_job_ids": updated_ids,
        "active_rejections_count": len(rejeitadas),
        "active_rejection_reasons_count": len(com_motivo),
        "feedback_file": str(common.FEEDBACK_PATH),
    }


def push_all(spreadsheet_id: str, account: str, perfil: dict) -> dict:
    """Sincroniza o estado completo da base local para as 4 abas do Google Sheets."""
    by_title, info_full = _ensure_tabs(spreadsheet_id, account)
    data = tracker.load_historico()
    all_rows = list(data.get("vagas", {}).values())
    all_rows.sort(key=lambda r: (tracker.date_sort_key(r.get("Data", "")), r.get("Nome da Empresa", "")), reverse=True)

    pendentes = [r for r in all_rows if r.get("Status") not in ("Aplicado", "Rejeitado")]
    historico = [r for r in all_rows if r.get("Status") == "Aplicado"]
    rejeitadas = [r for r in all_rows if r.get("Status") == "Rejeitado"]

    pend_grid = _build_sheet_rows(pendentes, perfil)
    hist_grid = _build_sheet_rows(historico, perfil)
    rej_grid = _build_sheet_rows(rejeitadas, perfil)
    leg_grid = _build_legend_rows()

    requests: list[dict] = []

    def add_tab_requests(title: str, grid_rows: list[dict], is_job_tab: bool) -> None:
        prop = by_title[title]
        sid = prop.get("sheetId", 0)
        cur_rows = prop.get("gridProperties", {}).get("rowCount", 1000)
        cur_cols = prop.get("gridProperties", {}).get("columnCount", 26)
        target_cols = len(tracker.COLUMNS) if is_job_tab else 3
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

        widths = COL_WIDTHS_PX if is_job_tab else [110, 190, 680]
        for c_idx, px in enumerate(widths):
            requests.append({
                "updateDimensionProperties": {
                    "range": {"sheetId": sid, "dimension": "COLUMNS", "startIndex": c_idx, "endIndex": c_idx + 1},
                    "properties": {"pixelSize": px},
                    "fields": "pixelSize",
                }
            })

        if is_job_tab and len(grid_rows) > 1:
            requests.append({
                "setDataValidation": {
                    "range": {"sheetId": sid, "startRowIndex": 1, "endRowIndex": len(grid_rows), "startColumnIndex": 0, "endColumnIndex": 2},
                    "rule": {"condition": {"type": "BOOLEAN"}, "strict": True, "showCustomUi": True},
                }
            })
            requests.append({
                "setBasicFilter": {
                    "filter": {
                        "range": {"sheetId": sid, "startRowIndex": 0, "endRowIndex": len(grid_rows), "startColumnIndex": 0, "endColumnIndex": target_cols}
                    }
                }
            })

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

    add_tab_requests(TAB_PENDENTES, pend_grid, is_job_tab=True)
    add_tab_requests(TAB_HISTORICO, hist_grid, is_job_tab=True)
    add_tab_requests(TAB_REJEITADAS, rej_grid, is_job_tab=True)
    add_tab_requests(TAB_LEGENDA, leg_grid, is_job_tab=False)

    pend_info: dict[str, Any] = next(
        (s for s in info_full.get("sheets", []) if s["properties"]["title"] == TAB_PENDENTES),
        {},
    )
    old_cf_count = len(pend_info.get("conditionalFormats", []))
    if old_cf_count:
        idx_add = next(i for i, req in enumerate(requests) if "addConditionalFormatRule" in req)
        sid_pend = by_title[TAB_PENDENTES].get("sheetId", 0)
        del_reqs = [{"deleteConditionalFormatRule": {"sheetId": sid_pend, "index": 0}} for _ in range(old_cf_count)]
        requests[idx_add:idx_add] = del_reqs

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
        "spreadsheet_id": spreadsheet_id,
    }


def cmd_init(perfil: dict, account: str) -> None:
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

    res = push_all(spreadsheet_id, account, perfil)
    res["spreadsheet_url"] = perfil["google_sheets"].get("spreadsheet_url") or f"https://docs.google.com/spreadsheets/d/{spreadsheet_id}/edit"
    res["shared_with"] = dest_email
    print(json.dumps(res, ensure_ascii=False))


def main() -> None:
    parser = argparse.ArgumentParser(description="Sincronização com Google Sheets")
    parser.add_argument("action", choices=["init", "pull", "push"], help="Ação de sincronização")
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
        cmd_init(perfil, account)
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
        print(json.dumps(pull_updates(spreadsheet_id, account), ensure_ascii=False))
    elif args.action == "push":
        pull_res = pull_updates(spreadsheet_id, account)
        push_res = push_all(spreadsheet_id, account, perfil)
        print(json.dumps({**pull_res, **push_res}, ensure_ascii=False))


if __name__ == "__main__":
    main()
