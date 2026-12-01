#!/usr/bin/env python3
"""Verificador anti-PII e anti-segredos para manter o repositório template público limpo."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

FORBIDDEN_PATH_PATTERNS = (
    re.compile(r"^\.env$"),
    re.compile(r"^\.env\.(?!example$)"),
    re.compile(r"^config/perfil_busca\.json$"),
    re.compile(r"^config/curriculo_base\.json$"),
    re.compile(r"^config/rejeicoes_feedback\.json$"),
    re.compile(r"^planilhas/historico_vagas\.json$"),
    re.compile(r"^planilhas/vagas_linkedin\.(?:xlsx|csv)$"),
    re.compile(r"^profiles/"),
    re.compile(r"^curriculos/.*\.(?:pdf|docx|md)$", re.I),
)

ALLOWED_EXAMPLE_EMAILS = frozenset({
    "candidato@exemplo.com",
    "remetente@gmail.com",
    "seu.email@exemplo.com",
    "user@example.com",
    "test@example.com",
    "real@exemplo.com",
})

ALLOWED_LOCAL_PATH_USERS = frozenset({"seu-usuario", "usuario", "user", "example", "runner", "ci"})

EMAIL_RE = re.compile(r"\b[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}\b")
USER_PATH_RE = re.compile(r"(?:/(?:Users|home)/|C:\\\\?Users\\\\?)([a-zA-Z0-9._-]+)(?:/|\\\\)")
SECRET_TOKEN_RE = re.compile(r"\b(?:ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AIza[0-9A-Za-z_-]{20,}|sk-[A-Za-z0-9]{20,})\b")


def _tracked_files(root: Path) -> list[Path]:
    res = subprocess.run(
        ["git", "-C", str(root), "ls-files"],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    if res.returncode == 0 and res.stdout.strip():
        return [root / line.strip() for line in res.stdout.splitlines() if line.strip()]
    return [
        p
        for p in root.rglob("*")
        if p.is_file() and ".git" not in p.parts and "__pycache__" not in p.parts and ".venv" not in p.parts
    ]


def scan_files(paths: list[Path], root: Path | None = None) -> list[dict[str, str]]:
    """Inspeciona arquivos quanto a nomes proibidos, e-mails reais, tokens e caminhos locais."""
    base = root or BASE_DIR
    findings: list[dict[str, str]] = []

    for path in paths:
        if not path.exists() or not path.is_file():
            continue
        try:
            rel = path.resolve().relative_to(base.resolve()).as_posix()
        except ValueError:
            rel = path.name

        if any(rx.search(rel) for rx in FORBIDDEN_PATH_PATTERNS):
            findings.append({"file": rel, "rule": "forbidden_personal_file", "detail": "Arquivo pessoal não deve ser versionado"})
            continue

        if path.suffix.lower() in (".png", ".jpg", ".jpeg", ".pdf", ".docx", ".xlsx", ".pyc"):
            continue

        try:
            content = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue

        for line_no, line in enumerate(content.splitlines(), start=1):
            for m_email in EMAIL_RE.finditer(line):
                email = m_email.group(0).lower()
                if email in ALLOWED_EXAMPLE_EMAILS or email.endswith(("@exemplo.com", "@example.com")):
                    continue
                findings.append({"file": f"{rel}:{line_no}", "rule": "non_example_email", "detail": email})

            for m_path in USER_PATH_RE.finditer(line):
                usr = m_path.group(1)
                if usr.lower() in ALLOWED_LOCAL_PATH_USERS:
                    continue
                findings.append({"file": f"{rel}:{line_no}", "rule": "local_user_path", "detail": m_path.group(0)})

            for m_tok in SECRET_TOKEN_RE.finditer(line):
                findings.append({"file": f"{rel}:{line_no}", "rule": "secret_token", "detail": m_tok.group(0)[:10] + "..."})

    return findings


def main() -> None:
    parser = argparse.ArgumentParser(description="Verifica ausência de PII e segredos no repositório template.")
    parser.add_argument("--json", action="store_true", help="Emite relatório em JSON")
    parser.add_argument("--paths", nargs="*", default=None, help="Caminhos específicos para inspecionar")
    args = parser.parse_args()

    targets = [Path(p) for p in args.paths] if args.paths else _tracked_files(BASE_DIR)
    findings = scan_files(targets, root=BASE_DIR)

    if args.json:
        print(json.dumps({"clean": len(findings) == 0, "findings": findings}, ensure_ascii=False, indent=2))
    elif findings:
        print(f"Encontradas {len(findings)} possível(is) exposição(ões) de PII/segredos:", file=sys.stderr)
        for f in findings:
            print(f"  - [{f['rule']}] {f['file']}: {f['detail']}", file=sys.stderr)
    else:
        print(f"OK: {len(targets)} arquivo(s) verificado(s), nenhuma PII ou credencial encontrada.")

    sys.exit(1 if findings else 0)


if __name__ == "__main__":
    main()
