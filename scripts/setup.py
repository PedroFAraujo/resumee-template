#!/usr/bin/env python3
"""Onboarding, validação de ambiente e instalador da Skill do ecossistema resumee-template."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import common  # noqa: E402
import schemas  # noqa: E402


def validate_configs(perfil: dict[str, Any], cv_cfg: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Valida schemas JSON e consistência cruzada entre perfil_busca e curriculo_base."""
    issues: list[str] = []
    warnings: list[str] = []
    for err in schemas.validate_schema(perfil, "perfil_busca.schema.json"):
        issues.append(f"perfil_busca.json -> {err}")
    for err in schemas.validate_schema(cv_cfg, "curriculo_base.schema.json"):
        issues.append(f"curriculo_base.json -> {err}")
    cross_issues, cross_warnings = schemas.validate_cross_references(perfil, cv_cfg)
    issues.extend(cross_issues)
    warnings.extend(cross_warnings)
    return issues, warnings


def cmd_wizard(
    *,
    input_fn: Callable[[str], str] | None = None,
    output_fn: Callable[[str], Any] | None = None,
) -> int:
    """Wizard interativo no terminal para inicializar e personalizar perfil_busca.json e curriculo_base.json."""
    read_input = input_fn if input_fn is not None else input
    write_output = output_fn if output_fn is not None else print
    common.CURRICULOS_DIR.mkdir(parents=True, exist_ok=True)
    common.PERSONALIZADOS_DIR.mkdir(parents=True, exist_ok=True)
    common.PLANILHAS_DIR.mkdir(parents=True, exist_ok=True)
    _copy_if_missing(common.BASE_DIR / ".env.example", common.ENV_PATH)
    if not common.HISTORICO_PATH.exists():
        common.atomic_write_text(common.HISTORICO_PATH, '{\n  "vagas": {}\n}\n')

    perfil_src = common.PERFIL_PATH if common.PERFIL_PATH.exists() else common.PERFIL_EXAMPLE_PATH
    cv_src = common.CURRICULO_BASE_PATH if common.CURRICULO_BASE_PATH.exists() else common.CURRICULO_BASE_EXAMPLE_PATH
    perfil = json.loads(perfil_src.read_text(encoding="utf-8"))
    cv_cfg = json.loads(cv_src.read_text(encoding="utf-8"))

    def _ask(label: str, default: str = "") -> str:
        suffix = f" [{default}]" if default else ""
        try:
            ans = str(read_input(f"{label}{suffix}: ") or "").strip()
        except EOFError:
            ans = ""
        return ans if ans else default

    write_output("\n=== Wizard de Configuração — resumee-template ===")
    write_output("Pressione Enter para aceitar o valor padrão entre colchetes.\n")

    # 1) Dados básicos do candidato
    cand = perfil.setdefault("candidato", {})
    default_name = str(cand.get("nome") or "Maria Oliveira")
    default_email = str(cand.get("email") or "candidato@exemplo.com")
    default_city = str(cand.get("cidade") or "São Paulo – SP")
    default_lang = str(perfil.get("filtros_linkedin", {}).get("idioma") or "pt-BR")

    cand_name = _ask("Nome completo", default_name)
    cand_email = _ask("E-mail principal", default_email)
    cand_city = _ask("Cidade / UF", default_city)
    lang_raw = _ask("Idioma (pt-BR / en-US / es)", default_lang)
    cand_lang = lang_raw if lang_raw in ("pt-BR", "en-US", "es") else "pt-BR"

    cand["nome"] = cand_name
    cand["email"] = cand_email
    cand["cidade"] = cand_city

    # 2) Preferências de busca
    filtros = perfil.setdefault("filtros_linkedin", {})
    filtros["idioma"] = cand_lang
    frentes = perfil.get("frentes") or []
    old_primary_frente = str(frentes[0].get("nome") or "Operações e Processos") if frentes else "Operações e Processos"
    primary_frente = _ask("Frente principal de busca", old_primary_frente)

    default_terms = ", ".join(str(t) for t in (frentes[0].get("termos_busca") or frentes[0].get("buscas_booleanas") or ["Analista de Operações"])[:3]) if frentes else "Analista de Operações"
    roles_raw = _ask("Cargos / termos-alvo (separados por vírgula)", default_terms)
    target_roles = [r.strip() for r in roles_raw.split(",") if r.strip()] or ["Analista de Operações"]

    locs = filtros.get("localidades") or []
    default_models = ", ".join(locs[0].get("modelos") or ["Presencial", "Híbrido", "Remoto"]) if locs else "Presencial, Híbrido, Remoto"
    models_raw = _ask("Modelos aceitos (Presencial, Híbrido, Remoto)", default_models)
    models = [m.strip() for m in models_raw.split(",") if m.strip()] or ["Presencial", "Híbrido", "Remoto"]
    city_only = re.split(r"\s*[–—,-]\s*", cand_city)[0].strip()
    if locs:
        locs[0]["modelos"] = models
        if city_only:
            locs[0]["nome"] = f"{city_only} ({' / '.join(models)})"
    else:
        filtros["localidades"] = [{"nome": city_only or "Principal", "location": f"{city_only or 'São Paulo'}, Brasil", "modelos": models}]
    if city_only and not (filtros.get("cidades_permitidas_presencial") or []):
        filtros["cidades_permitidas_presencial"] = [city_only]

    default_sal = str(int(filtros.get("salario_minimo_clt") or 0))
    sal_raw = _ask("Salário mínimo CLT opcional (0 = sem filtro)", default_sal)
    sal_digits = re.sub(r"\D+", "", sal_raw)
    filtros["salario_minimo_clt"] = int(sal_digits) if sal_digits else 0

    if frentes:
        frentes[0]["nome"] = primary_frente
        frentes[0]["buscas_booleanas"] = target_roles
        frentes[0]["termos_busca"] = target_roles
    else:
        perfil["frentes"] = [{
            "nome": primary_frente,
            "cv_pdf": "curriculos/CV_Principal.pdf",
            "buscas_booleanas": target_roles,
            "termos_busca": target_roles,
        }]

    if primary_frente != old_primary_frente:
        for src_cfg in (perfil.get("fontes_externas") or {}).values():
            if not isinstance(src_cfg, dict):
                continue
            for lk in ("termos", "queries"):
                for qitem in src_cfg.get(lk) or []:
                    if isinstance(qitem, dict) and str(qitem.get("frente") or "").strip() == old_primary_frente:
                        qitem["frente"] = primary_frente

    # 3) Integrações opcionais
    gs_cfg = perfil.setdefault("google_sheets", {})
    gs_id = _ask("Google Sheets ID (Enter para criar depois)", str(gs_cfg.get("spreadsheet_id") or ""))
    gs_cfg["spreadsheet_id"] = gs_id
    if gs_id and not str(gs_cfg.get("spreadsheet_url") or "").strip():
        gs_cfg["spreadsheet_url"] = f"https://docs.google.com/spreadsheets/d/{gs_id}/edit"
    gs_cfg["titulo_planilha"] = f"Vagas LinkedIn - {cand_name}"
    gs_cfg["compartilhado_com"] = cand_email

    gh_cfg = perfil.setdefault("github", {})
    default_repo = str(gh_cfg.get("repo") or "")
    gh_repo = _ask("GitHub usuario/repo para PDFs (ex.: seuusuario/curriculos)", default_repo)
    if gh_repo:
        gh_cfg["repo"] = gh_repo
        if "/" in gh_repo:
            gh_cfg["usuario"] = gh_repo.split("/", 1)[0].strip()

    notif_cfg = perfil.setdefault("notificacao_email", {})
    notif_dest = _ask("E-mail destinatário do relatório diário", cand_email)
    notif_cfg["destinatario"] = notif_dest

    # Sincroniza curriculo_base.json
    cv_cand = cv_cfg.setdefault("candidato", {})
    cv_cand["nome_completo"] = cand_name.upper()
    cv_cand["prefixo_arquivo"] = common.slugify(cand_name.split()[0] if cand_name.split() else "Candidato", max_len=20)
    cv_cand["idioma_html"] = cand_lang
    cv_cand["linha_contato"] = f"{cand_city} • {cand_email} • {cand.get('linkedin') or 'linkedin.com/in/seu-perfil'}"

    req_terms = list((cv_cfg.get("verificacao_pdf") or {}).get("termos_obrigatorios") or [])
    if req_terms:
        req_terms[0] = cand_name.upper()
    else:
        req_terms = [cand_name.upper()]
    cv_cfg.setdefault("verificacao_pdf", {})["termos_obrigatorios"] = req_terms

    mestres = cv_cfg.get("curriculos_mestres") or []
    if mestres:
        mestres[0]["frente"] = primary_frente
    else:
        cv_cfg["curriculos_mestres"] = [{
            "slug": "CV_Principal",
            "frente": primary_frente,
            "subtitulo": primary_frente.upper(),
            "resumo": "Profissional focado em resultados e melhoria contínua.",
            "skills": " • ".join(cv_cfg.get("skills_padrao") or ["Gestão de Processos"]),
        }]

    common.atomic_write_json(common.PERFIL_PATH, perfil)
    common.atomic_write_json(common.CURRICULO_BASE_PATH, cv_cfg)

    issues, warnings = validate_configs(perfil, cv_cfg)
    write_output(f"\nArquivos salvos:\n  - {common.PERFIL_PATH}\n  - {common.CURRICULO_BASE_PATH}")
    if issues:
        write_output("\nErros de validação encontrados:")
        for item in issues:
            write_output(f"  [ERRO] {item}")
    else:
        write_output("\nValidação de schema e referências cruzadas: OK!")
    if warnings:
        write_output("\nAvisos:")
        for item in warnings:
            write_output(f"  [AVISO] {item}")

    write_output("\nPróximos passos:")
    write_output("  1. Defina LINKEDIN_EMAIL e LINKEDIN_PASSWORD em .env.")
    write_output("  2. Rode `uv run resumee doctor` para validar ferramentas e autenticação.")
    write_output("  3. Rode `uv run resumee build-cvs` para gerar os currículos mestres em PDF.")
    return 0 if not issues else 1


def _copy_if_missing(src: Path, dst: Path) -> str:
    if dst.exists():
        return "exists"
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)
    return "created"


def cmd_init() -> dict:
    """Cria arquivos iniciais de configuração a partir dos exemplos e prepara diretórios."""
    common.CURRICULOS_DIR.mkdir(parents=True, exist_ok=True)
    common.PERSONALIZADOS_DIR.mkdir(parents=True, exist_ok=True)
    common.PLANILHAS_DIR.mkdir(parents=True, exist_ok=True)

    results = {
        "perfil_busca.json": _copy_if_missing(common.PERFIL_EXAMPLE_PATH, common.PERFIL_PATH),
        "curriculo_base.json": _copy_if_missing(common.CURRICULO_BASE_EXAMPLE_PATH, common.CURRICULO_BASE_PATH),
        ".env": _copy_if_missing(common.BASE_DIR / ".env.example", common.ENV_PATH),
    }

    if not common.HISTORICO_PATH.exists():
        common.atomic_write_text(common.HISTORICO_PATH, '{\n  "vagas": {}\n}\n')
        results["historico_vagas.json"] = "created"
    else:
        results["historico_vagas.json"] = "exists"

    print("Setup inicial concluído:")
    for name, status in results.items():
        tag = "criado" if status == "created" else "já existia (preservado)"
        print(f"  - {name}: {tag}")

    print("\nPróximos passos:")
    print("  1. Edite config/perfil_busca.json com seus dados, frentes, buscas e integrações.")
    print("  2. Edite config/curriculo_base.json com suas experiências, formação e tags.")
    print("  3. Defina LINKEDIN_EMAIL e LINKEDIN_PASSWORD no arquivo .env.")
    print("  4. Gere os CVs mestres: uv run --with python-docx --with pypdf --with playwright scripts/generate_cvs.py")
    print("  5. Valide tudo com: python3 scripts/setup.py --validate")
    return results


def _check_tool(cmd: list[str], timeout: int = 15) -> bool:
    exe = shutil.which(cmd[0])
    if not exe:
        return False
    if len(cmd) == 1:
        return True
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False
    return res.returncode == 0


def _check_mcp_config(mcp_path: Path | None = None) -> tuple[bool, list[str]]:
    """Verifica se ~/.gemini/config/mcp_config.json aponta --output-dir do Playwright para o projeto."""
    path = (mcp_path or Path("~/.gemini/config/mcp_config.json")).expanduser()
    if not path.exists():
        return False, [f"Arquivo MCP não encontrado ({path}) — configure o servidor 'playwright' antes de rodar no Antigravity."]
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return False, [f"mcp_config.json com JSON inválido ({path}): {exc}"]

    servers = raw.get("mcpServers") if isinstance(raw.get("mcpServers"), dict) else raw
    pw = servers.get("playwright") if isinstance(servers, dict) else None
    if not isinstance(pw, dict):
        return False, [f"Servidor 'playwright' não configurado em {path}."]

    args = [str(a) for a in (pw.get("args") or [])]
    warnings: list[str] = []
    expected_out = str(common.BASE_DIR / ".playwright-mcp")
    if "--output-dir" in args:
        idx = args.index("--output-dir")
        actual_out = args[idx + 1] if idx + 1 < len(args) else ""
        if actual_out and Path(actual_out).expanduser().resolve() != Path(expected_out).resolve():
            warnings.append(f"mcp_config.json -> playwright --output-dir aponta para '{actual_out}' (esperado: '{expected_out}').")
    else:
        warnings.append(f"mcp_config.json -> playwright sem '--output-dir {expected_out}'.")

    if "--allow-unrestricted-file-access" not in args:
        warnings.append("mcp_config.json -> playwright sem '--allow-unrestricted-file-access' (necessário para upload de PDF no Easy Apply).")

    return True, warnings


def _parse_gh_active_account(output: str) -> str:
    """Extrai o usuário ativo da saída de `gh auth status`."""
    current_user = ""
    first_user = ""
    for line in str(output or "").splitlines():
        m = re.search(r"Logged in to [^\s]+ account ([^\s(]+)", line)
        if m:
            current_user = m.group(1).strip()
            if not first_user:
                first_user = current_user
        elif current_user and re.search(r"Active account:\s*true", line, re.I):
            return current_user
    return first_user


def _check_google_cli_auth(cli_name: str, account: str = "") -> str:
    """Verifica autenticação das CLIs gsheets/gmail sem mutação."""
    env = dict(os.environ)
    if account:
        env["AGY_ACCOUNT"] = account
    try:
        res = subprocess.run(
            [cli_name, "auth", "status", "--json"],
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
    except subprocess.TimeoutExpired:
        return "timeout"
    except OSError:
        return "unauthenticated"
    if res.returncode != 0:
        return "unauthenticated"
    out = (res.stdout or "").strip()
    if out:
        try:
            payload = json.loads(out)
            if isinstance(payload, dict) and "authenticated" in payload:
                return "authenticated" if payload.get("authenticated") else "unauthenticated"
        except json.JSONDecodeError:
            pass
    return "authenticated"


def _check_cli_auth(perfil: dict, tools: dict) -> dict[str, str]:
    """Verifica autenticação das CLIs habilitadas sem realizar mutações."""
    auth_status: dict[str, str] = {}
    gh_cfg = perfil.get("github", {}) if perfil else {}
    if gh_cfg.get("habilitado", True) and tools.get("gh"):
        try:
            res = subprocess.run(
                ["gh", "auth", "status"],
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
            )
            if res.returncode != 0:
                auth_status["gh"] = "unauthenticated"
            else:
                expected_user = str(gh_cfg.get("usuario") or "").strip()
                active_user = _parse_gh_active_account(f"{res.stdout}\n{res.stderr}")
                if (
                    expected_user
                    and not common.is_placeholder(expected_user)
                    and active_user
                    and active_user.lower() != expected_user.lower()
                ):
                    auth_status["gh"] = f"wrong_account:{active_user}"
                else:
                    auth_status["gh"] = "authenticated"
        except subprocess.TimeoutExpired:
            auth_status["gh"] = "timeout"

    gs_cfg = perfil.get("google_sheets", {}) if perfil else {}
    if gs_cfg.get("habilitado", True) and tools.get("gsheets"):
        notif_cfg = perfil.get("notificacao_email", {}) if perfil else {}
        gs_acc = str(gs_cfg.get("conta_google") or notif_cfg.get("remetente") or "").strip()
        if common.is_placeholder(gs_acc):
            gs_acc = ""
        auth_status["gsheets"] = _check_google_cli_auth("gsheets", gs_acc)

    notif_cfg = perfil.get("notificacao_email", {}) if perfil else {}
    if notif_cfg.get("habilitado", True) and tools.get("gmail"):
        gm_acc = str(notif_cfg.get("remetente") or "").strip()
        if common.is_placeholder(gm_acc):
            gm_acc = ""
        auth_status["gmail"] = _check_google_cli_auth("gmail", gm_acc)

    return auth_status


def cmd_validate(as_json: bool = False, mcp_config_path: Path | None = None) -> int:
    """Valida schemas, referências cruzadas, placeholders, MCP, ferramentas e CLIs."""
    common.load_dotenv()
    issues: list[str] = []
    warnings: list[str] = []

    perfil: dict = {}
    if not common.PERFIL_PATH.exists():
        issues.append(f"{common.PERFIL_PATH} não encontrado (rode `python3 scripts/setup.py`).")
    else:
        try:
            perfil = common.load_perfil()
            for err in schemas.validate_schema(perfil, "perfil_busca.schema.json"):
                issues.append(f"perfil_busca.json -> {err}")
        except json.JSONDecodeError as exc:
            issues.append(f"{common.PERFIL_PATH} com JSON inválido: {exc}")

    cv_cfg: dict = {}
    if not common.CURRICULO_BASE_PATH.exists():
        issues.append(f"{common.CURRICULO_BASE_PATH} não encontrado (rode `python3 scripts/setup.py`).")
    else:
        try:
            cv_cfg = common.load_curriculo_base()
            for err in schemas.validate_schema(cv_cfg, "curriculo_base.schema.json"):
                issues.append(f"curriculo_base.json -> {err}")
        except json.JSONDecodeError as exc:
            issues.append(f"{common.CURRICULO_BASE_PATH} com JSON inválido: {exc}")

    if perfil:
        cand = perfil.get("candidato", {})
        if common.is_placeholder(cand.get("nome")):
            warnings.append("candidato.nome em perfil_busca.json ainda usa valor de exemplo.")
        if common.is_placeholder(cand.get("email")):
            warnings.append("candidato.email em perfil_busca.json ainda usa valor de exemplo.")
        if common.is_placeholder(cand.get("linkedin")):
            warnings.append("candidato.linkedin em perfil_busca.json ainda usa valor de exemplo.")

        email_auth, pass_auth = common.get_linkedin_credentials(perfil)
        if perfil.get("linkedin_auth", {}).get("auto_login", True) and (not email_auth or not pass_auth):
            warnings.append("Credenciais do LinkedIn não definidas (.env LINKEDIN_EMAIL / LINKEDIN_PASSWORD).")

        gh = perfil.get("github", {})
        if gh.get("habilitado", True) and (common.is_placeholder(gh.get("usuario")) or common.is_placeholder(gh.get("repo"))):
            warnings.append("github.usuario / github.repo ainda usam placeholders em perfil_busca.json.")

        notif = perfil.get("notificacao_email", {})
        if notif.get("habilitado", True):
            if common.is_placeholder(notif.get("destinatario")):
                warnings.append("notificacao_email.destinatario ainda usa placeholder.")
            if common.is_placeholder(notif.get("remetente")):
                warnings.append("notificacao_email.remetente ainda usa placeholder (ou deixe vazio para conta padrão).")

        gs = perfil.get("google_sheets", {})
        if gs.get("habilitado", True) and not str(gs.get("spreadsheet_id") or "").strip():
            warnings.append("google_sheets.spreadsheet_id vazio — execute `uv run --with openpyxl scripts/gsheets_sync.py init`.")

        for frente in perfil.get("frentes", []):
            pdf_p = common.resolve_path(frente.get("cv_pdf", ""))
            if not pdf_p.exists():
                warnings.append(f"CV mestre da frente '{frente.get('nome')}' ainda não gerado: {pdf_p}")

        cross_issues, cross_warnings = schemas.validate_cross_references(perfil, cv_cfg)
        issues.extend(cross_issues)
        warnings.extend(cross_warnings)

    if cv_cfg:
        cand_cv = cv_cfg.get("candidato", {})
        if common.is_placeholder(cand_cv.get("nome_completo")):
            warnings.append("candidato.nome_completo em curriculo_base.json ainda usa valor de exemplo.")

    tools = {
        "python3": _check_tool(["python3", "--version"]),
        "uv": _check_tool(["uv", "--version"]),
        "node": _check_tool(["node", "--version"]),
        "npx": _check_tool(["npx", "--version"]),
        "gh": _check_tool(["gh", "--version"]),
        "gsheets": _check_tool(["gsheets", "--help"]),
        "gmail": _check_tool(["gmail", "--help"]),
        "chrome_bin": common.find_chrome_bin(),
    }

    mcp_ok, mcp_warnings = _check_mcp_config(mcp_config_path)
    warnings.extend(mcp_warnings)

    cli_auth = _check_cli_auth(perfil, tools)
    gh_auth = cli_auth.get("gh", "")
    if gh_auth in ("unauthenticated", "timeout"):
        warnings.append("GitHub CLI (`gh`) não autenticado — rode `gh auth login --hostname github.com --web`.")
    elif gh_auth.startswith("wrong_account:"):
        active_gh = gh_auth.split(":", 1)[1]
        expected_gh = str((perfil or {}).get("github", {}).get("usuario") or "").strip()
        warnings.append(
            f"GitHub CLI (`gh`) ativo na conta '{active_gh}', mas github.usuario='{expected_gh}' — rode `gh auth switch --user {expected_gh}`."
        )

    if cli_auth.get("gsheets") in ("unauthenticated", "timeout"):
        warnings.append("Google Sheets CLI (`gsheets`) não autenticado — rode `gsheets auth login` ou reconecte o plugin.")
    if cli_auth.get("gmail") in ("unauthenticated", "timeout"):
        warnings.append("Gmail CLI (`gmail`) não autenticado — rode `gmail auth login` ou reconecte o plugin.")

    ext_keys = {
        "SERPAPI_API_KEY": bool(os.environ.get("SERPAPI_API_KEY", "").strip()),
        "ADZUNA_APP_ID+KEY": bool(os.environ.get("ADZUNA_APP_ID", "").strip() and os.environ.get("ADZUNA_APP_KEY", "").strip()),
        "JOOBLE_API_KEY": bool(os.environ.get("JOOBLE_API_KEY", "").strip()),
    }

    report = {
        "base_dir": str(common.BASE_DIR),
        "profile": common.PROFILE_NAME or "default",
        "profile_dir": str(common.PROFILE_DIR),
        "valid": len(issues) == 0,
        "issues": issues,
        "warnings": warnings,
        "tools": tools,
        "mcp_playwright_ok": mcp_ok,
        "cli_auth": cli_auth,
        "external_api_keys": ext_keys,
    }

    if as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if not issues else 1

    print(f"Projeto: {common.BASE_DIR}")
    print("\nFerramentas:")
    for name, val in tools.items():
        status = f"OK ({val})" if isinstance(val, str) else ("OK" if val else "NÃO ENCONTRADO")
        print(f"  - {name}: {status}")

    print("\nChaves opcionais de conectores externos (.env):")
    for name, present in ext_keys.items():
        print(f"  - {name}: {'configurada' if present else 'não configurada (opcional)'}")

    if issues:
        print("\nErros bloqueantes:")
        for item in issues:
            print(f"  [ERRO] {item}")

    if warnings:
        print("\nPendências de personalização / inicialização:")
        for item in warnings:
            print(f"  [AVISO] {item}")

    if not issues and not warnings:
        print("\nTudo configurado e pronto para uso!")

    return 0 if not issues else 1


def cmd_install_skill(skill_name: str, dest_root: Path) -> None:
    """Instala a skill parametrizada a partir de skill/SKILL.template.md."""
    template_path = common.BASE_DIR / "skill" / "SKILL.template.md"
    if not template_path.exists():
        raise FileNotFoundError(f"Template da skill não encontrado: {template_path}")

    perfil = common.load_perfil(required=False)
    candidate_name = str(perfil.get("candidato", {}).get("nome") or "Candidato(a)").strip()

    content = template_path.read_text(encoding="utf-8")
    content = (
        content.replace("{{SKILL_NAME}}", skill_name)
        .replace("{{PROJECT_DIR}}", str(common.BASE_DIR))
        .replace("{{CANDIDATE_NAME}}", candidate_name)
    )

    out_dir = dest_root.expanduser() / skill_name
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / "SKILL.md"
    out_file.write_text(content, encoding="utf-8")

    mcp_snippet = {
        "playwright": {
            "command": "npx",
            "args": [
                "@playwright/mcp@latest",
                "--output-dir",
                str(common.PLAYWRIGHT_DIR),
                "--allow-unrestricted-file-access",
            ],
        }
    }

    print(f"Skill instalada em: {out_file}")
    print(f"Comando no chat: /{skill_name}")
    print("\nCertifique-se de que seu ~/.gemini/config/mcp_config.json contenha:")
    print(json.dumps(mcp_snippet, ensure_ascii=False, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser(description="Setup e validação do ecossistema resumee-template")
    parser.add_argument("--profile", default=None, help="Nome opcional do perfil em profiles/<nome>/")
    parser.add_argument("--profile-dir", default=None, help="Caminho explícito opcional para diretório do perfil")
    parser.add_argument("--wizard", action="store_true", help="Assistente interativo guiado para configurar perfil e currículo")
    parser.add_argument("--validate", action="store_true", help="Valida configurações e ferramentas")
    parser.add_argument("--json", action="store_true", help="Saída em JSON (com --validate)")
    parser.add_argument("--install-skill", action="store_true", help="Instala a skill no diretório de skills do Antigravity")
    parser.add_argument("--skill-name", default="linkedin_vagas", help="Nome do comando/pasta da skill (padrão: linkedin_vagas)")
    parser.add_argument("--dest", default="~/.gemini/config/skills", help="Diretório raiz das skills")
    args = parser.parse_args()

    if args.profile or args.profile_dir:
        common.configure_profile(profile=args.profile, profile_dir=args.profile_dir)

    if args.install_skill:
        cmd_install_skill(args.skill_name, Path(args.dest))
    elif args.wizard:
        sys.exit(cmd_wizard())
    elif args.validate:
        sys.exit(cmd_validate(as_json=args.json))
    else:
        cmd_init()


if __name__ == "__main__":
    main()
