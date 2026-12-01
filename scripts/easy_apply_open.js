async (page) => {
  async function checkBlockedState() {
    const curUrl = (page.url() || '').toLowerCase();
    if (/\/checkpoint|\/challenge|\/authwall|\/login/.test(curUrl)) {
      return { status: 'BLOCKED_VERIFICATION', url: page.url() };
    }
    const bodyTxt = await page.locator('body').innerText().catch(() => '');
    if (/recaptcha|captcha|verifica[cç][aã]o de seguran[cç]a|security verification|two-step verification|c[oó]digo de verifica[cç][aã]o/i.test(bodyTxt)) {
      return { status: 'BLOCKED_VERIFICATION', url: page.url() };
    }
    if (/atingiu o limite|limite di[aá]rio|reached the.*easy apply limit|daily limit/i.test(bodyTxt)) {
      return { status: 'RATE_LIMITED', url: page.url() };
    }
    return null;
  }

  const initialBlocked = await checkBlockedState();
  if (initialBlocked) return initialBlocked;

  await page.waitForTimeout(1200);
  const applyBtn = page.getByRole('button', { name: /Usar a candidatura|Candidatura simplificada|Easy Apply/i }).first();
  if (!(await applyBtn.isVisible().catch(() => false))) {
    return { status: 'NO_APPLY_BTN', url: page.url() };
  }
  await applyBtn.click();
  const dialog = page.getByRole('dialog');
  await dialog.waitFor({ timeout: 10000 });

  for (let step = 0; step < 8; step++) {
    const blocked = await checkBlockedState();
    if (blocked) return blocked;

    await page.waitForTimeout(700);
    const uploadBtn = dialog.getByRole('button', { name: /Carregar currículo|Upload resume/i });
    if (await uploadBtn.isVisible().catch(() => false)) {
      await uploadBtn.click();
      return { status: 'FILE_CHOOSER_OPEN' };
    }
    const submitBtn = dialog.getByRole('button', { name: /Enviar candidatura|Submit application/i });
    if (await submitBtn.isVisible().catch(() => false)) {
      return { status: 'READY_TO_SUBMIT', text: await dialog.innerText().catch(() => '') };
    }
    const nextBtn = dialog.getByRole('button', { name: /^(Avançar|Avaliar|Revisar|Continuar|Next|Review|Continue)(\b|\s|$)/i });
    if (await nextBtn.isVisible().catch(() => false)) {
      await nextBtn.click();
    } else {
      return { status: 'NEEDS_INPUT', text: await dialog.innerText().catch(() => '') };
    }
  }
  return { status: 'NEEDS_INPUT', text: await dialog.innerText().catch(() => '') };
}
