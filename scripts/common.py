#!/usr/bin/env python3
"""Utilitários e caminhos compartilhados pelos scripts do ecossistema resumee-template."""

from __future__ import annotations

from collections.abc import Iterable
import json
import os
import re
import shutil
import tempfile
import unicodedata
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_DIR = BASE_DIR / "config"
CURRICULOS_DIR = BASE_DIR / "curriculos"
PERSONALIZADOS_DIR = CURRICULOS_DIR / "personalizados"
PLANILHAS_DIR = BASE_DIR / "planilhas"
PLAYWRIGHT_DIR = BASE_DIR / ".playwright-mcp"

PERFIL_PATH = CONFIG_DIR / "perfil_busca.json"
PERFIL_EXAMPLE_PATH = CONFIG_DIR / "perfil_busca.example.json"
CURRICULO_BASE_PATH = CONFIG_DIR / "curriculo_base.json"
CURRICULO_BASE_EXAMPLE_PATH = CONFIG_DIR / "curriculo_base.example.json"
FEEDBACK_PATH = CONFIG_DIR / "rejeicoes_feedback.json"
HISTORICO_PATH = PLANILHAS_DIR / "historico_vagas.json"
ENV_PATH = BASE_DIR / ".env"
EXTERNAL_JOBS_PATH = PLAYWRIGHT_DIR / "external_jobs.json"

_PLACEHOLDER_MARKERS = (
    "seu_usuario_github",
    "meus-curriculos",
    "candidato@exemplo.com",
    "remetente@gmail.com",
    "seu.email@exemplo.com",
    "sua_senha_aqui",
    "seu-perfil",
    "maria oliveira",
    "universidade exemplo",
    "horizonte soluções corporativas",
    "nova era serviços digitais",
    "alfa tecnologia e negócios",
)


def load_dotenv(env_path: Path | None = None) -> dict[str, str]:
    """Carrega variáveis de um arquivo .env para o processo sem sobrescrever variáveis já definidas."""
    path = env_path or ENV_PATH
    loaded: dict[str, str] = {}
    if not path.exists():
        return loaded
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        loaded[key] = value
        if key and key not in os.environ:
            os.environ[key] = value
    return loaded


def resolve_path(raw: str | Path) -> Path:
    """Resolve caminho relativo em relação à raiz do projeto, preservando caminhos absolutos."""
    p = Path(raw)
    return p if p.is_absolute() else (BASE_DIR / p)


def is_placeholder(value: str | None) -> bool:
    """Indica se um valor ainda corresponde a um placeholder de exemplo."""
    s = str(value or "").strip().lower()
    if not s:
        return True
    return any(marker in s for marker in _PLACEHOLDER_MARKERS)


def load_perfil(required: bool = True) -> dict:
    """Lê config/perfil_busca.json com instrução amigável caso ainda não tenha sido criado."""
    if not PERFIL_PATH.exists():
        if required:
            raise FileNotFoundError(
                f"Arquivo não encontrado: {PERFIL_PATH}. "
                "Execute `python3 scripts/setup.py` e personalize config/perfil_busca.json."
            )
        return {}
    return json.loads(PERFIL_PATH.read_text(encoding="utf-8"))


def atomic_write_text(path: Path, content: str, encoding: str = "utf-8") -> None:
    """Escreve arquivo de texto de forma atômica via arquivo temporário no mesmo diretório."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            encoding=encoding,
            delete=False,
        ) as tf:
            tmp_path = Path(tf.name)
            tf.write(content)
            tf.flush()
            os.fsync(tf.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise


def atomic_write_json(path: Path, payload: object, indent: int = 2) -> None:
    """Serializa payload em JSON UTF-8 e grava atomicamente em disco."""
    atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=indent) + "\n")


def redact_secrets(text: str, extra_secrets: Iterable[str] = ()) -> str:
    """Mascara chaves de API e segredos conhecidos antes de gravar logs ou erros."""
    result = str(text or "")
    if not result:
        return result

    secret_env_keys = (
        "SERPAPI_API_KEY",
        "ADZUNA_APP_ID",
        "ADZUNA_APP_KEY",
        "JOOBLE_API_KEY",
        "LINKEDIN_PASSWORD",
    )
    secrets: list[str] = []
    for k in secret_env_keys:
        val = os.environ.get(k, "").strip()
        if len(val) >= 4:
            secrets.append(val)
    for extra in extra_secrets:
        s = str(extra or "").strip()
        if len(s) >= 4:
            secrets.append(s)

    for secret in sorted(set(secrets), key=len, reverse=True):
        result = result.replace(secret, "[REDACTED]")

    result = re.sub(
        r"((?:[?&]|^|\s)(?:api_key|app_key|app_id|token|key)=)([^&\s'\"]+)",
        r"\1[REDACTED]",
        result,
        flags=re.I,
    )
    result = re.sub(
        r"(https?://[^/\s]*jooble\.org/api/)([^/?#\s'\"]+)",
        r"\1[REDACTED]",
        result,
        flags=re.I,
    )
    return result


def save_perfil(perfil: dict) -> None:
    """Salva config/perfil_busca.json formatado em UTF-8."""
    atomic_write_json(PERFIL_PATH, perfil)


def load_curriculo_base(config_path: Path | None = None) -> dict:
    """Lê config/curriculo_base.json (ou caminho informado) com instrução caso falte."""
    path = config_path or CURRICULO_BASE_PATH
    if not path.exists():
        raise FileNotFoundError(
            f"Arquivo não encontrado: {path}. "
            "Execute `python3 scripts/setup.py` e personalize config/curriculo_base.json."
        )
    return json.loads(path.read_text(encoding="utf-8"))


def get_linkedin_credentials(perfil: dict | None = None) -> tuple[str, str]:
    """Obtém credenciais do LinkedIn priorizando .env/variáveis de ambiente e fallback no JSON."""
    load_dotenv()
    auth = (perfil or {}).get("linkedin_auth", {})
    env_email_key = str(auth.get("env_email") or "LINKEDIN_EMAIL").strip()
    env_pass_key = str(auth.get("env_senha") or "LINKEDIN_PASSWORD").strip()
    email = os.environ.get(env_email_key, "").strip()
    password = os.environ.get(env_pass_key, "").strip()
    if not email or is_placeholder(email):
        email = str(auth.get("email") or "").strip()
    if not password or is_placeholder(password):
        password = str(auth.get("senha") or "").strip()
    return ("" if is_placeholder(email) else email, "" if is_placeholder(password) else password)


def build_pdf_download_url(raw_pdf: str, perfil: dict | None = None) -> tuple[str, str | None]:
    """Retorna (rótulo, url) para link de download do PDF no GitHub Releases ou local."""
    raw = str(raw_pdf or "").strip()
    if not raw:
        return "", None
    filename = Path(raw).name
    if raw.startswith(("http://", "https://")):
        return f"Baixar {filename}", raw

    gh_cfg = (perfil or {}).get("github", {})
    if gh_cfg.get("habilitado") is False:
        return filename, None

    repo = str(gh_cfg.get("repo") or "").strip()
    tag = str(gh_cfg.get("release_tag") or "curriculos").strip()
    if not repo or is_placeholder(repo):
        return filename, None

    url = f"https://github.com/{repo}/releases/download/{tag}/{filename}"
    return f"Baixar {filename}", url


def find_chrome_bin() -> str | None:
    """Localiza o binário do Google Chrome / Chromium no sistema, ou retorna None."""
    load_dotenv()
    env_bin = os.environ.get("CHROME_BIN", "").strip()
    if env_bin and Path(env_bin).exists():
        return env_bin

    candidates = [
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
        "C:/Program Files/Google/Chrome/Application/chrome.exe",
        "C:/Program Files (x86)/Google/Chrome/Application/chrome.exe",
    ]
    for path in candidates:
        if Path(path).exists():
            return path

    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            return found

    return None


def ascii_lower(text: str) -> str:
    """Remove acentos e converte texto para minúsculas para comparação robusta."""
    norm = unicodedata.normalize("NFKD", text or "")
    return norm.encode("ascii", "ignore").decode("ascii").lower()


def slugify(text: str, max_len: int = 28) -> str:
    """Gera slug seguro para nomes de arquivo."""
    cleaned = ascii_lower(text)
    cleaned = re.sub(r"[^a-z0-9]+", "_", cleaned).strip("_")
    return cleaned[:max_len].strip("_") or "item"
