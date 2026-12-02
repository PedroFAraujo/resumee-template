async (page) => {
  const CFG = __FINISH_CFG_JSON__;
  const dialog = page.getByRole('dialog');
  const norm = (s) => (s || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
  const escapeRe = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

  const pauseTokens = (CFG.pauseTokens || ['viag', 'salar', 'pretens', 'remunerac', 'planta']).map(norm).filter(Boolean);
  const restrictedCities = (CFG.restrictedCities || []).map(norm).filter(Boolean);
  const hybridAvailableCities = (CFG.hybridAvailableCities || []).map(norm).filter(Boolean);
  const salaryClt = CFG.salaryClt ? String(CFG.salaryClt).replace(/\D+/g, '') : '';
  const englishLevelNorm = CFG.englishLevel ? norm(String(CFG.englishLevel)) : '';
  const weekendTokens = ['sabado', 'domingo', 'finais de semana', 'final de semana', '6x1', '6 x 1'];

  const ENGLISH_SYNONYMS = {
    basico: ['basico', 'basic', 'a1', 'a2', 'iniciante', 'beginner', 'elementary'],
    intermediario: ['intermediario', 'intermediate', 'b1', 'b2', 'conversacional', 'conversational'],
    avancado: ['avancado', 'advanced', 'c1', 'proficient'],
    fluente: ['fluente', 'fluent', 'c2', 'native', 'nativo', 'bilingue', 'bilingual'],
  };
  const englishTokens = ENGLISH_SYNONYMS[englishLevelNorm] || (englishLevelNorm ? [englishLevelNorm] : []);

  const allSensitiveTokens = [
    ...pauseTokens,
    ...restrictedCities,
    ...(CFG.availableWeekends ? [] : weekendTokens),
  ];
  const sensitiveRe = allSensitiveTokens.length > 0
    ? new RegExp(allSensitiveTokens.map(escapeRe).join('|'))
    : null;
  const restrictedCityRe = restrictedCities.length > 0
    ? new RegExp(restrictedCities.map(escapeRe).join('|'))
    : null;
  const nonSalarySensitiveTokens = [
    ...pauseTokens.filter(t => !/(salar|pretens|remunerac)/.test(t)),
    ...restrictedCities,
    ...(CFG.availableWeekends ? [] : weekendTokens),
  ];
  const nonSalaryPauseRe = nonSalarySensitiveTokens.length > 0
    ? new RegExp(nonSalarySensitiveTokens.map(escapeRe).join('|'))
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
    const IGNORABLE_INFO_RE = /upload do curr[ií]culo conclu[ií]do|curr[ií]culo enviado|curr[ií]culo carregado|resume uploaded|upload complete|application submitted|candidatura enviada/i;
    return raw
      .map(e => (e || '').trim())
      .filter(e => Boolean(e) && !IGNORABLE_INFO_RE.test(e));
  }

  async function getFieldLabelText(el) {
    const wrapped = await el.evaluate((node) => {
      const container = node.closest('.jobs-easy-apply-form-element, .fb-dash-form-element, [data-test-form-element], div');
      const containerTxt = container ? (container.innerText || '') : '';
      const aria = node.getAttribute('aria-label') || '';
      const ph = node.getAttribute('placeholder') || '';
      return `${aria}\n${ph}\n${containerTxt}`;
    }).catch(() => '');
    return norm(wrapped);
  }

  async function fillSafeDefaults() {
    const groups = dialog.locator('fieldset, [role="radiogroup"]');
    const count = await groups.count().catch(() => 0);
    for (let i = 0; i < count; i++) {
      const grp = groups.nth(i);
      if (!(await grp.isVisible().catch(() => false))) continue;
      const txt = norm(await grp.innerText().catch(() => ''));
      const checked = await grp.locator('input[type="radio"]:checked').count().catch(() => 0);
      if (checked > 0) continue;

      if (CFG.immediateStart && !(sensitiveRe && sensitiveRe.test(txt)) && /inicio imediato|disponibilidade imediata|immediate start/.test(txt)) {
        const yesOpt = grp.locator('label, [role="radio"], p').filter({ hasText: /^(Sim|Yes)$/i }).first();
        if (await yesOpt.isVisible().catch(() => false)) {
          await yesOpt.click();
          continue;
        }
      }

      if (englishTokens.length > 0 && /\b(ingles|english)\b/.test(txt) && !(restrictedCityRe && restrictedCityRe.test(txt))) {
        const opts = grp.locator('label, [role="radio"], p');
        const optCount = await opts.count().catch(() => 0);
        for (let j = 0; j < optCount; j++) {
          const opt = opts.nth(j);
          const optTxt = norm(await opt.innerText().catch(() => ''));
          if (optTxt && englishTokens.some(tok => new RegExp(`\\b${escapeRe(tok)}\\b`).test(optTxt))) {
            if (await opt.isVisible().catch(() => false)) {
              await opt.click();
              break;
            }
          }
        }
        continue;
      }

      if (
        hybridAvailableCities.length > 0 &&
        !(sensitiveRe && sensitiveRe.test(txt)) &&
        /(presencial|hibrid|hybrid|on[- ]site|trabalhar em|atuar em|disponibilidade|commute|desloc)/.test(txt) &&
        hybridAvailableCities.some(c => txt.includes(c))
      ) {
        const yesOpt = grp.locator('label, [role="radio"], p').filter({ hasText: /^(Sim|Yes)$/i }).first();
        if (await yesOpt.isVisible().catch(() => false)) {
          await yesOpt.click();
        }
      }
    }

    if (salaryClt) {
      const SALARY_Q_RE = /(pretens[aã]o\s+salarial|expectativa\s+salarial|sal[aá]rio\s+(?:pretendido|esperado|desejado|clt)|remunera[cç][aã]o\s+pretendida|expected\s+salary|salary\s+expectation)/;
      const PJ_GUARD_RE = /\bpj\b|pessoa\s+juridica|valor\s+hora|\bhourly\b|nota\s+fiscal/;
      const inputs = dialog.locator('input[type="text"], input[type="number"], input:not([type])');
      const inpCount = await inputs.count().catch(() => 0);
      for (let i = 0; i < inpCount; i++) {
        const inp = inputs.nth(i);
        if (!(await inp.isVisible().catch(() => false))) continue;
        const curVal = (await inp.inputValue().catch(() => '')).trim();
        if (curVal) continue;
        const labelTxt = await getFieldLabelText(inp);
        if (!SALARY_Q_RE.test(labelTxt) || PJ_GUARD_RE.test(labelTxt)) continue;
        if (nonSalaryPauseRe && nonSalaryPauseRe.test(labelTxt)) continue;
        await inp.fill(salaryClt);
      }
    }

    if (englishTokens.length > 0) {
      const selects = dialog.locator('select');
      const selCount = await selects.count().catch(() => 0);
      for (let i = 0; i < selCount; i++) {
        const sel = selects.nth(i);
        if (!(await sel.isVisible().catch(() => false))) continue;
        const curVal = norm((await sel.inputValue().catch(() => '')).trim());
        if (curVal && !/^(select|selecion)/.test(curVal)) continue;
        const labelTxt = await getFieldLabelText(sel);
        if (!/\b(ingles|english)\b/.test(labelTxt)) continue;
        const opts = sel.locator('option');
        const optCount = await opts.count().catch(() => 0);
        for (let j = 0; j < optCount; j++) {
          const opt = opts.nth(j);
          const optTxt = norm(await opt.innerText().catch(() => ''));
          if (optTxt && englishTokens.some(tok => new RegExp(`\\b${escapeRe(tok)}\\b`).test(optTxt))) {
            const val = await opt.getAttribute('value').catch(() => null);
            if (val !== null) {
              await sel.selectOption(val);
            } else {
              await sel.selectOption({ index: j });
            }
            break;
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
