#!/usr/bin/env python3
"""Faz upload incremental apenas dos PDFs novos para uma release do GitHub."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import common  # noqa: E402


def _run_gh(cmd: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
    """Executa comando gh CLI com timeout explícito."""
    try:
        return subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=timeout)
    except subprocess.TimeoutExpired:
        print(f"Comando {' '.join(cmd[:3])} excedeu timeout ({timeout}s).", file=sys.stderr)
        sys.exit(1)


def _ensure_gh_account(target_user: str) -> None:
    """Garante que a conta ativa do gh CLI seja target_user (quando informada)."""
    if target_user:
        _run_gh(
            ["gh", "auth", "switch", "--hostname", "github.com", "--user", target_user],
            timeout=30,
        )
    who = _run_gh(["gh", "api", "user", "--jq", ".login"], timeout=30)
    active = (who.stdout or "").strip()
    if not active or (target_user and active.lower() != target_user.lower()):
        print(
            f"Conta GitHub '{target_user or 'ativa'}' não está autenticada no gh CLI "
            f"(conta ativa atual: '{active or 'nenhuma'}'). "
            "Execute: gh auth login --hostname github.com --web",
            file=sys.stderr,
        )
        sys.exit(1)


def _ensure_repo_and_release(repo: str, tag: str, description: str) -> set[str]:
    """Retorna os assets existentes na release, criando repo e release públicos se ainda não existirem."""
    view = _run_gh(["gh", "release", "view", tag, "--repo", repo, "--json", "assets"], timeout=30)
    if view.returncode == 0:
        return {a["name"] for a in json.loads(view.stdout).get("assets", [])}

    repo_check = _run_gh(["gh", "repo", "view", repo], timeout=30)
    if repo_check.returncode != 0:
        create_repo = _run_gh(
            [
                "gh", "repo", "create", repo,
                "--public",
                "--add-readme",
                "--description", description,
            ],
            timeout=30,
        )
        if create_repo.returncode != 0:
            print(f"Erro ao criar repositório {repo}: {create_repo.stderr}", file=sys.stderr)
            sys.exit(create_repo.returncode)

    create_rel = _run_gh(
        [
            "gh", "release", "create", tag,
            "--repo", repo,
            "--title", "Currículos Personalizados",
            "--notes", "PDFs personalizados para download direto pela planilha de vagas.",
        ],
        timeout=30,
    )
    if create_rel.returncode != 0:
        print(f"Erro ao criar release {tag} em {repo}: {create_rel.stderr}", file=sys.stderr)
        sys.exit(create_rel.returncode)

    return set()


def main() -> None:
    perfil = common.load_perfil()
    gh_cfg = perfil.get("github", {})
    if gh_cfg.get("habilitado") is False:
        print(json.dumps({"status": "disabled", "reason": "github.habilitado=false"}, ensure_ascii=False))
        return

    gh_user = str(gh_cfg.get("usuario") or "").strip()
    repo = str(gh_cfg.get("repo") or "").strip()
    tag = str(gh_cfg.get("release_tag") or "curriculos").strip()
    description = str(gh_cfg.get("descricao_repo") or "Currículos personalizados em PDF").strip()

    if common.is_placeholder(gh_user) or common.is_placeholder(repo):
        print(
            "Configure 'github.usuario' e 'github.repo' em config/perfil_busca.json antes de publicar PDFs "
            "(ou defina github.habilitado = false).",
            file=sys.stderr,
        )
        sys.exit(1)

    pdf_dir = common.PERSONALIZADOS_DIR
    if not pdf_dir.exists():
        print(json.dumps({"repo": repo, "uploaded": 0, "reason": "personalizados_dir_missing"}))
        return

    _ensure_gh_account(gh_user)
    existing = _ensure_repo_and_release(repo, tag, description)

    local_pdfs = sorted(pdf_dir.glob("*.pdf"))
    to_upload = [str(p) for p in local_pdfs if p.name not in existing]

    if not to_upload:
        print(json.dumps({"repo": repo, "uploaded": 0, "skipped_existing": len(local_pdfs)}))
        return

    up = _run_gh(["gh", "release", "upload", tag, *to_upload, "--repo", repo, "--clobber"], timeout=180)
    if up.returncode != 0:
        print(f"Erro ao enviar PDFs para {repo}: {up.stderr}", file=sys.stderr)
        sys.exit(up.returncode)

    print(json.dumps({"repo": repo, "uploaded": len(to_upload), "skipped_existing": len(local_pdfs) - len(to_upload)}))


if __name__ == "__main__":
    main()
