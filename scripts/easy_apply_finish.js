async (page) => {
  const dialog = page.getByRole('dialog');
  const norm = (s) => (s || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();

  async function fillSafeDefaults() {
    const groups = dialog.locator('fieldset, [role="radiogroup"]');
    const count = await groups.count();
    for (let i = 0; i < count; i++) {
      const grp = groups.nth(i);
      if (!(await grp.isVisible().catch(() => false))) continue;
      const txt = norm(await grp.innerText().catch(() => ''));
      // Nunca auto-responder se mencionar viagem, salario, pretensao, plantao ou fim de semana
      if (/viag|salar|pretens|remunerac|planta|sabado|domingo|finais? de semana|fim de semana|6\s*x\s*1/.test(txt)) continue;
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

  for (let step = 0; step < 5; step++) {
    await page.waitForTimeout(700);
    const submitBtn = dialog.getByRole('button', { name: /Enviar candidatura|Submit application/i });
    if (await submitBtn.isVisible().catch(() => false)) {
      await submitBtn.click();
      await page.waitForTimeout(1500);
      return { status: 'APPLIED' };
    }

    await fillSafeDefaults();

    const nextBtn = dialog.getByRole('button', { name: /^(Avançar|Avaliar|Next|Review)$/ });
    if (await nextBtn.isVisible().catch(() => false)) {
      await nextBtn.click();
      await page.waitForTimeout(800);
      const err = await dialog.locator('.artdeco-inline-feedback--error').allInnerTexts().catch(() => []);
      if (err.length > 0 && err.some(e => e.trim())) {
        return { status: 'NEEDS_INPUT', errors: err, text: await dialog.innerText() };
      }
    } else {
      return { status: 'NEEDS_INPUT', text: await dialog.innerText() };
    }
  }
  return { status: 'NEEDS_INPUT', text: await dialog.innerText() };
}
