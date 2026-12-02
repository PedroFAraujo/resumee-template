async (page) => {
  const INPUT = __INPUT_JSON__;
  const seenSet = new Set(INPUT.seenIds);
  const seenFpSet = new Set(INPUT.seenFingerprints || []);
  const norm = (s) => (s || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().trim();
  const escapeRe = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const GENERIC_COMPANIES = new Set([
    'confidencial', 'empresa confidencial', 'nao informado', 'sigilosa', 'empresa sigilosa', 'anonima', 'anonimo',
    'jobbol', 'catho', 'infojobs', 'vagas com', 'vagas.com', 'robert half', 'hays', 'randstad', 'adecco',
    'gi group', 'manpower', 'manpowergroup', 'luandre', 'metarh', 'page personnel', 'michael page', 'kforce', 'consultoria de rh',
  ]);
  const PROTECTED_COUNTRY_STEMS = new Set(['banco', 'grupo', 'rede', 'casa', 'loja', 'lojas', 'correios', 'brasil']);
  const normalizeCompanyName = (company) => {
    const empRaw = norm(company).replace(/\bs\s*\/\s*a\b|\bs\.?\s*a\.?\b/g, ' ');
    const empClean = empRaw.replace(/\b(ltda|ltd|eireli|epp|me|holding|participacoes|inc|corp|corporation|llc|plc|gmbh)\b/g, ' ');
    let emp = empClean.replace(/[^a-z0-9]+/g, ' ').trim();
    while (emp) {
      const mBr = emp.match(/^(.*?)\s+(?:do\s+)?(?:brasil|brazil)$/);
      if (mBr) {
        const stem = mBr[1].trim();
        if (stem.length >= 4 && !PROTECTED_COUNTRY_STEMS.has(stem)) {
          emp = stem;
          continue;
        }
      }
      const mCorp = emp.match(/^(.*?)\s+(?:sistemas\s+inteligentes|insurance\s+company|tecnologia\s+da\s+informacao|solucoes\s+inteligentes|servicos\s+corporativos|corporativo|corporativa|group|international|global)$/);
      if (mCorp) {
        const stem = mCorp[1].trim();
        if (stem.length >= 3 && !PROTECTED_COUNTRY_STEMS.has(stem)) {
          emp = stem;
          continue;
        }
      }
      break;
    }
    if (!emp) {
      emp = empRaw.replace(/[^a-z0-9]+/g, ' ').trim();
    }
    return emp;
  };
  const jobFingerprint = (company, title) => {
    const emp = normalizeCompanyName(company);
    if (!emp || GENERIC_COMPANIES.has(emp)) return '';

    const UF_ALT = 'ac|al|ap|am|ba|ce|df|es|go|ma|mt|ms|mg|pa|pb|pr|pe|pi|rj|rn|rs|ro|rr|sc|sp|se|to';
    const GEO_NAMES_ALT = 'sao paulo|grande sao paulo|belo horizonte|bh|rio de janeiro|curitiba|porto alegre|poa|florianopolis|brasilia|bsb|salvador|fortaleza|recife|goiania|campinas|sorocaba|ribeirao preto|minas gerais|rio grande do sul|santa catarina|espirito santo|distrito federal|parana|bahia|ceara|pernambuco|goias|amazonas';
    const PAREN_RE = new RegExp(`\\(\\s*(?:remoto|remote|hibrido|hybrid|presencial|on[- ]site|pcd|${UF_ALT}|${GEO_NAMES_ALT})\\s*\\)`, 'g');
    const UF_SUFFIX_RE = new RegExp(`\\s*[-|–—/]\\s*(?:${UF_ALT})(?=\\s*(?:$|/|,))`, 'g');
    const GEN_SUFFIX_RE = new RegExp(`\\s*[-|–—/]\\s*(?:grande\\s+[a-z\\s]+|[a-z\\s]+/\\s*(?:${UF_ALT})|remoto|remote|hibrido|hybrid|presencial|on[- ]site|pcd|${UF_ALT}|${GEO_NAMES_ALT})\\b.*$`);

    const tRaw = norm(title)
      .replace(/\(\s*[ao]\s*\)/g, '')
      .replace(/\/[ao]\b/g, '')
      .replace(PAREN_RE, ' ')
      .replace(GEN_SUFFIX_RE, '')
      .replace(UF_SUFFIX_RE, '')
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
  const avoidedNeighborhoods = (INPUT.avoidedNeighborhoods || []).map(norm).filter(Boolean);
  const conditionalExclusions = (INPUT.conditionalExclusions || []).map(rule => ({
    term: norm(rule.termo),
    levels: (rule.excluir_niveis || []).map(norm).filter(Boolean),
  }));
  const restrictedCities = (INPUT.restrictedCities || []).map(norm).filter(Boolean);
  const restrictedCityRe = restrictedCities.length > 0
    ? new RegExp(`(?:^|[\\s,(/-])(?:${restrictedCities.map(escapeRe).join('|')})(?:$|[\\s,)/-])`)
    : null;
  const restrictedCardCityRe = restrictedCities.length > 0
    ? new RegExp(`(?:${restrictedCities.map(escapeRe).join('|')})\\s*(?:,|\\(|-|\\s+[a-z]{2}\\b|$)`)
    : null;

  const outsideGeo = INPUT.outsideGeo || {};
  const outsideNamesAndCities = [...(outsideGeo.outside_state_names || []), ...(outsideGeo.outside_cities || [])].map(norm).filter(Boolean);
  const outsideNamesRe = outsideNamesAndCities.length > 0
    ? new RegExp(`\\b(?:${outsideNamesAndCities.map(escapeRe).join('|')})\\b`)
    : null;
  const outsideUfs = (outsideGeo.outside_uf_codes || []).map(norm).filter(Boolean);
  const outsideUfRe = outsideUfs.length > 0
    ? new RegExp(`(?:,\\s*|\\s*[-/]\\s*|\\(\\s*)(?:${outsideUfs.map(escapeRe).join('|')})(?:\\s*\\)|\\b(?=\\s*(?:,|-|/|$|\\bbrasil\\b|\\bbrazil\\b)))`)
    : null;

  const excludedContracts = new Set((INPUT.excludedContractTypes || []).map(norm).filter(Boolean));
  const excludePJ = excludedContracts.has('pj') || excludedContracts.has('pessoa juridica');
  const otherExcludedContracts = Array.from(excludedContracts).filter(c => c !== 'pj' && c !== 'pessoa juridica');
  const minSalary = Number(INPUT.minSalary || 0);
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
  const isTemporaryJob = (title, desc) => {
    const txt = norm(`${title} ${(desc || '').slice(0, 1200)}`);
    const m = txt.match(/\btemporari[oa]\b|contrato\s+temporario|vaga\s+temporaria|prazo\s+determinado/);
    if (!m || m.index === undefined) return false;
    const trecho = txt.slice(Math.max(0, m.index - 25), Math.min(txt.length, m.index + m[0].length + 25));
    if (/\bnao\s+(?:e|sera)\s+temporari|\befetiv[oa]\b.*\bnao\s+temporari/.test(trecho)) return false;
    return true;
  };
  const BENEFIT_VALUE_RE = /\b(?:vr|va|vt|vale\s*(?:refeicao|alimentacao|transporte)|auxilio|plr|ppr|bonus|premio|comissao|participacao\s+nos\s+lucros|ajuda\s+de\s+custo)\b/g;
  const SALARY_ANCHOR_RE = /\b(?:salario|remuneracao|faixa\s*salarial|faixa|fixo|clt|mensal|bruto|salario\s+base)\b/g;
  const checkMinSalary = (title, desc, minSal) => {
    if (!minSal || minSal <= 0) return false;
    const txt = `${title || ''} ${desc || ''}`;
    const rx = /R\$\s*([\d.]+)(?:,\d{2})?/gi;
    const anchored = [];
    const unanchored = [];
    let m;
    while ((m = rx.exec(txt)) !== null) {
      const digits = (m[1] || '').replace(/\./g, '');
      if (!/^\d+$/.test(digits)) continue;
      const val = Number(digits);
      if (val < 800 || val > 50000) continue;
      const before = norm(txt.slice(Math.max(0, m.index - 45), m.index));
      const after = norm(txt.slice(m.index + m[0].length, Math.min(txt.length, m.index + m[0].length + 25)));
      let lastBenefit = -1;
      let bm;
      BENEFIT_VALUE_RE.lastIndex = 0;
      while ((bm = BENEFIT_VALUE_RE.exec(before)) !== null) lastBenefit = bm.index + bm[0].length;
      let lastSalary = -1;
      let sm;
      SALARY_ANCHOR_RE.lastIndex = 0;
      while ((sm = SALARY_ANCHOR_RE.exec(before)) !== null) lastSalary = sm.index + sm[0].length;
      SALARY_ANCHOR_RE.lastIndex = 0;
      const afterSalary = SALARY_ANCHOR_RE.test(after);
      BENEFIT_VALUE_RE.lastIndex = 0;
      const afterBenefit = BENEFIT_VALUE_RE.test(after);
      if (lastBenefit > lastSalary) continue;
      if (lastSalary < 0 && afterBenefit && !afterSalary) continue;
      if (lastSalary >= 0 || afterSalary) anchored.push(val);
      else unanchored.push(val);
    }
    const vals = anchored.length > 0 ? anchored : unanchored;
    if (vals.length === 0) return false;
    return Math.max(...vals) < minSal;
  };
  const isOutOfLocationCard = (cardNorm, isRemoteSearch) => {
    const cardRemoto = isRemoteText(cardNorm);
    if (cardRemoto) return false;
    if (restrictedCardCityRe && restrictedCardCityRe.test(cardNorm)) return true;
    const hasConfiguredScope = allowedCityRegexes.length > 0 || allowedNeighborhoodRegexes.length > 0;
    if (!hasConfiguredScope) return false;
    const hasAllowed = allowedCityRegexes.some(rx => rx.test(cardNorm)) || allowedNeighborhoodRegexes.some(rx => rx.test(cardNorm));
    if (isRemoteSearch && !hasAllowed) return true;
    const outsideMatch = (outsideNamesRe && outsideNamesRe.test(cardNorm)) || (outsideUfRe && outsideUfRe.test(cardNorm));
    if (outsideMatch && !hasAllowed) return true;
    return false;
  };

  // Verificar sessão em aba limpa para evitar conflito com navegações anteriores
  const context = page.context();
  const companySitesCache = Object.assign({}, INPUT.companySitesCache || {});
  const discoveredCompanySites = {};
  const normCompanyKey = (name) => norm(name)
    .replace(/\b(s\s*\/\s*a|ltda|eireli|epp|me|holding|participacoes|inc|corp|llc)\b/g, ' ')
    .replace(/[^a-z0-9]+/g, ' ')
    .trim();
  const rejFeedback = INPUT.rejectedFeedback || {};
  const rejectedCompanySet = new Set((rejFeedback.companies || []).map(normCompanyKey).filter(Boolean));
  const rejectedPenaltyRegexes = (rejFeedback.penaltyTerms || []).map(norm).filter(Boolean).map(t => new RegExp(`(?<!\\w)${escapeRe(t)}(?!\\w)`));
  const blockedResourceTypes = new Set(['image', 'font', 'media']);
  const routeHandler = async (route) => {
    try {
      const reqType = route.request().resourceType();
      if (blockedResourceTypes.has(reqType)) {
        await route.abort();
        return;
      }
    } catch {
      // ignora erro de inspeção de request
    }
    await route.continue().catch(() => {});
  };
  const routeEnabled = typeof context.route === 'function';
  if (routeEnabled) {
    await context.route('**/*', routeHandler).catch(() => {});
  }
  let checkTab;
  try {
    checkTab = await context.newPage();
    await checkTab.goto('https://www.linkedin.com/jobs/', { waitUntil: 'domcontentloaded', timeout: 30000 }).catch(async () => {
      await checkTab.waitForTimeout(1500);
    });
    await checkTab.waitForTimeout(1200);
    const curUrl = checkTab.url();
    if (curUrl.includes('/login') || curUrl.includes('/uas/login') || curUrl.includes('authwall') || curUrl.includes('checkpoint') || curUrl.includes('challenge')) {
      await checkTab.close().catch(() => {});
      if (routeEnabled && typeof context.unroute === 'function') {
        await context.unroute('**/*', routeHandler).catch(() => {});
      }
      return { loggedIn: false, url: curUrl, jobs: [], discoveredCompanySites };
    }
  } catch (err) {
    if (checkTab) await checkTab.close().catch(() => {});
    if (routeEnabled && typeof context.unroute === 'function') {
      await context.unroute('**/*', routeHandler).catch(() => {});
    }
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
  const stats = { searchesRun: 0, cardsSeen: 0, skippedSeen: 0, skippedDuplicateFp: 0, skippedExcluded: 0, skippedOffDomain: 0, skippedOutOfLocation: 0, skippedSalary: 0, skippedCardPreFilter: 0, inspected: 0, overflowCount: 0, errors: [] };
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
            const tailMatch = rawDesc.match(/\n?\s*(?:Ative um alerta para vagas semelhantes|Sobre a empresa|Mais vagas|Vagas semelhantes|Set alert for similar jobs|About the company|More jobs)\b/i);
            if (tailMatch && tailMatch.index !== undefined && tailMatch.index > 80) {
              rawDesc = rawDesc.slice(0, tailMatch.index);
            }
          }
          const desc = rawDesc.replace(/\s+/g, ' ').trim().slice(0, 4500);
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
        const isTemporary = excludeTemporary && isTemporaryJob(cargo, detail.desc);
        let contratoExcluidoMatch = '';
        for (const ct of otherExcludedContracts) {
          const rx = new RegExp(`(?:regime|contrato|vaga|modelo)[:\\s-]*${escapeRe(ct)}|(?<!\\w)${escapeRe(ct)}(?!\\w)`);
          const cm = rx.exec(descNorm);
          if (!cm) continue;
          const cSnippet = descNorm.slice(Math.max(0, cm.index - 25), Math.min(descNorm.length, cm.index + cm[0].length + 25));
          if (new RegExp(`\\bnao\\s+(?:(?:e|sera|aceitamos|contratamos)\\s+)?(?:por\\s+|regime\\s+)?${escapeRe(ct)}\\b`).test(cSnippet)) continue;
          contratoExcluidoMatch = ct;
          break;
        }
        const belowMinSalary = checkMinSalary(cargo, detail.desc, minSalary);
        if (belowMinSalary) {
          stats.skippedSalary++;
          continue;
        }

        const compKey = normCompanyKey(detail.company);
        const topNorm = norm(`${item.card_text} ${detail.topText}`);
        const isRemoto = isRemoteText(topNorm);
        const isRestrictedCity = Boolean(restrictedCityRe && restrictedCityRe.test(topNorm) && !isRemoto);
        const fullNbNorm = norm(`${cargo} ${item.card_text} ${detail.topText} ${detail.desc}`);
        const avoidedNb = avoidedNeighborhoods.length > 0 && !isRemoto && avoidedNeighborhoods.some(nb => fullNbNorm.includes(nb));
        const alertas = [];
        if (avoidedNb) {
          alertas.push('Menção a bairro evitado configurado no perfil');
        }
        const isRejectedComp = Boolean(compKey && rejectedCompanySet.has(compKey));
        if (isRejectedComp) {
          alertas.push('Empresa já rejeitada anteriormente');
        }
        const matchedRejTerm = rejectedPenaltyRegexes.find(rx => rx.test(norm(cargo)));
        if (matchedRejTerm) {
          alertas.push('Padrão recorrente em rejeições anteriores');
        }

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

        let siteEmpresa = (compKey && companySitesCache[compKey]) ? companySitesCache[compKey] : 'Não informado';
        if (siteEmpresa === 'Não informado' && detail.companyUrl && !detail.alreadyApplied && !detail.closed && !isPJ && !contratoExcluidoMatch && !isRestrictedCity && !exigeFimDeSemana) {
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
            if (compKey && siteEmpresa && siteEmpresa !== 'Não informado') {
              companySitesCache[compKey] = siteEmpresa;
              discoveredCompanySites[compKey] = siteEmpresa;
            }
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
          bairro_evitado_presencial: avoidedNb,
          empresa_rejeitada: isRejectedComp,
          alerta_triagem: alertas,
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
    if (routeEnabled && typeof context.unroute === 'function') {
      await context.unroute('**/*', routeHandler).catch(() => {});
    }
    for (let i = 0; i < tabs.length; i++) {
      await tabs[i].close().catch(() => {});
    }
  }

  return { loggedIn: true, stats, jobs: allJobs, pendingOverflow, discoveredCompanySites };
}
