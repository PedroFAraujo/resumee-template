---
name: {{SKILL_NAME}}
description: >-
  Executa a rotina de busca e candidatura de vagas no LinkedIn para {{CANDIDATE_NAME}}
  usando Playwright Chrome, com coleta rápida em abas paralelas, login automático opcional,
  geração e envio exclusivo de PDF personalizado, sincronização com Google Sheets e envio por e-mail.
  Acionada pelo comando /{{SKILL_NAME}} no chat.
---

# Rotina LinkedIn — {{CANDIDATE_NAME}} (`/{{SKILL_NAME}}`)

Execute a rotina otimizada de busca e candidatura de vagas no LinkedIn seguindo [linkedin_playwright_steps.md](file://{{PROJECT_DIR}}/config/linkedin_playwright_steps.md):

1. **Sincronizar marcações do Google Sheets, ler configuração/rejeições e preparar coletor paralelo**:
   - Execute `uv run --with openpyxl python3 {{PROJECT_DIR}}/scripts/gsheets_sync.py pull` para importar para `planilhas/historico_vagas.json` quaisquer vagas marcadas como concluídas ou rejeitadas na planilha (exportando os motivos para `{{PROJECT_DIR}}/config/rejeicoes_feedback.json`).
   - Leia `{{PROJECT_DIR}}/config/perfil_busca.json` (critérios, frentes, buscas booleanas, exclusões, `respostas_padrao`, métricas reais e `linkedin_auth`), `{{PROJECT_DIR}}/config/curriculo_base.json` e `{{PROJECT_DIR}}/config/rejeicoes_feedback.json`.
   - Execute `python3 {{PROJECT_DIR}}/scripts/prepare_collector.py` para gerar `{{PROJECT_DIR}}/.playwright-mcp/run_collector.js` e `{{PROJECT_DIR}}/.playwright-mcp/run_easy_apply_finish.js` com janela dinâmica automática (`>= 36h`, expandindo até 7 dias caso haja dias sem execução), `job_id`s já vistos e regras configuradas.

2. **Coleta rápida no Playwright Chrome (abas paralelas no mesmo navegador) e login automático**:
   - Execute `browser_run_code_unsafe` com `filename: ".playwright-mcp/run_collector.js"`.
   - **Se retornar `loggedIn: false`**: leia as credenciais de `{{PROJECT_DIR}}/.env` (`LINKEDIN_EMAIL` / `LINKEDIN_PASSWORD`) ou `perfil_busca.json -> linkedin_auth`, faça login em `https://www.linkedin.com/login` (se `auto_login: true`) e reexecute `.playwright-mcp/run_collector.js`.
   - **Se retornar `pendingOverflow` não vazio**: grave em `/tmp/overflow.json`, rode `python3 {{PROJECT_DIR}}/scripts/prepare_collector.py --candidates-json /tmp/overflow.json` e execute `.playwright-mcp/run_collector.js` novamente até processar todas as vagas sem risco de timeout.
   - Se pedir 2FA/código de verificação ou exibir CAPTCHA, pare imediatamente sem tentar contornar e informe o usuário.
   - Se `stats.cardsSeen === 0` (fallback de DOM), busque manualmente pelas URLs das buscas via `browser_navigate` + `browser_snapshot`.

3. **Triagem e filtros obrigatórios**:
   - Avalie todas as vagas novas respeitando `filtros_linkedin` (`compatibilidade_minima_easy_apply`, `restricao_setor`, `cargos_excluidos`, `cargos_excluidos_condicionais`, `tipos_contrato_excluidos`, `excluir_finais_de_semana`) e `respostas_padrao.cidades_nao_disponiveis_presencial_hibrido`.
   - Consulte sempre `{{PROJECT_DIR}}/config/rejeicoes_feedback.json` e **evite/descarte vagas similares** às rejeitadas anteriormente pelo candidato (mesmo padrão de cargo, setor, empresa, localidade, faixa salarial ou requisito recusado).

4. **Gerar PDFs personalizados ANTES de aplicar**:
   - Para as vagas novas aprovadas, grave um JSON temporário (inicialmente `Pendente - Ação Manual` para Easy Apply e `Não Aplicado (Externo)` para Externas) e execute:
     `uv run --with openpyxl python3 {{PROJECT_DIR}}/scripts/tracker.py upsert --json <arquivo_tmp.json>`
     `uv run --with playwright --with pypdf --with openpyxl python3 {{PROJECT_DIR}}/scripts/tailor_cvs.py --missing`

5. **Enviar candidaturas Easy Apply com PDF personalizado (fluxo rápido em 3 passos)**:
   - Para cada vaga Easy Apply aprovada, execute: `browser_navigate` → `browser_run_code_unsafe(filename="scripts/easy_apply_open.js")` → `browser_file_upload` (SEMPRE `.pdf` personalizado) → `browser_run_code_unsafe(filename=".playwright-mcp/run_easy_apply_finish.js")`.
   - Respeite `perfil_busca.json -> respostas_padrao`. Nunca invente respostas para pretensão salarial, disponibilidade para viagens ou perguntas desconhecidas: feche o modal e mantenha `Status = 'Pendente - Ação Manual'` detalhando o motivo em `Observações`. Se enviada, marque `Status = 'Aplicado'`.

6. **Atualizar planilha, publicar PDFs incrementais no GitHub, sincronizar Google Sheets e enviar e-mail**:
   - Execute `uv run --with openpyxl python3 {{PROJECT_DIR}}/scripts/tracker.py upsert --json <arquivo_final.json>`.
   - Execute `python3 {{PROJECT_DIR}}/scripts/upload_pdfs_release.py` (ignora automaticamente se `github.habilitado=false`).
   - Execute `uv run --with openpyxl python3 {{PROJECT_DIR}}/scripts/gsheets_sync.py push` (ignora automaticamente se `google_sheets.habilitado=false`).
   - Execute `python3 {{PROJECT_DIR}}/scripts/send_report.py` (ignora automaticamente se `notificacao_email.habilitado=false`).
   - Apresente o resumo final ao usuário.
