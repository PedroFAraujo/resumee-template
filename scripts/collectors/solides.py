"""Coletor para o portal público de vagas da Sólides (apigw.solides.com.br)."""

from __future__ import annotations

import datetime as dt
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any
from urllib.parse import quote

from . import common
from .filters import (
    _evaluate_location,
    _get_allowed_cities,
    _get_allowed_neighborhoods,
    _get_restricted_regions,
    _has_remote_signal,
)


def collect_solides_portal(perfil: dict, hours: int, stats: dict) -> list[dict[str, Any]]:
    cfg = perfil.get("fontes_externas", {}).get("solides_portal", {})
    if not cfg.get("habilitado", True):
        stats["connectors"]["solides_portal"] = {"status": "disabled", "raw": 0}
        return []

    termos = cfg.get("termos", [])
    inferred_loc = common.default_city_state_label(perfil)
    localidades = cfg.get("localidades") or ([inferred_loc] if inferred_loc else [])
    incluir_remoto = bool(cfg.get("incluir_remoto", True))
    allowed_cities = _get_allowed_cities(perfil)
    allowed_neighborhoods = _get_allowed_neighborhoods(perfil)
    restricted_regions = _get_restricted_regions(perfil)
    outside_geo_spec = common.rules.build_outside_geo_spec(perfil)
    cutoff_dt = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours)
    raw_items: list[dict[str, Any]] = []
    errors: list[str] = []

    queries: list[tuple[str, str, bool]] = []
    for item in termos:
        termo = str(item.get("termo") or "").strip()
        frente = str(item.get("frente") or "")
        if not termo:
            continue
        q = quote(termo)
        for loc in localidades:
            loc_str = str(loc or "").strip()
            if loc_str:
                queries.append((
                    frente,
                    f"https://apigw.solides.com.br/jobs/v3/portal-vacancies?page=1&take=25&title={q}&locations={quote(loc_str)}",
                    False,
                ))
        if incluir_remoto:
            queries.append((
                frente,
                f"https://apigw.solides.com.br/jobs/v3/portal-vacancies?page=1&take=25&title={q}&jobsType=remoto",
                True,
            ))

    def _fetch_one(task: tuple[str, str, bool]) -> tuple[str, bool, list[dict[str, Any]]]:
        frente_hint, url, force_remote = task
        body = common._fetch_text(url, timeout=18, headers={"Accept": "application/json"})
        payload = json.loads(body)
        data = (payload.get("data") or {}).get("data") or []
        return frente_hint, force_remote, data if isinstance(data, list) else []

    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = {pool.submit(_fetch_one, q): q for q in queries}
        for fut in as_completed(futs):
            task = futs[fut]
            try:
                frente_hint, force_remote, jobs = fut.result()
                for j in jobs:
                    title = str(j.get("title") or "").strip()
                    if not title or "banco de talentos" in common.norm_text(title):
                        continue
                    created = str(j.get("createdAt") or "").strip()[:10]
                    if created:
                        d_pub = common.tracker.parse_date_any(created)
                        if d_pub is not None:
                            if dt.datetime(d_pub.year, d_pub.month, d_pub.day, 23, 59, 59, tzinfo=dt.timezone.utc) < cutoff_dt:
                                continue
                    city_obj = j.get("city") or {}
                    state_obj = j.get("state") or {}
                    city = str(city_obj.get("name") or "").strip() if isinstance(city_obj, dict) else ""
                    state_name = str(state_obj.get("name") or "").strip() if isinstance(state_obj, dict) else ""
                    state_code = str(state_obj.get("code") or "").strip() if isinstance(state_obj, dict) else ""
                    loc_parts = [p for p in (city, state_code or state_name) if p]
                    loc_str = ", ".join(loc_parts)
                    is_rem = bool(j.get("homeOffice")) or (
                        force_remote
                        and _has_remote_signal(
                            f"{title} {common.clean_html(str(j.get('description') or ''), max_len=2200)}"
                        )
                    )
                    allowed_loc, restrita, loc_label = _evaluate_location(
                        loc_str,
                        "remote" if is_rem else "",
                        is_remote_flag=is_rem,
                        city=city,
                        state=state_name or state_code,
                        allowed_cities=allowed_cities,
                        allowed_neighborhoods=allowed_neighborhoods,
                        restricted_regions=restricted_regions,
                        outside_geo_spec=outside_geo_spec,
                    )

                    jid_raw = j.get("id")
                    slug = str(j.get("slug") or "").strip()
                    if slug and jid_raw is not None:
                        link = f"https://{slug}.vagas.solides.com.br/vaga/{jid_raw}"
                    else:
                        link = str(j.get("redirectLink") or "").strip()

                    cand = common._normalize_candidate(
                        fonte="solides_portal",
                        tipo_candidatura="Externo (Sólides)",
                        frente=frente_hint,
                        cargo=title,
                        empresa=str(j.get("companyName") or "").strip() or "Não informado",
                        localidade_modelo=loc_label,
                        data_publicacao=created or dt.date.today().isoformat(),
                        link_vaga=link,
                        descricao=str(j.get("description") or ""),
                    )
                    cand["_loc_allowed"] = allowed_loc
                    cand["_loc_restrita"] = restrita
                    raw_items.append(cand)
            except Exception as exc:
                errors.append(f"{task[1]}: {exc}")

    stats["connectors"]["solides_portal"] = {
        "status": "ok" if not errors or raw_items else "error",
        "queries": len(queries),
        "raw": len(raw_items),
        "errors": errors[:5],
    }
    return raw_items
