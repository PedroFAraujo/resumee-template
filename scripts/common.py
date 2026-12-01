#!/usr/bin/env python3
"""Utilitários e caminhos compartilhados pelos scripts do ecossistema resumee-template."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
import datetime as dt
import json
import os
import re
import shutil
import sys
import tempfile
import unicodedata
from pathlib import Path
from typing import Any, Literal

BASE_DIR = Path(__file__).resolve().parent.parent
PERFIL_EXAMPLE_PATH = BASE_DIR / "config" / "perfil_busca.example.json"
CURRICULO_BASE_EXAMPLE_PATH = BASE_DIR / "config" / "curriculo_base.example.json"

PROFILE_NAME: str = ""
PROFILE_DIR: Path = BASE_DIR
CONFIG_DIR = BASE_DIR / "config"
CURRICULOS_DIR = BASE_DIR / "curriculos"
PERSONALIZADOS_DIR = CURRICULOS_DIR / "personalizados"
PLANILHAS_DIR = BASE_DIR / "planilhas"
PLAYWRIGHT_DIR = BASE_DIR / ".playwright-mcp"

PERFIL_PATH = CONFIG_DIR / "perfil_busca.json"
CURRICULO_BASE_PATH = CONFIG_DIR / "curriculo_base.json"
FEEDBACK_PATH = CONFIG_DIR / "rejeicoes_feedback.json"
HISTORICO_PATH = PLANILHAS_DIR / "historico_vagas.json"
DB_PATH = PLANILHAS_DIR / "vagas.db"
XLSX_PATH = PLANILHAS_DIR / "vagas_linkedin.xlsx"
CSV_PATH = PLANILHAS_DIR / "vagas_linkedin.csv"
ENV_PATH = BASE_DIR / ".env"
EXTERNAL_JOBS_PATH = PLAYWRIGHT_DIR / "external_jobs.json"


@dataclass(frozen=True)
class ProfilePaths:
    profile_name: str
    profile_dir: Path
    config_dir: Path
    curriculos_dir: Path
    personalizados_dir: Path
    planilhas_dir: Path
    playwright_dir: Path
    perfil_path: Path
    curriculo_base_path: Path
    feedback_path: Path
    historico_path: Path
    db_path: Path
    xlsx_path: Path
    csv_path: Path
    env_path: Path
    external_jobs_path: Path


def configure_profile(profile: str | None = None, profile_dir: str | Path | None = None) -> ProfilePaths:
    """Configura caminhos do projeto para o perfil padrão (raiz) ou para um perfil isolado."""
    global PROFILE_NAME, PROFILE_DIR, CONFIG_DIR, CURRICULOS_DIR, PERSONALIZADOS_DIR
    global PLANILHAS_DIR, PLAYWRIGHT_DIR, PERFIL_PATH, CURRICULO_BASE_PATH
    global FEEDBACK_PATH, HISTORICO_PATH, DB_PATH, XLSX_PATH, CSV_PATH, ENV_PATH, EXTERNAL_JOBS_PATH

    raw_dir = str(profile_dir or os.environ.get("RESUMEE_PROFILE_DIR", "") or "").strip()
    raw_name = str(profile or os.environ.get("RESUMEE_PROFILE", "") or "").strip()

    if raw_dir:
        pdir = Path(raw_dir).expanduser().resolve()
        pname = slugify(pdir.name, max_len=40)
        pw_dir = BASE_DIR / ".playwright-mcp" / "profiles" / pname
    elif raw_name:
        pname = slugify(raw_name, max_len=40)
        pdir = BASE_DIR / "profiles" / pname
        pw_dir = BASE_DIR / ".playwright-mcp" / "profiles" / pname
    else:
        pname = ""
        pdir = BASE_DIR
        pw_dir = BASE_DIR / ".playwright-mcp"

    PROFILE_NAME = pname
    PROFILE_DIR = pdir
    CONFIG_DIR = pdir / "config"
    CURRICULOS_DIR = pdir / "curriculos"
    PERSONALIZADOS_DIR = CURRICULOS_DIR / "personalizados"
    PLANILHAS_DIR = pdir / "planilhas"
    PLAYWRIGHT_DIR = pw_dir

    PERFIL_PATH = CONFIG_DIR / "perfil_busca.json"
    CURRICULO_BASE_PATH = CONFIG_DIR / "curriculo_base.json"
    FEEDBACK_PATH = CONFIG_DIR / "rejeicoes_feedback.json"
    HISTORICO_PATH = PLANILHAS_DIR / "historico_vagas.json"
    DB_PATH = PLANILHAS_DIR / "vagas.db"
    XLSX_PATH = PLANILHAS_DIR / "vagas_linkedin.xlsx"
    CSV_PATH = PLANILHAS_DIR / "vagas_linkedin.csv"
    ENV_PATH = pdir / ".env"
    EXTERNAL_JOBS_PATH = PLAYWRIGHT_DIR / "external_jobs.json"

    paths = ProfilePaths(
        profile_name=PROFILE_NAME,
        profile_dir=PROFILE_DIR,
        config_dir=CONFIG_DIR,
        curriculos_dir=CURRICULOS_DIR,
        personalizados_dir=PERSONALIZADOS_DIR,
        planilhas_dir=PLANILHAS_DIR,
        playwright_dir=PLAYWRIGHT_DIR,
        perfil_path=PERFIL_PATH,
        curriculo_base_path=CURRICULO_BASE_PATH,
        feedback_path=FEEDBACK_PATH,
        historico_path=HISTORICO_PATH,
        db_path=DB_PATH,
        xlsx_path=XLSX_PATH,
        csv_path=CSV_PATH,
        env_path=ENV_PATH,
        external_jobs_path=EXTERNAL_JOBS_PATH,
    )

    tracker_mod: Any = sys.modules.get("tracker")
    if tracker_mod is not None:
        tracker_mod.PLANILHAS_DIR = PLANILHAS_DIR
        tracker_mod.XLSX_PATH = XLSX_PATH
        tracker_mod.CSV_PATH = CSV_PATH
        tracker_mod.HISTORICO_PATH = HISTORICO_PATH
        tracker_mod.DB_PATH = DB_PATH

    prep_mod: Any = sys.modules.get("prepare_collector")
    if prep_mod is not None:
        prep_mod.DEFAULT_OUT = PLAYWRIGHT_DIR / "run_collector.js"
        prep_mod.DEFAULT_FINISH_OUT = PLAYWRIGHT_DIR / "run_easy_apply_finish.js"

    col_common: Any = sys.modules.get("collectors.common")
    if col_common is not None:
        col_common.PERFIL_PATH = PERFIL_PATH
        col_common.FEEDBACK_PATH = FEEDBACK_PATH
        col_common.ENV_PATH = ENV_PATH
        col_common.DEFAULT_OUT = EXTERNAL_JOBS_PATH

    return paths


def resolve_profile_file(perfil: dict | None, key: str, default_path: Path) -> Path:
    """Resolve override em perfil['arquivos'][key] relativo a PROFILE_DIR, ou retorna default_path."""
    arquivos = (perfil or {}).get("arquivos")
    if not isinstance(arquivos, dict):
        return default_path
    raw = str(arquivos.get(key) or "").strip()
    if not raw:
        return default_path
    return resolve_path(raw)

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
    """Carrega variáveis de .env (do perfil ativo e fallback da raiz) sem sobrescrever variáveis já definidas."""
    candidates = [env_path] if env_path is not None else [ENV_PATH, *( [BASE_DIR / ".env"] if PROFILE_DIR != BASE_DIR else [] )]
    loaded: dict[str, str] = {}
    for path in candidates:
        if not path.exists():
            continue
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                value = value[1:-1]
            if key not in loaded:
                loaded[key] = value
            if key and key not in os.environ:
                os.environ[key] = value
    return loaded


def resolve_path(raw: str | Path) -> Path:
    """Resolve caminho relativo em relação ao diretório do perfil ativo, preservando absolutos."""
    p = Path(raw)
    return p if p.is_absolute() else (PROFILE_DIR / p)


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
    """Obtém credenciais do LinkedIn respeitando linkedin_auth.usar_env e fallback seguro."""
    auth = (perfil or {}).get("linkedin_auth", {})
    usar_env = auth.get("usar_env", True) is not False
    email = ""
    password = ""
    if usar_env:
        load_dotenv()
        env_email_key = str(auth.get("env_email") or "LINKEDIN_EMAIL").strip()
        env_pass_key = str(auth.get("env_senha") or "LINKEDIN_PASSWORD").strip()
        email = os.environ.get(env_email_key, "").strip()
        password = os.environ.get(env_pass_key, "").strip()
    if not email or is_placeholder(email):
        email = str(auth.get("email") or "").strip()
    if not password or is_placeholder(password):
        password = str(auth.get("senha") or "").strip()
    return ("" if is_placeholder(email) else email, "" if is_placeholder(password) else password)


def resolve_pdf_provider(perfil: dict | None = None) -> Literal["github", "gdrive", "local"]:
    """Resolve o provedor de hospedagem de PDFs ('github', 'gdrive' ou 'local')."""
    cfg = perfil or {}
    hosp = cfg.get("hospedagem_pdf", {})
    raw_prov = str(hosp.get("provedor") or "").strip().lower() if isinstance(hosp, dict) else ""
    if raw_prov in ("github", "gdrive", "local"):
        return raw_prov  # type: ignore[return-value]
    gh_cfg = cfg.get("github", {})
    if isinstance(gh_cfg, dict) and gh_cfg.get("habilitado") is False:
        return "local"
    return "github"


def resolve_release_tag(
    perfil: dict | None = None,
    *,
    ref_date: dt.date | None = None,
) -> str:
    """Resolve a tag de release do GitHub ('unica' por padrão legado, ou 'mensal' -> tag-YYYY-MM)."""
    gh_cfg = (perfil or {}).get("github", {})
    base_tag = str(gh_cfg.get("release_tag") or "curriculos").strip() or "curriculos"
    strategy = str(gh_cfg.get("release_estrategia") or "unica").strip().lower()
    if strategy == "mensal":
        d = ref_date or dt.date.today()
        return f"{base_tag}-{d:%Y-%m}"
    return base_tag


def build_pdf_download_url(
    raw_pdf: str,
    perfil: dict | None = None,
    *,
    job: dict[str, Any] | None = None,
) -> tuple[str, str | None]:
    """Retorna (rótulo, url) para download do PDF no provedor configurado ou local."""
    raw = str(raw_pdf or "").strip()
    if not raw:
        return "", None
    filename = Path(raw).name
    if raw.startswith(("http://", "https://")):
        return f"Baixar {filename}", raw

    if isinstance(job, dict):
        saved_url = str(job.get("pdf_download_url") or "").strip()
        if saved_url.startswith(("http://", "https://")):
            return f"Baixar {filename}", saved_url

    provider = resolve_pdf_provider(perfil)
    if provider == "local":
        return filename, None

    if provider == "gdrive":
        return filename, None

    gh_cfg = (perfil or {}).get("github", {})
    if isinstance(gh_cfg, dict) and gh_cfg.get("habilitado") is False:
        return filename, None

    repo = str(gh_cfg.get("repo") or "").strip() if isinstance(gh_cfg, dict) else ""
    tag = (
        str(job.get("pdf_release_tag") or "").strip()
        if isinstance(job, dict)
        else ""
    ) or resolve_release_tag(perfil)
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


configure_profile()
