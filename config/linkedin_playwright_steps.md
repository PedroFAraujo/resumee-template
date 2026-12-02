# Playbook Rápido — Coleta Multi-Fontes + Playwright LinkedIn

Guia de seletores, URLs, conectores externos e fluxo otimizado para executar a rotina de busca e candidatura em poucos turnos usando **coleta externa multi-fontes** + **Playwright MCP** (coleta paralela em múltiplas abas no mesmo navegador Chrome).

> Todos os caminhos abaixo são relativos à raiz do projeto (`{{PROJECT_DIR}}` ou diretório atual de trabalho).

## 0. Pré-requisito de Upload de PDF e Output
- Em `~/.gemini/config/mcp_config.json`, o servidor `playwright` deve apontar `--output-dir <CAMINHO_DO_PROJETO>/.playwright-mcp` e incluir `--allow-unrestricted-file-access`.
- **Multi-perfil (`--profile <nome>`):** para evitar conflito de sessão/cookies do LinkedIn entre perfis, configure um `--user-data-dir <CAMINHO_DO_PROJETO>/.browser_profile/<nome>` e `--output-dir <CAMINHO_DO_PROJETO>/.playwright-mcp/profiles/<nome>` dedicados por perfil no `mcp_config.json`.

## 1. Sincronização Inicial + Coleta Externa + Coleta LinkedIn em Lote
1. Importar para a base local (`planilhas/historico_vagas.json`) as vagas que o usuário concluiu ou rejeitou no Google Sheets (exportando os motivos para `config/rejeicoes_feedback.json`), preparar o coletor LinkedIn e rodar o coletor externo multi-fontes (`Gupy`, `Pandapé`, `Sólides`, `Indeed`, `Glassdoor`, `Google Jobs`, `Adzuna`, `Jooble`) em paralelo:
   ```bash
   uv run --with openpyxl python3 scripts/gsheets_sync.py pull
   python3 scripts/prepare_collector.py
   uv run --with python-jobspy python3 scripts/collect_external_jobs.py --verify-links
   ```
   - Caso não utilize `uv` / `python-jobspy`, execute `python3 scripts/collect_external_jobs.py --verify-links` (os conectores sem dependência/chave opcional são ignorados sem erro).
   - `prepare_collector.py` calcula automaticamente a janela dinâmica (`>= 36h`, expandindo até 7 dias conforme a última data em `planilhas/historico_vagas.json`) e injeta `seenIds`, `seenFingerprints`, exclusões configuradas (`cargos_excluidos`, `excluir_senioridades`, `excluir_temporario`, `excluir_exclusiva_pcd`, `cargos_excluidos_condicionais`, `cargos_fora_dominio`/`termos_fora_de_escopo`, `termos_relevancia_titulo`), cidades/regiões permitidas e restritas e tipos de contrato excluídos.
   - `collect_external_jobs.py --verify-links` (ou `--status` para diagnóstico) grava as vagas aprovadas em `.playwright-mcp/external_jobs.json`, já deduplicadas contra `historico_vagas.json` e entre portais (por `job_id` e `job_fingerprint`), com guarda contra falso-remoto na Sólides, e remove links encerrados (incl. silent-200 da Gupy).
2. Executar no Playwright MCP em 1 chamada:
   `browser_run_code_unsafe` com `filename: ".playwright-mcp/run_collector.js"`.
   - O script abre até `filtros_linkedin.max_abas_paralelas` abas simultâneas dentro do mesmo Chrome (padrão: 3), descarta na hora `job_id`s e `seenFingerprints` já presentes no histórico, cargos excluídos ou fora de domínio/relevância, cards com `Candidatou-se` e cards não-remotos fora do escopo geográfico ou em cidades restritas (`respostas_padrao.cidades_nao_disponiveis_presencial_hibrido` / `regioes_evitar_presencial`).
   - Para evitar timeout em dias acumulados, ele respeita orçamento de tempo e inspeciona lotes limitados por chamada. Se retornar `pendingOverflow` não vazio, salve o array em `/tmp/overflow.json`, rode `python3 scripts/prepare_collector.py --candidates-json /tmp/overflow.json` e execute `.playwright-mcp/run_collector.js` novamente até zerar.
   - **Fallback**: se `stats.cardsSeen === 0` (mudança de DOM do LinkedIn), navegar manualmente pelas URLs geradas usando `browser_navigate` + `browser_snapshot`.

## 2. Login Automático (se `loggedIn === false`)
1. Obter credenciais de `.env` (`LINKEDIN_EMAIL` / `LINKEDIN_PASSWORD` ou nomes configurados em `linkedin_auth.env_email` / `env_senha`) ou fallback em `config/perfil_busca.json -> linkedin_auth`.
2. Navegar para `https://www.linkedin.com/login`.
3. Preencher `#username` e `#password` e clicar em `button[type="submit"]`.
4. **Se pedir 2FA/código de verificação ou exibir CAPTCHA**, parar imediatamente sem tentar contornar e avisar o usuário.
5. Caso contrário, reexecutar `.playwright-mcp/run_collector.js`.

## 3. Triagem Unificada + Pré-geração dos PDFs Personalizados (ANTES de Aplicar)
1. Consolide os candidatos retornados pelo coletor do LinkedIn e `.playwright-mcp/external_jobs.json` (`data_coleta`), removendo duplicatas contra `vagas.db` e cross-portal (`job_id` / `empresa::cargo`), normalizando ATS (`Externo (Greenhouse)`, `Externo (InHire)` etc.) e pontuando com `feedback_rules`:
   ```bash
   uv run resumee triage --linkedin <lote(s).json> --external .playwright-mcp/external_jobs.json --out .playwright-mcp/triage_queue.json
   ```
2. Filtrar conforme `config/perfil_busca.json`:
   - Descartar se `is_pj === true` (quando PJ estiver em `tipos_contrato_excluidos`), se `contrato_excluido` não estiver vazio, se `is_temporary === true` (quando `excluir_temporario === true`), se `exige_fim_de_semana === true` (quando `excluir_finais_de_semana === true`), se `cidade_restrita_presencial === true`, ou se o cargo/escopo for similar a `cargos_excluidos` / `excluir_senioridades` / `cargos_excluidos_condicionais`.
   - Checar `alerta_triagem` e `link_status` nas vagas externas (quando `alerta_triagem` apontar descrição ausente, empresa rejeitada anteriormente ou bairro evitado, validar no link antes de aprovar).
   - Ler `config/rejeicoes_feedback.json` e **descartar/não aplicar** em vagas similares às rejeitadas anteriormente pelo usuário.
   - Pontuar compatibilidade (`>= filtros_linkedin.compatibilidade_minima_easy_apply`, padrão `70%`).
   - Preservar `Tipo de Candidatura` (`Easy Apply`, `Externo (Gupy)`, `Externo (Pandapé)`, `Externo (Sólides)`, `Externo (Indeed)`, `Externo (Glassdoor)`, `Externo (Vagas.com)`, `Externo (Catho)` etc.) e preencher/inferir **`Origem`** (`LinkedIn`, `Gupy`, `Pandapé`, `Sólides`, `Indeed`, `Glassdoor`, `Vagas.com`, `Catho` etc., gravada na Coluna R com formatação `WRAP` automática nas células de texto).
   - **Regra de Data:** preencher `Data` com `data_coleta` (hoje `YYYY-MM-DD`, nunca `data_publicacao`) para garantir ordenação e inclusão correta no resumo diário.
3. Gravar as vagas aprovadas em JSON temporário (inicialmente com `Status = "Pendente - Ação Manual"` para Easy Apply e `"Não Aplicado (Externo)"` para Externas) e rodar:
   ```bash
   uv run --with openpyxl python3 scripts/tracker.py upsert --json <arquivo_tmp.json> --no-export --score
   uv run --with playwright --with pypdf --with openpyxl python3 scripts/tailor_cvs.py --missing --workers 3 --no-export
   ```
   Assim todas as vagas aprovadas já terão compatibilidade calculada, `company_cache` aquecido no SQLite e seu PDF personalizado de 1 página ATS pronto em `curriculos/personalizados/` sem reescritas redundantes de XLSX/CSV.

## 4. Fluxo Rápido de Candidatura Simplificada (Easy Apply — 3 passos)
Para cada vaga `Easy Apply` aprovada (com PDF personalizado já gerado e sem restrições de localidade/jornada):
1. Abrir a vaga: `browser_navigate` para `https://www.linkedin.com/jobs/view/<JOB_ID>/`.
2. **Abrir modal e seletor de currículo em 1 turno**:
   - Executar `browser_run_code_unsafe` com `filename: "scripts/easy_apply_open.js"`.
   - O script clica em `Candidatura simplificada` / `Easy Apply`, avança a tela de contato e clica em `Carregar currículo` (`FILE_CHOOSER_OPEN`).
3. **Upload exclusivo do `.pdf` personalizado**:
   - Chamar `browser_file_upload` com `paths: ["<CAMINHO_ABSOLUTO_DO_PDF_PERSONALIZADO>"]`.
   - **NUNCA** enviar `.md` ou `.docx`.
4. **Avançar / Enviar ou Capturar Perguntas**:
   - Executar `browser_run_code_unsafe` com `filename: ".playwright-mcp/run_easy_apply_finish.js"` (gerado por `python3 scripts/prepare_collector.py`).
   - Se não houver perguntas obrigatórias pendentes fora das regras seguras de `respostas_padrao`, ele envia automaticamente e retorna `APPLIED`.
   - Se retornar `NEEDS_INPUT` com perguntas:
     - Conferir `config/perfil_busca.json -> respostas_padrao` (início imediato, cidades restritas, finais de semana, pretensão salarial, viagem).
     - Se a pergunta exigir trabalho em fim de semana/escala proibida ou localidade restrita sem possibilidade de recusa válida, descartar a candidatura e registrar como `Rejeitado` com o motivo.
     - Se pedir pretensão salarial, disponibilidade para viagens ou qualquer informação não confirmada em `perfil_busca.json` / `curriculo_base.json`: **NÃO inventar** — fechar/descartar o modal e manter `Status = "Pendente - Ação Manual"` detalhando a pergunta em `Observações`.

## 5. Finalização, Release GitHub Incremental, Google Sheets e E-mail
1. Atualizar os status finais com `uv run --with openpyxl python3 scripts/tracker.py upsert --json <arquivo_final.json>`.
2. Publicar apenas os PDFs novos na release do GitHub (se `github.habilitado=true`) e sincronizar o Google Sheets (se `google_sheets.habilitado=true`):
   ```bash
   python3 scripts/upload_pdfs_release.py
   uv run --with openpyxl python3 scripts/gsheets_sync.py push
   ```
3. Enviar o resumo formatado (incluindo contadores `Por origem:`) e o link da planilha online do Google Sheets por e-mail (se `notificacao_email.habilitado=true`):
   ```bash
   python3 scripts/send_report.py
   ```
