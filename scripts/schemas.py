"""Validação formal de schemas JSON e consistência cruzada de configurações."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import common  # noqa: E402

SCHEMAS_DIR = common.BASE_DIR / "config" / "schemas"


def _load_schema(schema_filename: str) -> dict[str, Any]:
    path = SCHEMAS_DIR / schema_filename
    return json.loads(path.read_text(encoding="utf-8"))


def _fallback_validate(data: Any, schema: dict[str, Any], path: str = "$") -> list[str]:
    """Validador estrutural leve em stdlib quando `jsonschema` não está instalado no Python do sistema."""
    errors: list[str] = []
    expected_type = schema.get("type")
    if expected_type == "object":
        if not isinstance(data, dict):
            return [f"{path}: esperado objeto JSON, recebido {type(data).__name__}"]
        for req in schema.get("required", []):
            if req not in data:
                errors.append(f"{path}.{req}: campo obrigatório ausente")
        props = schema.get("properties") or {}
        for key, sub_schema in props.items():
            if key in data:
                errors.extend(_fallback_validate(data[key], sub_schema, f"{path}.{key}"))
    elif expected_type == "array":
        if not isinstance(data, list):
            return [f"{path}: esperado array JSON, recebido {type(data).__name__}"]
        min_items = schema.get("minItems")
        if isinstance(min_items, int) and len(data) < min_items:
            errors.append(f"{path}: deve conter ao menos {min_items} item(ns)")
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for idx, item in enumerate(data):
                errors.extend(_fallback_validate(item, item_schema, f"{path}[{idx}]"))
    elif expected_type == "string":
        if not isinstance(data, str):
            errors.append(f"{path}: esperado string")
        elif schema.get("minLength") and len(data) < int(schema["minLength"]):
            errors.append(f"{path}: texto muito curto (mínimo {schema['minLength']})")
    elif expected_type == "boolean":
        if not isinstance(data, bool):
            errors.append(f"{path}: esperado boolean")
    elif expected_type == "integer":
        if isinstance(data, bool) or not isinstance(data, int):
            errors.append(f"{path}: esperado inteiro")
    elif expected_type == "number":
        if isinstance(data, bool) or not isinstance(data, (int, float)):
            errors.append(f"{path}: esperado número")
    return errors


def validate_schema(data: dict[str, Any], schema_filename: str) -> list[str]:
    """Valida um dicionário contra o JSON Schema informado em config/schemas/."""
    schema = _load_schema(schema_filename)
    try:
        from jsonschema import Draft202012Validator  # type: ignore

        validator = Draft202012Validator(schema)
        errs = sorted(validator.iter_errors(data), key=lambda e: list(e.path))
        formatted: list[str] = []
        for err in errs:
            loc = ".".join(str(p) for p in err.path) or "$"
            formatted.append(f"{loc}: {err.message}")
        return formatted
    except ImportError:
        return _fallback_validate(data, schema)


def _collect_cv_text(cv_cfg: dict[str, Any]) -> str:
    parts: list[str] = []
    cand = cv_cfg.get("candidato") or {}
    parts.extend(str(cand.get(k) or "") for k in ("nome_completo", "linha_contato"))
    parts.extend(str(x) for x in (cv_cfg.get("formacao") or []))
    parts.extend(str(x) for x in (cv_cfg.get("idiomas_cursos") or []))
    parts.extend(str(x) for x in (cv_cfg.get("skills_padrao") or []))
    for exp in cv_cfg.get("experiencias") or []:
        if isinstance(exp, dict):
            parts.append(str(exp.get("empresa") or ""))
            parts.append(str(exp.get("cargo_padrao") or ""))
            for b in exp.get("bullets") or []:
                if isinstance(b, dict):
                    parts.append(str(b.get("texto") or ""))
    for m in cv_cfg.get("curriculos_mestres") or []:
        if isinstance(m, dict):
            parts.extend(str(m.get(k) or "") for k in ("subtitulo", "resumo", "skills"))
    return "\n".join(parts).lower()


def validate_cross_references(perfil: dict[str, Any], cv_cfg: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Valida alinhamento cruzado entre perfil_busca.json, curriculo_base.json e segurança básica."""
    issues: list[str] = []
    warnings: list[str] = []

    perfil_frentes = {
        str(f.get("nome") or "").strip()
        for f in (perfil.get("frentes") or [])
        if isinstance(f, dict) and str(f.get("nome") or "").strip()
    }

    if cv_cfg:
        mestre_frentes = {
            str(m.get("frente") or "").strip()
            for m in (cv_cfg.get("curriculos_mestres") or [])
            if isinstance(m, dict) and str(m.get("frente") or "").strip()
        }
        for fname in sorted(perfil_frentes):
            if fname not in mestre_frentes:
                issues.append(
                    f"Frente '{fname}' definida em perfil_busca.json não possui entrada correspondente em "
                    "curriculo_base.json -> curriculos_mestres[].frente."
                )

        required_terms = (cv_cfg.get("verificacao_pdf") or {}).get("termos_obrigatorios") or []
        cv_blob = _collect_cv_text(cv_cfg)
        for tok in required_terms:
            s_tok = str(tok or "").strip()
            if s_tok and s_tok.lower() not in cv_blob:
                warnings.append(
                    f"Termo obrigatório '{s_tok}' em verificacao_pdf.termos_obrigatorios "
                    "não aparece nos textos configurados em curriculo_base.json."
                )

    ext_cfg = perfil.get("fontes_externas") or {}
    if isinstance(ext_cfg, dict) and perfil_frentes:
        for src_name, src_cfg in ext_cfg.items():
            if not isinstance(src_cfg, dict):
                continue
            for list_key in ("termos", "queries"):
                for item in src_cfg.get(list_key) or []:
                    if not isinstance(item, dict):
                        continue
                    f_ref = str(item.get("frente") or "").strip()
                    if f_ref and f_ref not in perfil_frentes:
                        issues.append(
                            f"fontes_externas.{src_name}.{list_key} referencia frente inexistente '{f_ref}'."
                        )

    auth = perfil.get("linkedin_auth") or {}
    raw_pw = str(auth.get("senha") or "").strip()
    if raw_pw and not common.is_placeholder(raw_pw):
        warnings.append(
            "linkedin_auth.senha preenchida em texto plano no perfil_busca.json — prefira usar LINKEDIN_PASSWORD no .env."
        )

    return issues, warnings
