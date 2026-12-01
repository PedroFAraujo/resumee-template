#!/usr/bin/env python3
"""Faz upload incremental de PDFs para GitHub Releases (mensal/chunks) ou Google Drive privado."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import common  # noqa: E402
import tracker  # noqa: E402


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
            "--title", f"Currículos Personalizados ({tag})",
            "--notes", "PDFs personalizados para download direto pela planilha de vagas.",
        ],
        timeout=30,
    )
    if create_rel.returncode != 0:
        print(f"Erro ao criar release {tag} em {repo}: {create_rel.stderr}", file=sys.stderr)
        sys.exit(create_rel.returncode)

    return set()


def _upload_github_chunks(
    repo: str,
    tag: str,
    files: list[str],
    *,
    chunk_size: int = 20,
    max_retries: int = 3,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> list[str]:
    """Envia PDFs em lotes (chunks) com retry exponencial por lote."""
    step = max(1, int(chunk_size))
    uploaded: list[str] = []
    for idx in range(0, len(files), step):
        batch = files[idx : idx + step]
        last_err = ""
        for attempt in range(max_retries):
            up = _run_gh(["gh", "release", "upload", tag, *batch, "--repo", repo, "--clobber"], timeout=120)
            if up.returncode == 0:
                uploaded.extend(batch)
                last_err = ""
                break
            last_err = up.stderr or up.stdout or f"exit {up.returncode}"
            if attempt < max_retries - 1:
                sleep_fn(2.0 * (2**attempt))
        if last_err:
            raise RuntimeError(f"Erro ao enviar lote para {repo} ({tag}): {last_err}")
    return uploaded


def _persist_pdf_urls(
    uploaded_names: dict[str, str],
    *,
    tag: str = "",
) -> int:
    """Atualiza pdf_download_url e pdf_release_tag das vagas correspondentes no SQLite."""
    if not uploaded_names:
        return 0
    data = tracker.load_historico()
    vagas = data.get("vagas", {})
    updated = 0
    for vaga in vagas.values():
        raw_pdf = str(vaga.get("Currículo Personalizado (PDF)") or "").strip()
        if not raw_pdf:
            continue
        fname = Path(raw_pdf).name
        if fname in uploaded_names:
            url = uploaded_names[fname]
            changed = False
            if url and vaga.get("pdf_download_url") != url:
                vaga["pdf_download_url"] = url
                changed = True
            if tag and vaga.get("pdf_release_tag") != tag:
                vaga["pdf_release_tag"] = tag
                changed = True
            if changed:
                updated += 1
    if updated:
        tracker.save_historico(data)
    return updated


def _parse_gdrive_file_id(stdout_text: str) -> str:
    txt = str(stdout_text or "").strip()
    if not txt:
        return ""
    if txt.startswith("{"):
        try:
            obj = json.loads(txt)
            fid = str(obj.get("id") or obj.get("fileId") or "").strip()
            if fid:
                return fid
        except json.JSONDecodeError:
            pass
    m_kv = re.search(r"(?:Id|ID|id)\s*[:=]\s*([A-Za-z0-9_-]{12,})", txt)
    if m_kv:
        return m_kv.group(1)
    m_tok = re.search(r"\b([A-Za-z0-9_-]{18,})\b", txt)
    return m_tok.group(1) if m_tok else ""


def _upload_gdrive(
    local_pdfs: list[Path],
    perfil: dict,
    *,
    timeout: int = 60,
) -> dict[str, object]:
    """Faz upload privado dos PDFs novos para pasta restrita no Google Drive."""
    hosp_cfg = perfil.get("hospedagem_pdf", {})
    cli_bin = str(hosp_cfg.get("gdrive_cli") or "gdrive").strip()
    folder_id = str(hosp_cfg.get("gdrive_folder_id") or "").strip()

    if not shutil.which(cli_bin):
        print(
            f"CLI '{cli_bin}' não encontrado no PATH para provedor Google Drive privado. "
            "Instale o CLI configurado ou altere hospedagem_pdf.provedor.",
            file=sys.stderr,
        )
        sys.exit(1)
    if not folder_id or common.is_placeholder(folder_id):
        print(
            "Configure 'hospedagem_pdf.gdrive_folder_id' em config/perfil_busca.json antes de enviar ao Google Drive.",
            file=sys.stderr,
        )
        sys.exit(1)

    data = tracker.load_historico()
    vagas = data.get("vagas", {})
    already_urls = {
        Path(str(v.get("Currículo Personalizado (PDF)") or "")).name: str(v.get("pdf_download_url") or "")
        for v in vagas.values()
        if str(v.get("pdf_download_url") or "").startswith("https://drive.google.com/")
    }

    uploaded_urls: dict[str, str] = {}
    skipped = 0
    for pdf in local_pdfs:
        if pdf.name in already_urls:
            skipped += 1
            continue
        cmd = [cli_bin, "files", "upload", "--parent", folder_id, str(pdf)]
        res = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=timeout)
        if res.returncode != 0:
            raise RuntimeError(f"Falha no upload privado Google Drive de {pdf.name}: {res.stderr or res.stdout}")
        fid = _parse_gdrive_file_id(res.stdout)
        if not fid:
            raise RuntimeError(f"Não foi possível extrair file_id do retorno de {cli_bin} para {pdf.name}")
        uploaded_urls[pdf.name] = f"https://drive.google.com/file/d/{fid}/view"

    _persist_pdf_urls(uploaded_urls)
    return {
        "provider": "gdrive",
        "folder_id": folder_id,
        "uploaded": len(uploaded_urls),
        "skipped_existing": skipped,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Publica PDFs personalizados no provedor configurado.")
    parser.add_argument("--chunk-size", type=int, default=0, help="Tamanho dos lotes de upload no GitHub Releases")
    parser.add_argument("--provider", choices=["github", "gdrive", "local"], default=None, help="Sobrescreve provedor configurado")
    args = parser.parse_args()

    perfil = common.load_perfil()
    provider = args.provider or common.resolve_pdf_provider(perfil)
    gh_cfg = perfil.get("github", {})

    if provider == "local" or (provider == "github" and gh_cfg.get("habilitado") is False):
        print(json.dumps({"status": "disabled", "provider": "local", "reason": "hospedagem_pdf/github desabilitado"}, ensure_ascii=False))
        return

    pdf_dir = common.resolve_profile_file(perfil, "personalizados_dir", common.PERSONALIZADOS_DIR)
    if not pdf_dir.exists():
        print(json.dumps({"provider": provider, "uploaded": 0, "reason": "personalizados_dir_missing"}))
        return

    local_pdfs = sorted(pdf_dir.glob("*.pdf"))
    if provider == "gdrive":
        res = _upload_gdrive(local_pdfs, perfil)
        print(json.dumps(res, ensure_ascii=False))
        return

    gh_user = str(gh_cfg.get("usuario") or "").strip()
    repo = str(gh_cfg.get("repo") or "").strip()
    tag = common.resolve_release_tag(perfil)
    description = str(gh_cfg.get("descricao_repo") or "Currículos personalizados em PDF").strip()
    chunk_size = args.chunk_size if args.chunk_size > 0 else int(gh_cfg.get("upload_chunk_size") or 20)

    if common.is_placeholder(gh_user) or common.is_placeholder(repo):
        print(
            "Configure 'github.usuario' e 'github.repo' em config/perfil_busca.json antes de publicar PDFs "
            "(ou defina github.habilitado = false).",
            file=sys.stderr,
        )
        sys.exit(1)

    _ensure_gh_account(gh_user)
    existing = _ensure_repo_and_release(repo, tag, description)
    to_upload = [str(p) for p in local_pdfs if p.name not in existing]

    if not to_upload:
        existing_urls = {p.name: f"https://github.com/{repo}/releases/download/{tag}/{p.name}" for p in local_pdfs if p.name in existing}
        _persist_pdf_urls(existing_urls, tag=tag)
        print(json.dumps({"provider": "github", "repo": repo, "tag": tag, "uploaded": 0, "skipped_existing": len(local_pdfs)}))
        return

    try:
        uploaded_paths = _upload_github_chunks(repo, tag, to_upload, chunk_size=chunk_size)
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)

    uploaded_urls = {
        Path(p).name: f"https://github.com/{repo}/releases/download/{tag}/{Path(p).name}"
        for p in uploaded_paths
    }
    _persist_pdf_urls(uploaded_urls, tag=tag)
    print(json.dumps({
        "provider": "github",
        "repo": repo,
        "tag": tag,
        "uploaded": len(uploaded_paths),
        "skipped_existing": len(local_pdfs) - len(uploaded_paths),
        "chunks": (len(to_upload) + max(1, chunk_size) - 1) // max(1, chunk_size),
    }))


if __name__ == "__main__":
    main()
