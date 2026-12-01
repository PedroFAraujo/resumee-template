# Segurança Operacional e Easy Apply

- **Zero PII no repositório:** nunca commitar `.env`, `config/perfil_busca.json`, `config/curriculo_base.json`, `config/rejeicoes_feedback.json`, `planilhas/`, `profiles/`, currículos gerados ou caminhos locais `/Users/<usuario>`. Rode `python3 scripts/check_pii.py` antes de commitar.
- **Easy Apply seguro:** nunca contornar CAPTCHA/2FA (`BLOCKED_VERIFICATION`), nunca enviar `.docx`/`.md` (upload exclusivo de `.pdf` validado antes do envio), e nunca inventar respostas fora de `respostas_padrao`.
- **Segredos e subprocessos:** mascarar API keys com `common.redact_secrets()` antes de gravar erros e usar `timeout=` explícito em todo `subprocess.run()`.
