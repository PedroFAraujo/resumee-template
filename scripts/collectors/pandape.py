"""Coletor para portais de carreiras de empresas no Pandapé."""

from __future__ import annotations

import datetime as dt
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from . import common
from .filters import (
    CLOSED_JOB_RE,
    _evaluate_location,
    _get_allowed_cities,
    _get_allowed_neighborhoods,
    _get_restricted_regions,
    _infer_frente,
    _is_excluded_seniority,
    _is_excluded_title,
    _is_exclusive_pcd,
    _is_off_domain_title,
    _matches_board_relevance,
)

PT_MONTHS = {
    "jan": 1, "fev": 2, "mar": 3, "abr": 4, "mai": 5, "jun": 6,
    "jul": 7, "ago": 8, "set": 9, "out": 10, "nov": 11, "dez": 12,
}


def _parse_pandape_date(raw_text: str, today: dt.date | None = None) -> str | None:
    """Converte data exibida nos cards do Pandapé ('hoje', 'ontem', 'há 2 dias', '30 nov') para YYYY-MM-DD."""
    ref = today or dt.date.today()
    s = common.norm_text(raw_text)
    if not s:
        return None
    if any(k in s for k in ("hoje", "agora", "minuto", "hora")):
        return ref.isoformat()
    if "ontem" in s:
        return (ref - dt.timedelta(days=1)).isoformat()
    m_dias = re.search(r"(?:ha\s*)?(\d+)\s*dias?", s)
    if m_dias:
        return (ref - dt.timedelta(days=int(m_dias.group(1)))).isoformat()
    m_dm = re.search(r"\b(\d{1,2})\s*(?:de\s*)?(jan|fev|mar|abr|mai|jun|jul|ago|set|out|nov|dez)\b", s)
    if m_dm:
        day = int(m_dm.group(1))
        month = PT_MONTHS[m_dm.group(2)]
        for year in (ref.year, ref.year - 1):
            try:
                cand = dt.date(year, month, day)
            except ValueError:
                continue
            if cand <= ref + dt.timedelta(days=1):
                return cand.isoformat()
    return None


def collect_pandape_empresas(
    perfil: dict,
    hours: int,
    seen_ids: set[str],
    seen_fps: set[str],
    stats: dict,
) -> list[dict[str, Any]]:
    cfg = perfil.get("fontes_externas", {}).get("pandape_empresas", {})
    subdomains = cfg.get("subdominios", [])
    if not cfg.get("habilitado", False) or not subdomains:
        stats["connectors"]["pandape_empresas"] = {"status": "disabled", "raw": 0}
        return []

    allowed_cities = _get_allowed_cities(perfil)
    allowed_neighborhoods = _get_allowed_neighborhoods(perfil)
    restricted_regions = _get_restricted_regions(perfil)
    outside_geo_spec = common.rules.build_outside_geo_spec(perfil)
    excluir_pcd = bool(perfil.get("filtros_linkedin", {}).get("excluir_exclusiva_pcd", False))
    errors: list[str] = []
    shortlist: list[dict[str, Any]] = []
    skipped_board_location = 0
    pages_fetched = 0
    cutoff_dt = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours)

    def _fetch_board(sub: str) -> tuple[str, str, list[dict[str, Any]], int]:
        comp_name = sub.capitalize()
        cards: list[dict[str, Any]] = []
        seen_local: set[str] = set()
        board_pages = 0

        for page_num in (1, 2, 3):
            url = (
                f"https://{sub}.pandape.infojobs.com.br/"
                if page_num == 1
                else f"https://{sub}.pandape.infojobs.com.br/?PageNumber={page_num}"
            )
            body = common._fetch_text(url, timeout=15)
            board_pages += 1
            if page_num == 1:
                t_match = re.search(r"<title>(.*?)</title>", body, re.S | re.I)
                raw_comp = common.clean_html(t_match.group(1), max_len=120) if t_match else sub.capitalize()
                comp_name = re.sub(r"\s*[-|–]\s*Trabalhe Conosco.*$", "", raw_comp, flags=re.I).strip() or sub.capitalize()

            new_on_page = 0
            recent_on_page = 0
            dated_on_page = 0
            for m in re.finditer(r'<a\b[^>]*href="(/Detail/(\d+)[^"]*)"[^>]*>(.*?)</a>', body, re.S | re.I):
                rel_href, detail_id, inner_html = m.group(1), m.group(2), m.group(3)
                if detail_id in seen_local:
                    continue
                seen_local.add(detail_id)
                new_on_page += 1
                h3_m = re.search(r"<h3[^>]*>(.*?)</h3>", inner_html, re.S | re.I)
                title = common.clean_html(h3_m.group(1), max_len=200) if h3_m else ""
                if not title:
                    continue
                date_m = re.search(r'<div[^>]*class="[^"]*vacancy-date[^"]*"[^>]*>(.*?)</div>', inner_html, re.S | re.I)
                pub_iso = _parse_pandape_date(common.clean_html(date_m.group(1), max_len=40)) if date_m else None
                if pub_iso:
                    dated_on_page += 1
                    d_pub = dt.date.fromisoformat(pub_iso)
                    if dt.datetime(d_pub.year, d_pub.month, d_pub.day, 23, 59, 59, tzinfo=dt.timezone.utc) < cutoff_dt:
                        continue
                    recent_on_page += 1
                card_txt = common.clean_html(inner_html, max_len=600)
                cards.append({
                    "detail_id": detail_id,
                    "href": rel_href,
                    "title": title,
                    "card_text": card_txt,
                    "pub_iso": pub_iso or dt.date.today().isoformat(),
                })

            is_last_m = re.search(r'id="hdn_isLast"[^>]*value="(True|False)"', body, re.I)
            is_last = bool(is_last_m and is_last_m.group(1).lower() == "true")
            all_old = dated_on_page > 0 and recent_on_page == 0
            if is_last or new_on_page == 0 or all_old:
                break

        return sub, comp_name, cards, board_pages

    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = {pool.submit(_fetch_board, s): s for s in subdomains}
        for fut in as_completed(futs):
            sub = futs[fut]
            try:
                sub, comp_name, cards, board_pages = fut.result()
                pages_fetched += board_pages
                for c in cards:
                    title = c["title"]
                    title_norm = common.norm_text(title)
                    if "banco de talentos" in title_norm:
                        continue
                    if not _matches_board_relevance(title, cfg, perfil):
                        continue
                    if _is_excluded_title(title, perfil) or _is_excluded_seniority(title, perfil) or _is_off_domain_title(title, perfil):
                        continue
                    if excluir_pcd and _is_exclusive_pcd(title):
                        continue
                    jid = f"pandape_{c['detail_id']}"
                    if jid in seen_ids:
                        continue
                    fp = common.tracker.job_fingerprint(comp_name, title)
                    if fp and fp in seen_fps:
                        continue

                    card_txt = c["card_text"]
                    card_no_title = card_txt.replace(title, "", 1).strip()
                    wt = "remote" if re.search(r"\bremoto\b|\bhome office\b", common.norm_text(card_txt)) else (
                        "hybrid" if re.search(r"\bhibrid[oa]\b", common.norm_text(card_txt)) else (
                            "on-site" if re.search(r"\bpresencial\b", common.norm_text(card_txt)) else ""
                        )
                    )
                    loc_candidate = card_no_title.split("  ")[0].strip() if card_no_title else ""
                    loc_match = re.search(r"([A-Za-zÀ-ÿ\s]+?\s*-\s*[A-Z]{2})", card_no_title)
                    loc_str = loc_match.group(1).strip() if loc_match else loc_candidate[:80]
                    allowed_loc, restrita, loc_label = _evaluate_location(
                        loc_str,
                        wt,
                        allowed_cities=allowed_cities,
                        allowed_neighborhoods=allowed_neighborhoods,
                        restricted_regions=restricted_regions,
                        outside_geo_spec=outside_geo_spec,
                    )
                    if not allowed_loc or restrita:
                        skipped_board_location += 1
                        continue

                    shortlist.append({
                        "sub": sub,
                        "detail_id": c["detail_id"],
                        "company": comp_name,
                        "title": title,
                        "loc_label": loc_label,
                        "pub_iso": c["pub_iso"],
                        "allowed_loc": allowed_loc,
                        "restrita": restrita,
                    })
            except Exception as exc:
                errors.append(f"{sub}.pandape.infojobs.com.br: {exc}")

    def _fetch_detail(entry: dict[str, Any]) -> dict[str, Any] | None:
        detail_url = f"https://{entry['sub']}.pandape.infojobs.com.br/Detail/{entry['detail_id']}"
        body = common._fetch_text(detail_url, timeout=15)
        h1_idx = body.lower().find("<h1")
        chunk = body[h1_idx : h1_idx + 12000] if h1_idx >= 0 else body
        desc = common.clean_html(chunk, max_len=2200)
        if CLOSED_JOB_RE.search(common.norm_text(desc)):
            return None
        frente = _infer_frente(entry["title"], desc, perfil)
        cand = common._normalize_candidate(
            fonte="pandape_empresas",
            tipo_candidatura="Externo (Pandapé)",
            frente=frente,
            cargo=entry["title"],
            empresa=entry["company"],
            localidade_modelo=entry["loc_label"],
            data_publicacao=entry["pub_iso"],
            link_vaga=detail_url,
            descricao=desc,
        )
        cand["_loc_allowed"] = entry["allowed_loc"]
        cand["_loc_restrita"] = entry["restrita"]
        return cand

    raw_items: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        detail_futs = {pool.submit(_fetch_detail, e): e for e in shortlist}
        for d_fut in as_completed(detail_futs):
            e = detail_futs[d_fut]
            try:
                res = d_fut.result()
                if res is not None:
                    raw_items.append(res)
            except Exception as exc:
                errors.append(f"{e['sub']}/Detail/{e['detail_id']}: {exc}")

    stats["connectors"]["pandape_empresas"] = {
        "status": "ok" if not errors or raw_items else "error",
        "boards_checked": len(subdomains),
        "pages_fetched": pages_fetched,
        "shortlisted": len(shortlist),
        "skipped_board_location": skipped_board_location,
        "raw": len(raw_items),
        "errors": errors[:5],
    }
    return raw_items
