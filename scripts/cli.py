#!/usr/bin/env python3
"""CLI unificado `resumee` com suporte opcional a múltiplos perfis (--profile / --profile-dir)."""

from __future__ import annotations

import argparse
import importlib
import os
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import common  # noqa: E402

COMMAND_MAP: dict[str, tuple[str, list[str], str]] = {
    "setup": ("setup", [], "Inicializa configuração local, valida ambiente ou instala Skill"),
    "doctor": ("setup", ["--validate"], "Validação profunda de schemas, referências cruzadas, MCP e CLIs"),
    "build-cvs": ("generate_cvs", [], "Gera currículos mestres (MD, DOCX e PDF 1 página)"),
    "prepare": ("prepare_collector", [], "Gera scripts JS de coleta e Easy Apply para Playwright MCP"),
    "collect-external": ("collect_external_jobs", [], "Executa coletores externos multi-fontes"),
    "triage": ("triage", [], "Consolida lotes LinkedIn + externos, deduplica cross-portal e pontua vagas"),
    "tracker": ("tracker", [], "Gerencia histórico local, XLSX e CSV"),
    "tailor": ("tailor_cvs", [], "Gera PDFs personalizados por vaga"),
    "upload-pdfs": ("upload_pdfs_release", [], "Publica PDFs novos no GitHub Releases"),
    "sync": ("gsheets_sync", [], "Sincroniza histórico local com Google Sheets"),
    "metrics": ("tracker", ["metrics"], "Exibe funil de conversão, rejeições e saúde dos conectores"),
    "report": ("send_report", [], "Gera e envia relatório diário por e-mail"),
    "check-pii": ("check_pii", [], "Verifica ausência de PII/credenciais nos arquivos rastreados"),
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="resumee",
        description="CLI unificado do ecossistema resumee-template (retrocompatível com scripts/*.py).",
    )
    parser.add_argument(
        "--profile",
        default=None,
        help="Nome opcional do perfil em profiles/<nome>/ (padrão: raiz do projeto)",
    )
    parser.add_argument(
        "--profile-dir",
        default=None,
        help="Caminho explícito opcional para diretório de perfil isolado",
    )
    parser.add_argument(
        "command",
        nargs="?",
        choices=sorted(COMMAND_MAP.keys()),
        help="Subcomando a executar",
    )
    parser.add_argument(
        "args",
        nargs=argparse.REMAINDER,
        help="Argumentos repassados ao subcomando",
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    parsed = parser.parse_args(argv)
    if not parsed.command:
        parser.print_help()
        return

    if parsed.profile_dir:
        os.environ["RESUMEE_PROFILE_DIR"] = str(parsed.profile_dir)
    if parsed.profile:
        os.environ["RESUMEE_PROFILE"] = str(parsed.profile)
    common.configure_profile(profile=parsed.profile, profile_dir=parsed.profile_dir)

    module_name, prefix_args, _desc = COMMAND_MAP[parsed.command]
    forwarded = [*prefix_args, *(parsed.args or [])]
    if forwarded and forwarded[0] == "--":
        forwarded = forwarded[1:]

    sys.argv = [f"{module_name}.py", *forwarded]
    mod = importlib.import_module(module_name)
    mod.main()


if __name__ == "__main__":
    main()
