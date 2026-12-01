#!/usr/bin/env python3
"""Gera os scripts JS de coleta paralela e finalização segura de Easy Apply para Playwright MCP."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path
from urllib.parse import quote

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import common  # noqa: E402
import tracker  # noqa: E402

DEFAULT_OUT = common.PLAYWRIGHT_DIR / "run_collector.js"
DEFAULT_FINISH_OUT = common.PLAYWRIGHT_DIR / "run_easy_apply_finish.js"


def compute_dynamic_hours(perfil: dict, historico: dict) -> int:
    """Calcula janela dinâmica (>= 36h, máx 168h) pela última data registrada no histórico."""
    filtros = perfil.get("filtros_linkedin", {})
    base_h = max(36, int(filtros.get("janela_diaria_horas") or 24) + 12)
    vagas = historico.get("vagas", {})
    dates: list[dt.date] = []
    for v in vagas.values():
        raw = str(v.get("Data") or "").strip()
        if raw:
            d = tracker.parse_date_any(raw)
            if d is not None:
                dates.append(d)
    if not dates:
        first_days = int(filtros.get("janela_primeira_busca_dias") or 7)
        return min(168, max(base_h, first_days * 24))
    days_diff = max(0, (dt.date.today() - max(dates)).days)
    return min(168, max(base_h, days_diff * 24 + 24))


def build_searches(perfil: dict, hours: int | None = None) -> list[dict]:
    filtros = perfil.get("filtros_linkedin", {})
    janela_h = hours if hours is not None else int(filtros.get("janela_diaria_horas") or 24)
    f_tpr = f"r{janela_h * 3600}"
    localidades = filtros.get("localidades", [])
    searches: list[dict] = []

    for frente in perfil.get("frentes", []):
        nome = frente["nome"]
        cv_pdf = str(common.resolve_path(frente["cv_pdf"]))
        queries = frente.get("buscas_booleanas") or frente.get("termos_busca") or []
        for query in queries:
            for loc in localidades:
                loc_str = loc.get("location", "")
                modelos = [m.lower() for m in loc.get("modelos", [])]
                # 1=Presencial, 2=Remoto, 3=Híbrido
                wt_codes = []
                if any("presencial" in m for m in modelos):
                    wt_codes.append("1")
                if any("remoto" in m for m in modelos):
                    wt_codes.append("2")
                if any("híbrido" in m or "hibrido" in m for m in modelos):
                    wt_codes.append("3")
                f_wt = "%2C".join(wt_codes) if wt_codes else ""
                url = (
                    f"https://www.linkedin.com/jobs/search/?keywords={quote(query)}"
                    f"&location={quote(loc_str)}&f_TPR={f_tpr}&sortBy=DD"
                )
                if f_wt:
                    url += f"&f_WT={f_wt}"
                searches.append(
                    {
                        "frente": nome,
                        "cv_pdf": cv_pdf,
                        "query": query,
                        "localidade_label": loc.get("nome", loc_str),
                        "is_remote": wt_codes == ["2"],
                        "url": url,
                    }
                )
    return searches


JS_TEMPLATE = r"""async (page) => {
  const INPUT = __INPUT_JSON__;
  const seenSet = new Set(INPUT.seenIds);
  const seenFpSet = new Set(INPUT.seenFingerprints || []);
  const norm = (s) => (s || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().trim();
  const escapeRe = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const GENERIC_COMPANIES = new Set(['confidencial', 'empresa confidencial', 'nao informado', 'sigilosa', 'empresa sigilosa', 'anonima', 'anonimo']);
  const jobFingerprint = (company, title) => {
    const empRaw = norm(company).replace(/\bs\s*\/\s*a\b|\bs\.?\s*a\.?\b/g, ' ');
    const empClean = empRaw.replace(/\b(ltda|eireli|epp|me|holding|participacoes)\b/g, ' ');
    const emp = empClean.replace(/[^a-z0-9]+/g, ' ').trim() || empRaw.replace(/[^a-z0-9]+/g, ' ').trim();
    if (!emp || GENERIC_COMPANIES.has(emp)) return '';
    const tRaw = norm(title)
      .replace(/\(\s*(remoto|remote|hibrido|hybrid|presencial|on[- ]site|pcd|sp|sao paulo)\s*\)/g, ' ')
      .replace(/\s*[-|–—/]\s*(grande\s+sao\s+paulo|sao\s+paulo\s*\/?\s*sp|sao\s+paulo|sp|remoto|hibrido|presencial|pcd)\b.*$/, '')
      .replace(/\bpcd\b/g, ' ');
    const t = tRaw.replace(/[^a-z0-9]+/g, ' ').trim();
    if (!emp || !t) return '';
    return `${emp}::${t}`;
  };
  const excludedTerms = (INPUT.excludedTerms || []).map(norm).filter(Boolean);
  const excludedSeniorities = (INPUT.excludedSeniorities || []).map(norm).filter(Boolean);
  const excludeTemporary = INPUT.excludeTemporary !== false;
  const excludeExclusivePcd = Boolean(INPUT.excludeExclusivePcd);
  const offDomainTerms = (INPUT.offDomainTerms || []).map(norm).filter(Boolean);
  const offDomainTermRegexes = offDomainTerms.map(t => new RegExp(`\\b${escapeRe(t)}\\b`));
  const profileRelevanceTerms = (INPUT.profileRelevanceTerms || []).map(norm).filter(Boolean);
  const profileRelevanceChecks = profileRelevanceTerms.map(term =>
    term.length <= 3 ? new RegExp(`\\b${escapeRe(term)}\\b`) : term
  );
  const allowedCityRegexes = (INPUT.allowedCities || []).map(norm).filter(Boolean).map(c => new RegExp(`\\b${escapeRe(c)}\\b`));
  const allowedNeighborhoodRegexes = (INPUT.allowedNeighborhoods || []).map(norm).filter(Boolean).map(nb => new RegExp(`\\b${escapeRe(nb)}\\b`));
  const conditionalExclusions = (INPUT.conditionalExclusions || []).map(rule => ({
    term: norm(rule.termo),
    levels: (rule.excluir_niveis || []).map(norm).filter(Boolean),
  }));
  const restrictedCities = [...(INPUT.restrictedCities || []), ...(INPUT.avoidedNeighborhoods || [])].map(norm).filter(Boolean);
  const restrictedCityRe = restrictedCities.length > 0
    ? new RegExp(`(?:^|[\\s,(/-])(?:${restrictedCities.map(escapeRe).join('|')})(?:$|[\\s,)/-])`)
    : null;
  const restrictedCardCityRe = restrictedCities.length > 0
    ? new RegExp(`(?:${restrictedCities.map(escapeRe).join('|')})\\s*(?:,|\\(|-|\\s+[a-z]{2}\\b|$)`)
    : null;

  const excludedContracts = new Set((INPUT.excludedContractTypes || []).map(norm).filter(Boolean));
  const excludePJ = excludedContracts.has('pj') || excludedContracts.has('pessoa juridica');
  const otherExcludedContracts = Array.from(excludedContracts).filter(c => c !== 'pj' && c !== 'pessoa juridica');
  const excludeWeekends = Boolean(INPUT.excludeWeekends);
  const maxTabs = Math.max(1, Math.min(4, Number(INPUT.maxParallelTabs || 3)));

  const matchesTitleTerm = (t, term, forceBoundary = false) => {
    if (!term) return false;
    if (forceBoundary || term.length <= 3) {
      return new RegExp(`(?<!\\w)${escapeRe(term)}(?!\\w)`).test(t);
    }
    return t.includes(term);
  };
  const REMOTE_SIGNAL_RE = /\bremoto\b|\bremote\b|home\s*office|teletrabalho|100%\s*remoto/g;
  const REMOTE_NEGATION_RE = /\bnao\s+(?:e|sera|ha|tem|oferece|atua|trabalha|possui|modalidade|regime)?\s*$|\bnao\s+(?:e|sera|oferece|atua|trabalha)\b.*\b(?:remoto|remote|home\s*office|teletrabalho)\b|\bsem\s+(?:possibilidade\s+de\s+)?(?:home\s*office|remoto)\b|\bpresencial\s*\(\s*nao\s+remoto/;
  const isRemoteText = (textNorm) => {
    const txt = norm(textNorm);
    if (!txt) return false;
    REMOTE_SIGNAL_RE.lastIndex = 0;
    let m;
    while ((m = REMOTE_SIGNAL_RE.exec(txt)) !== null) {
      const before = txt.slice(Math.max(0, m.index - 30), m.index);
      const around = txt.slice(Math.max(0, m.index - 30), Math.min(txt.length, m.index + m[0].length + 25));
      if (REMOTE_NEGATION_RE.test(before) || REMOTE_NEGATION_RE.test(around)) continue;
      return true;
    }
    return false;
  };
  const isExcludedTitle = (title) => {
    const t = norm(title);
    if (excludedTerms.some(term => matchesTitleTerm(t, term))) return true;
    if (conditionalExclusions.some(rule =>
      matchesTitleTerm(t, rule.term) && rule.levels.some(lvl => matchesTitleTerm(t, lvl, true))
    )) return true;
    for (const s of excludedSeniorities) {
      if (s === 'sr' || s === 'senior') {
        if (/\b(?:sr\.?|senior)\b/.test(t)) return true;
      } else if (new RegExp(`\\b${escapeRe(s)}\\b`).test(t)) {
        return true;
      }
    }
    if (excludeExclusivePcd && /(?:exclusiv[oa]|afirmativ[oa])\s*(?:para\s*)?(?:pcd|pessoas?\s+com\s+deficiencia)|\(\s*pcd\s*\)|[-|–—]\s*pcd\b|\bpcd\s*$/.test(t)) return true;
    if (excludeTemporary && /\btemporari[oa]\b/.test(t)) return true;
    return false;
  };
  const isOffDomainTitle = (title) => {
    const t = norm(title);
    if (/\brecrutamento\s+interno\b|\bvaga\s+interna\b|\bvaga\s+teste\b/.test(t)) return true;
    return offDomainTermRegexes.some(rx => rx.test(t));
  };
  const isRelevantTitle = (title) => {
    if (!profileRelevanceChecks.length) return true;
    const t = norm(title);
    return profileRelevanceChecks.some(c => (c instanceof RegExp ? c.test(t) : t.includes(c)));
  };
  const OUTSIDE_STATES_CARD_RE = /\b(?:minas gerais|mg|rio de janeiro|rj|parana|pr|rio grande do sul|rs|santa catarina|sc|bahia|ba|ceara|ce|pernambuco|pe|goias|go|distrito federal|df|brasilia|espirito santo|es|mato grosso|mt|ms|para|pa|amazonas|am|belo horizonte|curitiba|porto alegre|florianopolis|salvador|fortaleza|recife|goiania|campinas|sorocaba|ribeirao preto)\b/;
  const isOutOfLocationCard = (cardNorm, isRemoteSearch) => {
    const cardRemoto = isRemoteText(cardNorm);
    if (cardRemoto) return false;
    if (restrictedCardCityRe && restrictedCardCityRe.test(cardNorm)) return true;
    const hasConfiguredScope = allowedCityRegexes.length > 0 || allowedNeighborhoodRegexes.length > 0;
    if (!hasConfiguredScope) return false;
    const hasAllowed = allowedCityRegexes.some(rx => rx.test(cardNorm)) || allowedNeighborhoodRegexes.some(rx => rx.test(cardNorm));
    if (isRemoteSearch && !hasAllowed) return true;
    if (OUTSIDE_STATES_CARD_RE.test(cardNorm) && !hasAllowed) return true;
    return false;
  };

  // Verificar sessão em aba limpa para evitar conflito com navegações anteriores
  const context = page.context();
  const checkTab = await context.newPage();
  try {
    await checkTab.goto('https://www.linkedin.com/jobs/', { waitUntil: 'domcontentloaded', timeout: 30000 }).catch(async () => {
      await checkTab.waitForTimeout(1500);
    });
    await checkTab.waitForTimeout(1200);
    const curUrl = checkTab.url();
    if (curUrl.includes('/login') || curUrl.includes('/uas/login') || curUrl.includes('authwall') || curUrl.includes('checkpoint') || curUrl.includes('challenge')) {
      await checkTab.close().catch(() => {});
      return { loggedIn: false, url: curUrl, jobs: [] };
    }
  } catch (err) {
    await checkTab.close().catch(() => {});
    throw err;
  }

  // Agrupar buscas por frente (máximo maxTabs abas simultâneas no mesmo Chrome)
  const byFrente = {};
  for (const s of INPUT.searches) {
    if (!byFrente[s.frente]) byFrente[s.frente] = [];
    byFrente[s.frente].push(s);
  }
  const frenteGroups = Object.values(byFrente);
  const desiredTabs = (Array.isArray(INPUT.directCandidates) && INPUT.directCandidates.length > 0)
    ? maxTabs
    : Math.max(1, Math.min(maxTabs, frenteGroups.length));

  const tabs = [checkTab];
  while (tabs.length < desiredTabs) {
    tabs.push(await context.newPage());
  }

  const collectedMap = new Map();
  const stats = { searchesRun: 0, cardsSeen: 0, skippedSeen: 0, skippedDuplicateFp: 0, skippedExcluded: 0, skippedOffDomain: 0, skippedOutOfLocation: 0, skippedCardPreFilter: 0, inspected: 0, overflowCount: 0, errors: [] };
  const startedAt = Date.now();
  const TIME_BUDGET_MS = 125000;

  async function inspectCandidates(tab, items) {
    const results = [];
    const leftover = [];
    for (let idx = 0; idx < items.length; idx++) {
      if (Date.now() - startedAt > TIME_BUDGET_MS) {
        leftover.push(...items.slice(idx));
        break;
      }
      const item = items[idx];
      stats.inspected++;
      const viewUrl = `https://www.linkedin.com/jobs/view/${item.job_id}/`;
      try {
        await tab.goto(viewUrl, { waitUntil: 'domcontentloaded', timeout: 20000 });
        await tab.waitForSelector('h1, #job-details, .jobs-description__content, a[href*="/company/"]', { timeout: 5000 }).catch(() => {});
        await tab.waitForTimeout(500);
        // Expandir descrição se houver botão "Ver mais" / "Mostrar mais" / "See more"
        await tab.evaluate(() => {
          const btns = Array.from(document.querySelectorAll('main button, [role="main"] button'));
          for (const b of btns) {
            const t = (b.innerText || b.getAttribute('aria-label') || '').trim();
            if (/^(ver mais|mostrar mais|exibir mais|see more|show more)$/i.test(t) || /sobre a vaga.*mais|ver mais.*descri/i.test(t)) {
              b.click();
            }
          }
        }).catch(() => {});
        await tab.waitForTimeout(300);
        const detail = await tab.evaluate(() => {
          const mainText = (document.querySelector('main')?.innerText || document.body?.innerText || '').trim();
          let h1 = document.querySelector('h1')?.innerText?.trim() || '';
          if (!h1 && document.title) {
            const parts = document.title.split('|').map(s => s.trim());
            if (parts.length >= 2 && !/linkedin/i.test(parts[0])) h1 = parts[0];
          }
          const companyEl = document.querySelector('main a[href*="/company/"], .job-details-jobs-unified-top-card__company-name a, a[href*="/company/"]');
          const company = companyEl ? companyEl.innerText.trim() : '';
          const companyUrl = companyEl ? companyEl.href : '';
          const easyBtn = Array.from(document.querySelectorAll('button')).find(b =>
            /candidatura simplificada|easy apply/i.test(b.getAttribute('aria-label') || b.innerText || '')
          );
          const alreadyApplied = /candidatou-se em|você se candidatou|applied on|application submitted/i.test(mainText.slice(0, 1200));
          const closed = /não aceita mais candidaturas|no longer accepting/i.test(mainText.slice(0, 1500));
          const descEl = document.querySelector('#job-details, .jobs-description__content, .jobs-box__html-content');
          let rawDesc = descEl ? descEl.innerText : '';
          if (!rawDesc) {
            const sobreIdx = mainText.search(/Sobre a vaga|About the job/i);
            rawDesc = sobreIdx >= 0 ? mainText.slice(sobreIdx) : mainText;
          }
          const desc = rawDesc.replace(/\s+/g, ' ').trim().slice(0, 2200);
          return { h1, company, companyUrl, isEasyApply: Boolean(easyBtn), alreadyApplied, closed, desc, topText: mainText.slice(0, 600) };
        });

        const cargo = detail.h1 || item.title_hint;
        if (isExcludedTitle(cargo)) {
          stats.skippedExcluded++;
          continue;
        }
        if (isOffDomainTitle(cargo) || !isRelevantTitle(cargo)) {
          stats.skippedOffDomain++;
          continue;
        }
        const fp = jobFingerprint(detail.company, cargo);
        if (fp && seenFpSet.has(fp)) {
          stats.skippedDuplicateFp++;
          continue;
        }
        const descNorm = norm(`${cargo} ${detail.desc}`);

        let pjTrecho = '';
        let isPJ = false;
        if (excludePJ) {
          const pjMatch = descNorm.match(/(?:regime|modelo|tipo\s+de\s+contrato|contratacao|vaga)[:\s-]*(?:de\s*)?(?:pj|pessoa\s+juridica)\b|\bpessoa\s+juridica\b|\(pj\)|\bpj\b|\bautonom[oa]\b|100%\s*comissionad[oa]/);
          if (pjMatch && pjMatch.index !== undefined) {
            const idx = pjMatch.index;
            pjTrecho = descNorm.slice(Math.max(0, idx - 35), Math.min(descNorm.length, idx + 65));
            const negatedOrVendor = /nao\s*(?:e\s*|aceitamos\s*|sera\s*)?(?:pj|pessoa\s+juridica|autonom[oa])|fornecedor(?:es)?\s*(?:pj|pessoa\s+juridica)|parceiros?\s*(?:pj|pessoa\s+juridica)|clt\b.*nao\s*(?:pj|pessoa\s+juridica)|(?:clientes?|carteira|contas?|cadastr\w*|faturamento|atendimento|produtos?|segmento|credito|vendas?|suporte)\s*(?:de\s+|para\s+|a\s+)?(?:pj|pessoa\s+juridica)/.test(pjTrecho);
            const strongPJ = /(?:regime|modelo|tipo\s+de\s+contrato|contratacao|vaga)[:\s-]*(?:de\s*)?(?:pj|pessoa\s+juridica)|\(pj\)|(?:pj|pessoa\s+juridica)\s*(?:ou|\/)\s*clt|clt\s*(?:ou|\/)\s*(?:pj|pessoa\s+juridica)|\bautonom[oa]\b|100%\s*comissionad[oa]/.test(pjTrecho);
            isPJ = !negatedOrVendor && (strongPJ || !/\bclt\b/.test(pjTrecho));
          }
        }
        const isTemporary = excludeTemporary && /\btemporari[oa]\b|contrato\s+temporario|vaga\s+temporaria|prazo\s+determinado/.test(descNorm) && !/\bnao\s+(?:e|sera)\s+temporari/.test(descNorm);
        const contratoExcluidoMatch = otherExcludedContracts.find(ct =>
          new RegExp(`(?:regime|contrato|vaga|modelo)[:\\s-]*${escapeRe(ct)}|\\b${escapeRe(ct)}\\b`).test(descNorm)
        ) || '';

        const topNorm = norm(`${item.card_text} ${detail.topText}`);
        const isRemoto = isRemoteText(topNorm);
        const isRestrictedCity = Boolean(restrictedCityRe && restrictedCityRe.test(topNorm) && !isRemoto);

        let fimDeSemanaTrecho = '';
        let exigeFimDeSemana = false;
        if (excludeWeekends) {
          const wkMatch = descNorm.match(/escala\s*6\s*x\s*1|\b6x1\b|aos\s+sabados|sabados?\s+e\s+domingos?|domingo\s+a\s+domingo|trabalh\w*\s+(?:aos\s+|nos\s+|de\s+)?(?:sabados?|domingos?|finais?\s+de\s+semana)|atuacao\s+(?:aos\s+|nos\s+)?(?:sabados?|domingos?|finais?\s+de\s+semana)|disponibilidade\s+(?:para\s+)?(?:sabados?|domingos?|finais?\s+de\s+semana)|plantao\s+(?:aos\s+|nos\s+)?(?:sabados?|domingos?|finais?\s+de\s+semana)/);
          if (wkMatch && wkMatch.index !== undefined) {
            const widx = wkMatch.index;
            fimDeSemanaTrecho = descNorm.slice(Math.max(0, widx - 35), Math.min(descNorm.length, widx + 65));
            const negatedWk = /nao\s+(?:trabalha|atua|exige).*?(?:sabado|domingo|final de semana)|folga\s+(?:aos\s+)?(?:sabados?|domingos?|finais?\s+de\s+semana)|segunda\s+a\s+sexta/.test(fimDeSemanaTrecho) && !/6\s*x\s*1|domingo\s+a\s+domingo|incluindo\s+.*sabado/.test(fimDeSemanaTrecho);
            exigeFimDeSemana = !negatedWk;
          }
        }

        let siteEmpresa = 'Não informado';
        if (detail.companyUrl && !detail.alreadyApplied && !detail.closed && !isPJ && !contratoExcluidoMatch && !isRestrictedCity && !exigeFimDeSemana) {
          const compMatch = detail.companyUrl.match(/(https:\/\/www\.linkedin\.com\/company\/[^/?#]+)/);
          if (compMatch) {
            siteEmpresa = await tab.evaluate(async (aboutUrl) => {
              try {
                const resp = await fetch(aboutUrl, { credentials: 'include' });
                if (!resp.ok) return 'Não informado';
                const html = await resp.text();
                const doc = new DOMParser().parseFromString(html, 'text/html');
                const ext = Array.from(doc.querySelectorAll('a[href^="http"]')).find(a => {
                  const h = a.getAttribute('href') || '';
                  return h && !h.includes('linkedin.com') && !h.includes('licdn.com');
                });
                return ext ? ext.getAttribute('href') : 'Não informado';
              } catch {
                return 'Não informado';
              }
            }, `${compMatch[1]}/about/`).catch(() => 'Não informado');
          }
        }

        if (fp && !detail.alreadyApplied && !detail.closed && !isPJ && !contratoExcluidoMatch && !isRestrictedCity && !exigeFimDeSemana) {
          seenFpSet.add(fp);
        }

        results.push({
          job_id: item.job_id,
          frente: item.frente,
          cv_pdf: item.cv_pdf,
          cargo,
          empresa: detail.company,
          empresa_linkedin: detail.companyUrl,
          site_empresa: siteEmpresa,
          localidade_busca: item.localidade_busca,
          top_text: detail.topText,
          tipo_candidatura: detail.isEasyApply ? 'Easy Apply' : 'Externo',
          origem: 'LinkedIn',
          already_applied: detail.alreadyApplied,
          closed: detail.closed,
          is_pj: isPJ,
          pj_trecho: pjTrecho,
          is_temporary: isTemporary,
          contrato_excluido: contratoExcluidoMatch,
          exige_fim_de_semana: exigeFimDeSemana,
          fim_de_semana_trecho: fimDeSemanaTrecho,
          cidade_restrita_presencial: isRestrictedCity,
          link_vaga: viewUrl,
          descricao: detail.desc,
        });
      } catch (err) {
        stats.errors.push(`view ${item.job_id}: ${err.message}`);
      }
    }
    return { results, leftover };
  }

  async function processGroup(tab, groupSearches) {
    const candidates = [];
    for (const s of groupSearches) {
      const seenInThisSearch = new Set();
      for (const start of [0, 25, 50]) {
        if (Date.now() - startedAt > 70000) break;
        const pageUrl = start === 0 ? s.url : `${s.url}&start=${start}`;
        stats.searchesRun++;
        try {
          await tab.goto(pageUrl, { waitUntil: 'domcontentloaded', timeout: 20000 });
          await tab.waitForSelector('[componentkey^="job-card-component-ref-"], a[href*="/jobs/view/"]', { timeout: 6000 }).catch(() => {});
          await tab.waitForTimeout(600);
          // Scroll dinâmico no ancestral realmente rolável da lista de vagas
          await tab.evaluate(async () => {
            const firstCard = document.querySelector('[componentkey^="job-card-component-ref-"], a[href*="/jobs/view/"]');
            let scroller = null;
            let el = firstCard ? firstCard.parentElement : null;
            while (el && el !== document.body) {
              if (el.scrollHeight > el.clientHeight + 20) {
                scroller = el;
                break;
              }
              el = el.parentElement;
            }
            if (!scroller) {
              scroller = document.querySelector('.jobs-search-results-list, .scaffold-layout__list-container, main') || document.scrollingElement;
            }
            if (scroller) {
              for (let y = 0; y < 5; y++) {
                scroller.scrollBy(0, 600);
                await new Promise(r => setTimeout(r, 120));
              }
            }
          });

          const cards = await tab.evaluate(() => {
            const out = [];
            const seenLocal = new Set();
            // DOM LinkedIn SDUI: componentkey="job-card-component-ref-<ID>"
            const sduiCards = Array.from(document.querySelectorAll('[componentkey^="job-card-component-ref-"]'));
            for (const c of sduiCards) {
              const m = (c.getAttribute('componentkey') || '').match(/job-card-component-ref-(\d+)/);
              if (!m) continue;
              const jobId = m[1];
              if (seenLocal.has(jobId)) continue;
              seenLocal.add(jobId);
              const cardText = (c.innerText || '').trim();
              const firstLine = (cardText.split('\n')[0] || '').trim();
              const title = firstLine
                .replace(/^Selecionada,\s*/i, '')
                .replace(/\s*\(vaga verificada\)\s*$/i, '')
                .trim();
              out.push({ jobId, title, cardText });
            }
            // Fallback DOM clássico: a[href*="/jobs/view/"]
            if (out.length === 0) {
              const links = Array.from(document.querySelectorAll('a[href*="/jobs/view/"]'));
              for (const a of links) {
                const m = (a.getAttribute('href') || '').match(/\/jobs\/view\/(\d+)/);
                if (!m) continue;
                const jobId = m[1];
                if (seenLocal.has(jobId)) continue;
                seenLocal.add(jobId);
                const card = a.closest('li, .job-card-container, [data-job-id]') || a.parentElement;
                const title = (a.innerText || a.getAttribute('aria-label') || '').split('\n')[0].trim();
                const cardText = card ? card.innerText : '';
                out.push({ jobId, title, cardText });
              }
            }
            return out;
          });

          if (!cards.length) break;

          let newInSearchOnPage = 0;
          let unseenInHistoryOnPage = 0;
          for (const c of cards) {
            if (!seenInThisSearch.has(c.jobId)) {
              seenInThisSearch.add(c.jobId);
              newInSearchOnPage++;
            }
            stats.cardsSeen++;
            if (!seenSet.has(c.jobId)) unseenInHistoryOnPage++;
            if (seenSet.has(c.jobId) || collectedMap.has(c.jobId)) {
              stats.skippedSeen++;
              continue;
            }
            if (isExcludedTitle(c.title)) {
              stats.skippedExcluded++;
              continue;
            }
            if (isOffDomainTitle(c.title) || !isRelevantTitle(c.title)) {
              stats.skippedOffDomain++;
              continue;
            }
            const cardNorm = norm(c.cardText);
            const cardApplied = /candidatou-se|voce se candidatou|applied on/.test(cardNorm);
            if (cardApplied) {
              stats.skippedCardPreFilter++;
              continue;
            }
            if (isOutOfLocationCard(cardNorm, Boolean(s.is_remote))) {
              stats.skippedOutOfLocation++;
              continue;
            }
            collectedMap.set(c.jobId, true);
            candidates.push({
              job_id: c.jobId,
              frente: s.frente,
              cv_pdf: s.cv_pdf,
              title_hint: c.title,
              card_text: c.cardText,
              localidade_busca: s.localidade_label,
            });
          }
          if (newInSearchOnPage === 0 || cards.length < 15 || (start >= 25 && unseenInHistoryOnPage === 0)) break;
        } catch (err) {
          stats.errors.push(`search ${s.frente} (${start}): ${err.message}`);
          break;
        }
      }
    }

    const MAX_PER_TAB = 12;
    const batch = candidates.slice(0, MAX_PER_TAB);
    const overflow = candidates.slice(MAX_PER_TAB);
    const { results: jobs, leftover } = await inspectCandidates(tab, batch);
    const totalOverflow = [...leftover, ...overflow];
    stats.overflowCount += totalOverflow.length;
    return { jobs, overflow: totalOverflow };
  }

  let allJobs = [];
  let pendingOverflow = [];
  try {
    if (Array.isArray(INPUT.directCandidates) && INPUT.directCandidates.length > 0) {
      const sliceLimit = 12 * tabs.length;
      const currentSlice = INPUT.directCandidates.slice(0, sliceLimit);
      const restSlice = INPUT.directCandidates.slice(sliceLimit);
      const chunks = Array.from({ length: tabs.length }, () => []);
      currentSlice.forEach((c, idx) => chunks[idx % tabs.length].push(c));
      const batches = await Promise.all(
        chunks.filter(ch => ch.length > 0).map((ch, idx) => inspectCandidates(tabs[idx], ch))
      );
      allJobs = batches.flatMap(b => b.results);
      pendingOverflow = [...batches.flatMap(b => b.leftover), ...restSlice];
    } else {
      const queue = [...frenteGroups];
      const batches = await Promise.all(
        tabs.map(async (tab) => {
          const workerJobs = [];
          const workerOverflow = [];
          while (queue.length > 0) {
            const group = queue.shift();
            if (!group) break;
            const { jobs, overflow } = await processGroup(tab, group);
            workerJobs.push(...jobs);
            workerOverflow.push(...overflow);
          }
          return { jobs: workerJobs, overflow: workerOverflow };
        })
      );
      allJobs = batches.flatMap(b => b.jobs);
      pendingOverflow = batches.flatMap(b => b.overflow);
    }
  } finally {
    for (let i = 0; i < tabs.length; i++) {
      await tabs[i].close().catch(() => {});
    }
  }

  return { loggedIn: true, stats, jobs: allJobs, pendingOverflow };
}
"""


FINISH_JS_TEMPLATE = r"""async (page) => {
  const CFG = __FINISH_CFG_JSON__;
  const dialog = page.getByRole('dialog');
  const norm = (s) => (s || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
  const escapeRe = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

  const pauseTokens = (CFG.pauseTokens || ['viag', 'salar', 'pretens', 'remunerac', 'planta']).map(norm).filter(Boolean);
  const restrictedCities = (CFG.restrictedCities || []).map(norm).filter(Boolean);
  const weekendTokens = ['sabado', 'domingo', 'finais de semana', 'final de semana', '6x1', '6 x 1'];

  const allSensitiveTokens = [
    ...pauseTokens,
    ...restrictedCities,
    ...(CFG.availableWeekends ? [] : weekendTokens),
  ];
  const sensitiveRe = allSensitiveTokens.length > 0
    ? new RegExp(allSensitiveTokens.map(escapeRe).join('|'))
    : null;

  async function checkBlockedState() {
    const curUrl = (page.url() || '').toLowerCase();
    if (/\/checkpoint|\/challenge|\/authwall|\/login/.test(curUrl)) {
      return { status: 'BLOCKED_VERIFICATION', url: page.url() };
    }
    const bodyTxt = await page.locator('body').innerText().catch(() => '');
    const dialogTxt = await dialog.innerText().catch(() => '');
    const combined = `${bodyTxt}\n${dialogTxt}`;
    if (/recaptcha|captcha|verifica[cç][aã]o de seguran[cç]a|security verification|two-step verification|c[oó]digo de verifica[cç][aã]o/i.test(combined)) {
      return { status: 'BLOCKED_VERIFICATION', url: page.url() };
    }
    if (/atingiu o limite|limite di[aá]rio|reached the.*easy apply limit|daily limit/i.test(combined)) {
      return { status: 'RATE_LIMITED', url: page.url() };
    }
    return null;
  }

  async function validateResumeStepBeforeSubmit() {
    const cards = dialog.locator('.jobs-document-upload-redesign-card__container, [data-test-document-upload-card], .ui-attachment');
    const cardCount = await cards.count().catch(() => 0);
    let hasVisibleCards = false;
    const allCardTexts = [];
    for (let i = 0; i < cardCount; i++) {
      const c = cards.nth(i);
      if (await c.isVisible().catch(() => false)) {
        hasVisibleCards = true;
        const txt = (await c.innerText().catch(() => '')).trim();
        if (txt) allCardTexts.push(txt);
      }
    }

    const dialogTxt = await dialog.innerText().catch(() => '');
    const hasResumeExt = /\.(pdf|docx?|md|rtf|txt)\b/i.test(dialogTxt);
    const hasResumeSectionHeading = /\b(curr[ií]culo|resume)\b/i.test(dialogTxt) && hasResumeExt;
    if (!hasVisibleCards && !hasResumeSectionHeading) {
      return { ok: true };
    }

    const selectedLoc = dialog.locator('.jobs-document-upload-redesign-card__container--selected, [data-test-document-upload-card][aria-checked="true"], .jobs-document-upload-redesign-card__container:has(input:checked)');
    const selCount = await selectedLoc.count().catch(() => 0);
    const selectedTexts = [];
    for (let i = 0; i < selCount; i++) {
      const s = selectedLoc.nth(i);
      if (await s.isVisible().catch(() => false)) {
        const txt = (await s.innerText().catch(() => '')).trim();
        if (txt) selectedTexts.push(txt);
      }
    }

    const activeTexts = selectedTexts.length > 0 ? selectedTexts : (allCardTexts.length > 0 ? allCardTexts : [dialogTxt]);
    const joinedActive = activeTexts.join('\n');
    const hasForbiddenExt = /\.(docx?|md|rtf|txt)\b/i.test(joinedActive);
    const hasPdfExt = /\.pdf\b/i.test(joinedActive);
    if (hasForbiddenExt || !hasPdfExt) {
      return { ok: false, reason: 'NON_PDF_RESUME_SELECTED' };
    }
    return { ok: true };
  }

  async function collectVisibleErrors() {
    const errLoc = dialog.locator('.artdeco-inline-feedback--error, [role="alert"], [aria-invalid="true"]');
    const raw = await errLoc.allInnerTexts().catch(() => []);
    return raw.map(e => (e || '').trim()).filter(Boolean);
  }

  async function fillSafeDefaults() {
    if (!CFG.immediateStart) return;
    const groups = dialog.locator('fieldset, [role="radiogroup"]');
    const count = await groups.count();
    for (let i = 0; i < count; i++) {
      const grp = groups.nth(i);
      if (!(await grp.isVisible().catch(() => false))) continue;
      const txt = norm(await grp.innerText().catch(() => ''));
      if (sensitiveRe && sensitiveRe.test(txt)) continue;
      if (/inicio imediato|disponibilidade imediata|immediate start/.test(txt)) {
        const checked = await grp.locator('input[type="radio"]:checked').count();
        if (checked === 0) {
          const yesOpt = grp.locator('label, [role="radio"], p').filter({ hasText: /^(Sim|Yes)$/i }).first();
          if (await yesOpt.isVisible().catch(() => false)) {
            await yesOpt.click();
          }
        }
      }
    }
  }

  for (let step = 0; step < 8; step++) {
    const blocked = await checkBlockedState();
    if (blocked) return blocked;

    await page.waitForTimeout(700);
    const submitBtn = dialog.getByRole('button', { name: /Enviar candidatura|Submit application/i });
    if (await submitBtn.isVisible().catch(() => false)) {
      const resumeCheck = await validateResumeStepBeforeSubmit();
      if (!resumeCheck.ok) {
        return { status: 'NEEDS_INPUT', reason: resumeCheck.reason, text: await dialog.innerText().catch(() => '') };
      }
      await submitBtn.click();
      for (let waitIdx = 0; waitIdx < 10; waitIdx++) {
        await page.waitForTimeout(500);
        const postBlocked = await checkBlockedState();
        if (postBlocked) return postBlocked;
        const postErrs = await collectVisibleErrors();
        if (postErrs.length > 0) {
          return { status: 'NEEDS_INPUT', reason: 'SUBMIT_ERROR', errors: postErrs, text: await dialog.innerText().catch(() => '') };
        }
        const dlgVisible = await dialog.isVisible().catch(() => false);
        const bodyTxt = await page.locator('body').innerText().catch(() => '');
        const dlgTxt = dlgVisible ? await dialog.innerText().catch(() => '') : '';
        if (/candidatura enviada|sua candidatura foi enviada|application submitted|application sent/i.test(`${bodyTxt}\n${dlgTxt}`)) {
          return { status: 'APPLIED' };
        }
        if (!dlgVisible) {
          return { status: 'APPLIED' };
        }
      }
      return { status: 'NEEDS_INPUT', reason: 'SUBMIT_UNCONFIRMED', text: await dialog.innerText().catch(() => '') };
    }

    await fillSafeDefaults();

    const nextBtn = dialog.getByRole('button', { name: /^(Avançar|Avaliar|Revisar|Continuar|Next|Review|Continue)(\b|\s|$)/i });
    if (await nextBtn.isVisible().catch(() => false)) {
      await nextBtn.click();
      await page.waitForTimeout(800);
      const err = await collectVisibleErrors();
      if (err.length > 0) {
        return { status: 'NEEDS_INPUT', errors: err, text: await dialog.innerText().catch(() => '') };
      }
    } else {
      return { status: 'NEEDS_INPUT', text: await dialog.innerText().catch(() => '') };
    }
  }
  return { status: 'NEEDS_INPUT', text: await dialog.innerText().catch(() => '') };
}
"""


def main() -> None:
    parser = argparse.ArgumentParser(description="Prepara coletor paralelo e finalizador Easy Apply.")
    parser.add_argument("--hours", type=int, default=None, help="Janela de busca em horas (padrão: dinâmica pelo histórico)")
    parser.add_argument("--candidates-json", default=None, help="Arquivo JSON com pendingOverflow para inspecionar em lote")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="Caminho do arquivo JS coletor gerado")
    parser.add_argument("--finish-out", default=str(DEFAULT_FINISH_OUT), help="Caminho do arquivo JS Easy Apply finish gerado")
    args = parser.parse_args()

    perfil = common.load_perfil()
    historico = json.loads(common.HISTORICO_PATH.read_text(encoding="utf-8")) if common.HISTORICO_PATH.exists() else {"vagas": {}}
    filtros = perfil.get("filtros_linkedin", {})
    respostas = perfil.get("respostas_padrao", {})

    vagas_map = historico.get("vagas", {})
    seen_ids = list(vagas_map.keys())
    seen_fps = sorted(
        {
            fp
            for v in vagas_map.values()
            for fp in [tracker.job_fingerprint(v.get("Nome da Empresa", ""), v.get("Cargo", ""))]
            if fp
        }
    )
    excluded_terms = filtros.get("cargos_excluidos", [])
    excluded_seniorities = filtros.get("excluir_senioridades", [])
    exclude_temporary = bool(filtros.get("excluir_temporario", True))
    exclude_exclusive_pcd = bool(filtros.get("excluir_exclusiva_pcd", False))
    off_domain_terms = list(
        dict.fromkeys(
            [
                *(filtros.get("cargos_fora_dominio") or []),
                *(filtros.get("termos_fora_de_escopo") or []),
            ]
        )
    )
    profile_relevance_terms = filtros.get("termos_relevancia_titulo", [])
    allowed_cities = filtros.get("cidades_permitidas_presencial", [])
    allowed_neighborhoods = filtros.get("bairros_permitidos_presencial", [])
    avoided_neighborhoods = filtros.get("bairros_evitar_presencial", [])
    conditional_exclusions = filtros.get("cargos_excluidos_condicionais", [])
    restricted_cities = list(
        dict.fromkeys(
            [
                *(respostas.get("cidades_nao_disponiveis_presencial_hibrido", []) or []),
                *(filtros.get("regioes_evitar_presencial", []) or []),
            ]
        )
    )
    excluded_contracts = filtros.get("tipos_contrato_excluidos", [])
    exclude_weekends = bool(filtros.get("excluir_finais_de_semana", True))
    max_tabs = int(filtros.get("max_abas_paralelas") or 3)

    hours_window = args.hours if args.hours is not None else compute_dynamic_hours(perfil, historico)
    searches = build_searches(perfil, hours=hours_window)
    direct_candidates = json.loads(Path(args.candidates_json).read_text(encoding="utf-8")) if args.candidates_json else []

    payload = {
        "seenIds": seen_ids,
        "seenFingerprints": seen_fps,
        "excludedTerms": excluded_terms,
        "excludedSeniorities": excluded_seniorities,
        "excludeTemporary": exclude_temporary,
        "excludeExclusivePcd": exclude_exclusive_pcd,
        "offDomainTerms": off_domain_terms,
        "profileRelevanceTerms": profile_relevance_terms,
        "allowedCities": allowed_cities,
        "allowedNeighborhoods": allowed_neighborhoods,
        "avoidedNeighborhoods": avoided_neighborhoods,
        "conditionalExclusions": conditional_exclusions,
        "restrictedCities": restricted_cities,
        "excludedContractTypes": excluded_contracts,
        "excludeWeekends": exclude_weekends,
        "maxParallelTabs": max_tabs,
        "searches": searches,
        "directCandidates": direct_candidates,
    }
    out_path = Path(args.out)
    common.atomic_write_text(
        out_path,
        JS_TEMPLATE.replace("__INPUT_JSON__", json.dumps(payload, ensure_ascii=False)),
    )

    finish_cfg = {
        "immediateStart": bool(respostas.get("disponibilidade_inicio_imediato", True)),
        "availableWeekends": bool(respostas.get("disponivel_finais_de_semana", False)),
        "restrictedCities": restricted_cities,
        "pauseTokens": respostas.get("palavras_pausar_manual", ["viag", "salar", "pretens", "remunerac", "planta"]),
    }
    finish_out_path = Path(args.finish_out)
    common.atomic_write_text(
        finish_out_path,
        FINISH_JS_TEMPLATE.replace("__FINISH_CFG_JSON__", json.dumps(finish_cfg, ensure_ascii=False)),
    )

    print(json.dumps({
        "collector_js": str(out_path),
        "finish_js": str(finish_out_path),
        "hours_window": hours_window,
        "searches_count": len(searches),
        "seen_ids_count": len(seen_ids),
        "excluded_terms_count": len(excluded_terms),
        "restricted_cities_count": len(restricted_cities),
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
