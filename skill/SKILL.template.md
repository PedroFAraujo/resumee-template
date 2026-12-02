---
name: {{SKILL_NAME}}
description: >-
  Executa a rotina de busca multi-fontes (LinkedIn e portais externos) e candidatura para {{CANDIDATE_NAME}}
  usando Playwright Chrome + coletor externo paralelo, com login automático opcional,
  geração e envio exclusivo de PDF personalizado, sincronização com Google Sheets e envio por e-mail.
  Acionada pelo comando /{{SKILL_NAME}} no chat.
---

# Rotina de Vagas — {{CANDIDATE_NAME}} (`/{{SKILL_NAME}}`)

Execute a rotina otimizada de busca multi-fontes e candidatura seguindo [linkedin_playwright_steps.md](file://{{PROJECT_DIR}}/config/linkedin_playwright_steps.md):

1. **Sincronizar Google Sheets, ler configuração/rejeições, preparar coletor LinkedIn e rodar coletor externo**:
   - Execute `uv run --with openpyxl python3 {{PROJECT_DIR}}/scripts/gsheets_sync.py pull --no-export` para importar para `planilhas/vagas.db` / `planilhas/historico_vagas.json` quaisquer vagas marcadas como concluídas ou rejeitadas na planilha (exportando os motivos para `{{PROJECT_DIR}}/config/rejeicoes_feedback.json`).
   - Leia `{{PROJECT_DIR}}/config/perfil_busca.json` (critérios, frentes, buscas booleanas, exclusões, `fontes_externas`, `respostas_padrao`, métricas reais e `linkedin_auth`), `{{PROJECT_DIR}}/config/curriculo_base.json` e `{{PROJECT_DIR}}/config/rejeicoes_feedback.json`.
   - Execute `python3 {{PROJECT_DIR}}/scripts/prepare_collector.py` para gerar `{{PROJECT_DIR}}/.playwright-mcp/run_collector.js` e `{{PROJECT_DIR}}/.playwright-mcp/run_easy_apply_finish.js` com janela dinâmica automática, `seenIds`, `seenFingerprints` e regras configuradas.
   - Execute em paralelo/sequência a coleta externa multi-fontes com verificação de links ativos:
     `uv run --with python-jobspy python3 {{PROJECT_DIR}}/scripts/collect_external_jobs.py --verify-links` (ou `python3 {{PROJECT_DIR}}/scripts/collect_external_jobs.py --verify-links`), lendo o resultado em `{{PROJECT_DIR}}/.playwright-mcp/external_jobs.json`.

2. **Coleta rápida no Playwright Chrome (abas paralelas no mesmo navegador) e login automático**:
   - Execute `browser_run_code_unsafe` com `filename: ".playwright-mcp/run_collector.js"`.
   - **Se retornar `loggedIn: false`**: leia as credenciais de `{{PROJECT_DIR}}/.env` (`LINKEDIN_EMAIL` / `LINKEDIN_PASSWORD`) ou `perfil_busca.json -> linkedin_auth`, faça login em `https://www.linkedin.com/login` (se `auto_login: true`) e reexecute `.playwright-mcp/run_collector.js`.
   - **Se retornar `pendingOverflow` não vazio**: grave em `/tmp/overflow.json`, rode `python3 {{PROJECT_DIR}}/scripts/prepare_collector.py --candidates-json /tmp/overflow.json` e execute `.playwright-mcp/run_collector.js` novamente até processar todas as vagas sem risco de timeout.
   - Se pedir 2FA/código de verificação ou exibir CAPTCHA, pare imediatamente sem tentar contornar e informe o usuário.
   - Se `stats.cardsSeen === 0` (fallback de DOM), busque manualmente pelas URLs das buscas via `browser_navigate` + `browser_snapshot`.

3. **Triagem unificada e filtros obrigatórios**:
   - Consolide os lotes retornados pelo LinkedIn e `{{PROJECT_DIR}}/.playwright-mcp/external_jobs.json` em um único comando para deduplicação cross-portal (`job_id` e `tracker.job_fingerprint()`), normalização de ATS e scoring explicável:
     `uv run resumee triage --linkedin <lote(s).json> --external {{PROJECT_DIR}}/.playwright-mcp/external_jobs.json --out {{PROJECT_DIR}}/.playwright-mcp/triage_queue.json`
   - Respeite todos os filtros de `filtros_linkedin` (`compatibilidade_minima_easy_apply`, `restricao_setor`, `cargos_excluidos`, `excluir_senioridades`, `excluir_temporario`, `excluir_exclusiva_pcd`, `cargos_excluidos_condicionais`, `tipos_contrato_excluidos`, `excluir_finais_de_semana`) e `respostas_padrao.cidades_nao_disponiveis_presencial_hibrido` / `regioes_evitar_presencial`.
   - Avalie `alerta_triagem` e `link_status` nas vagas externas e consulte sempre `{{PROJECT_DIR}}/config/rejeicoes_feedback.json` para **evitar/descartar vagas similares** às rejeitadas anteriormente pelo candidato.
   - Grave sempre `Data` = `data_coleta` (data da coleta de hoje `YYYY-MM-DD`, nunca `data_publicacao`), preserve `Tipo de Candidatura` (`Easy Apply`, `Externo (Gupy)`, `Externo (Pandapé)`, `Externo (Sólides)`, `Externo (Indeed)`, `Externo (Glassdoor)`, `Externo (Vagas.com)`, `Externo (Catho)` etc.) e garanta o campo `Origem` (Coluna R da planilha).

4. **Gerar PDFs personalizados ANTES de aplicar**:
   - Para as vagas novas aprovadas, grave um JSON temporário (inicialmente `Pendente - Ação Manual` para Easy Apply e `Não Aplicado (Externo)` para Externas) e execute:
     `uv run --with openpyxl python3 {{PROJECT_DIR}}/scripts/tracker.py upsert --json <arquivo_tmp.json> --no-export --score`
     `uv run --with playwright --with pypdf --with openpyxl python3 {{PROJECT_DIR}}/scripts/tailor_cvs.py --missing --workers 3 --no-export`

5. **Enviar candidaturas Easy Apply com PDF personalizado (fluxo rápido em 3 passos)**:
   - Para cada vaga Easy Apply aprovada, execute: `browser_navigate` → `browser_run_code_unsafe(filename="scripts/easy_apply_open.js")` → `browser_file_upload` (SEMPRE `.pdf` personalizado) → `browser_run_code_unsafe(filename=".playwright-mcp/run_easy_apply_finish.js")`.
   - Respeite `perfil_busca.json -> respostas_padrao`. Nunca invente respostas para pretensão salarial, disponibilidade para viagens ou perguntas desconhecidas: feche o modal e mantenha `Status = 'Pendente - Ação Manual'` detalhando o motivo em `Observações`. Se enviada, marque `Status = 'Aplicado'`.

6. **Atualizar planilha, publicar PDFs incrementais no GitHub, sincronizar Google Sheets e enviar e-mail**:
   - Execute `uv run --with openpyxl python3 {{PROJECT_DIR}}/scripts/tracker.py upsert --json <arquivo_final.json>`.
   - Execute `python3 {{PROJECT_DIR}}/scripts/upload_pdfs_release.py` (ignora automaticamente se `github.habilitado=false`).
   - Execute `uv run --with openpyxl python3 {{PROJECT_DIR}}/scripts/gsheets_sync.py push` (ignora automaticamente se `google_sheets.habilitado=false`).
   - Execute `python3 {{PROJECT_DIR}}/scripts/send_report.py` (ignora automaticamente se `notificacao_email.habilitado=false`).
   - Apresente o resumo final (incluindo contadores por origem/portal) ao usuário.
