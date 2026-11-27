async (page) => {
  await page.waitForTimeout(1200);
  const applyBtn = page.getByRole('button', { name: /Usar a candidatura|Candidatura simplificada|Easy Apply/i }).first();
  if (!(await applyBtn.isVisible().catch(() => false))) {
    return { status: 'NO_APPLY_BTN', url: page.url() };
  }
  await applyBtn.click();
  const dialog = page.getByRole('dialog');
  await dialog.waitFor({ timeout: 10000 });

  for (let step = 0; step < 5; step++) {
    await page.waitForTimeout(700);
    const uploadBtn = dialog.getByRole('button', { name: /Carregar currículo|Upload resume/i });
    if (await uploadBtn.isVisible().catch(() => false)) {
      await uploadBtn.click();
      return { status: 'FILE_CHOOSER_OPEN' };
    }
    const submitBtn = dialog.getByRole('button', { name: /Enviar candidatura|Submit application/i });
    if (await submitBtn.isVisible().catch(() => false)) {
      return { status: 'READY_TO_SUBMIT', text: await dialog.innerText() };
    }
    const nextBtn = dialog.getByRole('button', { name: /^(Avançar|Avaliar|Next|Review)$/ });
    if (await nextBtn.isVisible().catch(() => false)) {
      await nextBtn.click();
    } else {
      return { status: 'NEEDS_INPUT', text: await dialog.innerText() };
    }
  }
  return { status: 'NEEDS_INPUT', text: await dialog.innerText() };
}
