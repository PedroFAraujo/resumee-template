"""Utilitários compartilhados, constantes e helpers HTTP dos coletores externos."""

from __future__ import annotations

import datetime as dt
import html
import json
import re
import sys
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import common as project_common  # noqa: E402
import rules  # noqa: E402
import tracker  # noqa: E402

BASE_DIR = project_common.BASE_DIR
PERFIL_PATH = project_common.PERFIL_PATH
FEEDBACK_PATH = project_common.FEEDBACK_PATH
ENV_PATH = project_common.ENV_PATH
DEFAULT_OUT = project_common.EXTERNAL_JOBS_PATH

ALL_SOURCES = (
    "gupy_portal",
    "gupy_empresas",
    "pandape_empresas",
    "solides_portal",
    "indeed",
    "glassdoor",
    "serpapi",
    "adzuna",
    "jooble",
)

SOURCE_PRIORITY = {
    "gupy_empresas": 1,
    "pandape_empresas": 2,
    "gupy_portal": 3,
    "solides_portal": 4,
    "serpapi": 5,
    "indeed": 6,
    "glassdoor": 7,
    "adzuna": 8,
    "jooble": 9,
}

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
)


def load_dotenv_safe(env_path: Path | None = None) -> None:
    """Carrega variáveis de .env sem sobrescrever variáveis já presentes no ambiente."""
    project_common.load_dotenv(env_path or ENV_PATH)


def norm_text(s: str) -> str:
    return rules.norm_text(s)


def default_state_name(perfil: dict | None) -> str:
    """Infere nome do estado principal a partir do perfil (sem hardcode de UF única)."""
    allowed = rules.infer_allowed_states(perfil)
    if allowed:
        first_uf = next(iter(sorted(allowed)))
        state_norm = rules.BR_STATES_CATALOG[first_uf][0]
        return state_norm.title()
    return ""


def default_city_state_label(perfil: dict | None) -> str:
    """Infere localidade padrão a partir de candidato.cidade ou localidades configuradas."""
    if not perfil:
        return ""
    cand_city = str(perfil.get("candidato", {}).get("cidade") or "").strip()
    if cand_city and not project_common.is_placeholder(cand_city):
        return cand_city
    for loc in perfil.get("filtros_linkedin", {}).get("localidades") or []:
        if isinstance(loc, dict):
            loc_str = str(loc.get("location") or "").strip()
            if loc_str and rules.norm_text(loc_str) not in ("brasil", "brazil"):
                return loc_str
    cities = perfil.get("filtros_linkedin", {}).get("cidades_permitidas_presencial") or []
    if cities:
        return str(cities[0]).strip()
    return ""


def default_country(perfil: dict | None) -> str:
    if not perfil:
        return "Brazil"
    return str(perfil.get("filtros_linkedin", {}).get("pais") or "Brazil").strip()


def default_language_code(perfil: dict | None) -> str:
    if not perfil:
        return "pt"
    raw = str(perfil.get("filtros_linkedin", {}).get("idioma") or "").strip().lower()
    if raw:
        return raw.split("-")[0]
    return "pt"


def clean_html(raw: str, max_len: int = 2200) -> str:
    txt = html.unescape(str(raw or ""))
    txt = re.sub(r"<br\s*/?>", " ", txt, flags=re.I)
    txt = re.sub(r"</(?:p|div|li|h[1-6]|tr)>", " ", txt, flags=re.I)
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt[:max_len]


def compute_dynamic_hours(perfil: dict, historico: dict) -> int:
    """Calcula janela dinâmica (>= 36h, máx 168h) pela última data registrada no histórico."""
    filtros = perfil.get("filtros_linkedin", {})
    base_h = max(36, int(filtros.get("janela_diaria_horas") or 24) + 12)
    vagas = historico.get("vagas", {})
    dates: list[dt.date] = []
    for v in vagas.values():
        d = tracker.parse_date_any(str(v.get("Data") or ""))
        if d is not None:
            dates.append(d)
    if not dates:
        first_days = int(filtros.get("janela_primeira_busca_dias") or 7)
        return min(168, max(base_h, first_days * 24))
    days_diff = max(0, (dt.date.today() - max(dates)).days)
    return min(168, max(base_h, days_diff * 24 + 24))


def _fetch_text(url: str, timeout: int = 18, headers: dict[str, str] | None = None) -> str:
    hdrs = {"User-Agent": USER_AGENT, "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="ignore")


def _post_json(url: str, payload: dict, timeout: int = 18) -> dict[str, Any]:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "User-Agent": USER_AGENT,
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="ignore"))


def _extract_next_data(html_body: str) -> dict[str, Any]:
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html_body, re.S)
    if not m:
        return {}
    try:
        return json.loads(m.group(1)).get("props", {}).get("pageProps", {}) or {}
    except json.JSONDecodeError:
        return {}


def _parse_iso_datetime(raw: str | None) -> dt.datetime | None:
    s = str(raw or "").strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(s)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed
    except ValueError:
        d = tracker.parse_date_any(s)
        if d is not None:
            return dt.datetime(d.year, d.month, d.day, tzinfo=dt.timezone.utc)
        return None


def _within_window(raw_date: str | None, hours: int) -> bool:
    parsed = _parse_iso_datetime(raw_date)
    if parsed is None:
        return True
    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours)
    return parsed >= cutoff


def _format_pub_date(raw_date: str | None) -> str:
    parsed = _parse_iso_datetime(raw_date)
    if parsed is not None:
        return parsed.date().isoformat()
    return dt.date.today().isoformat()


def _canonical_gupy_url(raw_url: str, job_id: Any = None, subdomain: str = "") -> str:
    url_str = str(raw_url or "").strip()
    if url_str:
        try:
            parts = urlsplit(url_str)
            host = parts.netloc.lower()
            if host.endswith(".gupy.io") and job_id is not None and str(job_id).isdigit():
                return f"https://{host}/jobs/{job_id}"
        except ValueError:
            pass
    if subdomain and job_id is not None and str(job_id).isdigit():
        return f"https://{subdomain}.gupy.io/jobs/{job_id}"
    return url_str


def _frente_cv_map(perfil: dict) -> dict[str, str]:
    return {f["nome"]: f.get("cv_pdf", "") for f in perfil.get("frentes", [])}


def _format_tipo_candidatura(portal_name: str) -> str:
    clean = str(portal_name or "").strip()
    if not clean:
        return "Externo"
    low = norm_text(clean)
    if "gupy" in low:
        return "Externo (Gupy)"
    if "infojobs" in low:
        return "Externo (InfoJobs)"
    if "catho" in low:
        return "Externo (Catho)"
    if "vagas.com" in low or low == "vagas":
        return "Externo (Vagas.com)"
    if "indeed" in low:
        return "Externo (Indeed)"
    if "glassdoor" in low:
        return "Externo (Glassdoor)"
    if "pandape" in low:
        return "Externo (Pandapé)"
    if "solides" in low:
        return "Externo (Sólides)"
    if "adzuna" in low:
        return "Externo (Adzuna)"
    if "jooble" in low:
        return "Externo (Jooble)"
    if "linkedin" in low:
        return "Externo (LinkedIn)"
    return f"Externo ({clean})"


def _infer_portal_from_url(url: str, fallback: str) -> str:
    low = str(url or "").lower()
    if "gupy.io" in low:
        return "Externo (Gupy)"
    if "infojobs" in low:
        return "Externo (InfoJobs)"
    if "catho" in low:
        return "Externo (Catho)"
    if "vagas.com" in low:
        return "Externo (Vagas.com)"
    if "pandape" in low:
        return "Externo (Pandapé)"
    if "solides" in low:
        return "Externo (Sólides)"
    if "indeed." in low:
        return "Externo (Indeed)"
    if "glassdoor." in low:
        return "Externo (Glassdoor)"
    if "linkedin." in low:
        return "Externo (LinkedIn)"
    return _format_tipo_candidatura(fallback)


def _normalize_candidate(
    *,
    fonte: str,
    tipo_candidatura: str,
    frente: str,
    cargo: str,
    empresa: str,
    localidade_modelo: str,
    data_publicacao: str,
    link_vaga: str,
    descricao: str,
    site_empresa: str = "Não informado",
    cv_pdf: str = "",
) -> dict[str, Any]:
    job_id = tracker.extract_job_id(link_vaga, empresa, cargo)
    return {
        "job_id": job_id,
        "fonte": fonte,
        "tipo_candidatura": tipo_candidatura,
        "origem": tracker.infer_origem(tipo_candidatura, link_vaga),
        "frente": frente,
        "cv_pdf": cv_pdf,
        "cargo": cargo.strip(),
        "empresa": empresa.strip(),
        "site_empresa": site_empresa.strip() or "Não informado",
        "localidade_modelo": localidade_modelo.strip(),
        "data_coleta": dt.date.today().isoformat(),
        "data_publicacao": data_publicacao,
        "link_vaga": link_vaga.strip(),
        "descricao": clean_html(descricao, max_len=2200),
    }


def _load_feedback(path: Path | None = None) -> dict[str, Any]:
    target = path or FEEDBACK_PATH
    if not target.exists():
        return {}
    try:
        return json.loads(target.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _extract_rejected_companies(feedback: dict[str, Any]) -> set[str]:
    companies: set[str] = set()
    for rej in feedback.get("rejeicoes", []) or []:
        emp = tracker.normalize_company_name(rej.get("empresa", ""))
        if emp and emp not in tracker.GENERIC_COMPANIES:
            companies.add(emp)
    return companies
