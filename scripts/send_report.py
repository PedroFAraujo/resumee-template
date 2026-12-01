#!/usr/bin/env python3
"""Gera o resumo em Markdown e envia o link do Google Sheets por e-mail (sem anexo xlsx)."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import common  # noqa: E402
import tracker  # noqa: E402


def build_markdown(
    vagas_dia: list[dict],
    date_br: str,
    greeting_name: str,
    sheet_url: str = "",
    github_enabled: bool = True,
) -> str:
    aplicadas = [v for v in vagas_dia if v.get("Status") == "Aplicado"]
    rejeitadas = [v for v in vagas_dia if v.get("Status") == "Rejeitado"]
    pendentes = [v for v in vagas_dia if v.get("Status") == "Pendente - Ação Manual"]
    externas = [v for v in vagas_dia if v.get("Status") == "Não Aplicado (Externo)"]

    lines = [
        f"Olá {greeting_name},",
        "",
        f"Segue a atualização das vagas (LinkedIn e portais externos) referente a **{date_br}**.",
        "",
    ]
    if sheet_url:
        lines.extend([
            f"**Planilha Online (Google Sheets — sincronizada):** {sheet_url}",
            "- Quando concluir uma vaga externa ou pendente, marque **Concluído** (Coluna A) — a linha ficará verde.",
            "- Se não tiver interesse na vaga, marque **Rejeitado** (Coluna B) — informe o motivo no modal para evitar vagas similares nas próximas buscas.",
            "",
        ])
    pdf_note = (
        "Na coluna **Currículo Personalizado (PDF)**, cada link baixa o arquivo `.pdf` adaptado para a vaga."
        if github_enabled
        else "Na coluna **Currículo Personalizado (PDF)**, confira o nome do arquivo `.pdf` gerado em `curriculos/personalizados/`."
    )
    lines.extend([
        pdf_note,
        "",
        "---",
        "",
        f"### Resumo ({date_br})",
        f"- **Aplicadas:** {len(aplicadas)}",
        f"- **Rejeitadas:** {len(rejeitadas)}",
        f"- **Externas:** {len(externas)}",
        f"- **Pendentes - Ação Manual:** {len(pendentes)}",
        f"- **Total:** {len(vagas_dia)}",
    ])
    if vagas_dia:
        by_origin: dict[str, int] = {}
        for v in vagas_dia:
            orig = (v.get("Origem") or "").strip() or (v.get("Tipo de Candidatura") or "").strip() or "Não informado"
            by_origin[orig] = by_origin.get(orig, 0) + 1
        origin_parts = [f"{k}: {cnt}" for k, cnt in sorted(by_origin.items(), key=lambda item: (-item[1], item[0]))]
        lines.append(f"- **Por origem:** {' | '.join(origin_parts)}")
    lines.append("")

    if aplicadas:
        lines.append("**Candidaturas Enviadas (`Aplicado`):**")
        for idx, v in enumerate(aplicadas, 1):
            lines.append(f"{idx}. **{v.get('Nome da Empresa', '')}** — {v.get('Cargo', '')}")
        lines.append("")

    if pendentes:
        lines.append("**Pendentes de Ação Manual (`Pendente - Ação Manual`):**")
        for idx, v in enumerate(pendentes, 1):
            obs = (v.get("Observações") or "").strip()
            lines.append(f"{idx}. **{v.get('Nome da Empresa', '')}** — {v.get('Cargo', '')}" + (f" *({obs})*" if obs else ""))
        lines.append("")

    if externas:
        lines.append(
            f"**Externas (`Não Aplicado (Externo)`):** {len(externas)} vaga(s) registrada(s) na planilha com currículo personalizado pronto para download."
        )
        lines.append("")

    return "\n".join(lines)


def _format_subject(template: str, date_br: str) -> str:
    if "{date}" in template:
        return template.replace("{date}", date_br)
    if "#DD/MM/YYYY" in template:
        return template.replace("#DD/MM/YYYY", f"#{date_br}")
    return f"{template} ({date_br})"


def main() -> None:
    parser = argparse.ArgumentParser(description="Envia resumo e planilha de vagas por e-mail.")
    parser.add_argument("--date", default=dt.date.today().isoformat(), help="Data YYYY-MM-DD (padrão: hoje)")
    parser.add_argument("--dry-run", action="store_true", help="Apenas gera o Markdown e imprime o resumo sem enviar")
    args = parser.parse_args()

    perfil = common.load_perfil()
    notif = perfil.get("notificacao_email", {})
    cand = perfil.get("candidato", {})

    remetente = str(notif.get("remetente") or "").strip()
    destinatario = str(notif.get("destinatario") or cand.get("email") or "").strip()
    saudacao_nome = str(notif.get("saudacao_nome") or "").strip()
    if not saudacao_nome:
        full_name = str(cand.get("nome") or "").strip()
        saudacao_nome = full_name.split()[0] if full_name else "Candidato(a)"

    historico = (
        json.loads(common.HISTORICO_PATH.read_text(encoding="utf-8")).get("vagas", {})
        if common.HISTORICO_PATH.exists()
        else {}
    )
    dt_obj = dt.date.fromisoformat(args.date)
    vagas_dia = [v for v in historico.values() if tracker.parse_date_any(str(v.get("Data") or "")) == dt_obj]

    date_br = dt_obj.strftime("%d/%m/%Y")
    subject_tpl = str(notif.get("assunto_padrao") or "Planilha Vagas #{date}")
    subject = _format_subject(subject_tpl, date_br)

    sheet_url = str(perfil.get("google_sheets", {}).get("spreadsheet_url") or "").strip()
    github_enabled = perfil.get("github", {}).get("habilitado", True) is not False
    md_content = build_markdown(
        vagas_dia,
        date_br,
        greeting_name=saudacao_nome,
        sheet_url=sheet_url,
        github_enabled=github_enabled,
    )

    if notif.get("habilitado") is False or args.dry_run:
        md_path = common.PLAYWRIGHT_DIR / f"resumo_linkedin_{args.date}.md"
        common.atomic_write_text(md_path, md_content)
        if notif.get("habilitado") is False:
            print(json.dumps({
                "status": "disabled",
                "reason": "notificacao_email.habilitado=false",
                "md_file": str(md_path),
            }, ensure_ascii=False))
            return
        print(json.dumps({
            "dry_run": True,
            "date": args.date,
            "count": len(vagas_dia),
            "subject": subject,
            "greeting_name": saudacao_nome,
            "to": destinatario,
            "md_file": str(md_path),
            "sheet_url": sheet_url,
        }, ensure_ascii=False))
        return

    if common.is_placeholder(destinatario):
        print("Configure 'notificacao_email.destinatario' em config/perfil_busca.json.", file=sys.stderr)
        sys.exit(1)

    env = dict(os.environ)
    if remetente and not common.is_placeholder(remetente):
        env["AGY_ACCOUNT"] = remetente

    common.PLAYWRIGHT_DIR.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            prefix="resumo_linkedin_",
            suffix=".md",
            dir=common.PLAYWRIGHT_DIR,
            encoding="utf-8",
            delete=False,
        ) as tf:
            tmp_path = Path(tf.name)
            tf.write(md_content)
        os.chmod(tmp_path, 0o600)

        send_cmd = [
            "gmail", "mutate", "send",
            "--ignore-sharing-checks",
            "--to", destinatario,
            "--subject", subject,
            "--md", "--body-file", str(tmp_path),
        ]
        try:
            res = subprocess.run(send_cmd, env=env, capture_output=True, text=True, check=False, timeout=45)
        except subprocess.TimeoutExpired:
            print("Comando `gmail mutate send` excedeu timeout (45s).", file=sys.stderr)
            sys.exit(1)
        if res.returncode == 0:
            print(json.dumps({"status": "sent", "subject": subject, "to": destinatario}))
            return

        draft_cmd = [
            "gmail", "mutate", "create-draft",
            "--to", destinatario,
            "--subject", subject,
            "--md", "--body-file", str(tmp_path),
        ]
        try:
            res_draft = subprocess.run(draft_cmd, env=env, capture_output=True, text=True, check=False, timeout=45)
        except subprocess.TimeoutExpired:
            print("Comando `gmail mutate create-draft` excedeu timeout (45s).", file=sys.stderr)
            sys.exit(1)
        if res_draft.returncode == 0:
            print(json.dumps({"status": "draft_created", "subject": subject, "to": destinatario}))
            return

        print(res.stderr or res_draft.stderr, file=sys.stderr)
        sys.exit(1)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
