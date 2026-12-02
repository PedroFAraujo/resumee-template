# Resumee Template — Automação Inteligente Multi-Fontes de Vagas (LinkedIn + Portais Externos)

Template completo, modular e **100% configurável** para buscar vagas no **LinkedIn** e em **portais externos** (`Gupy`, `Pandapé`, `Sólides`, `Indeed`, `Glassdoor`, `Google Jobs`, `Adzuna`, `Jooble`), filtrar e deduplicar oportunidades entre fontes com precisão, gerar currículos **ATS de 1 página em PDF** adaptados por vaga, realizar candidaturas **Easy Apply**, manter uma planilha bidirecional no **Google Sheets** com aprendizado contínuo de rejeições, hospedar PDFs no **GitHub Releases** e enviar resumos diários por **Gmail**.

> **Zero dados pessoais no código-fonte:** todo o comportamento específico do candidato (área, frentes de atuação, currículos, filtros, cidades, portais externos, e-mails, conta GitHub e credenciais) vive em arquivos de configuração ignorados pelo Git (`.env`, `config/perfil_busca.json`, `config/curriculo_base.json`).

---

## Arquitetura do Ecossistema

```mermaid
flowchart LR
    A["Google Sheets (Apps Script)"] -->|"1. pull + motivos de rejeição"| B["gsheets_sync.py"]
    B --> C["config/rejeicoes_feedback.json"]
    D["config/perfil_busca.json + .env"] --> E["prepare_collector.py"]
    D --> E2["collect_external_jobs.py"]
    E -->|"2a. Coleta paralela (3 abas)"| F["Playwright Chrome (LinkedIn)"]
    E2 -->|"2b. Coleta paralela + liveness"| F2["Gupy / Pandapé / Sólides / Indeed / Glassdoor / APIs"]
    F -->|"3. Triagem + dedup cross-portal"| G["tracker.py (historico_vagas.json / XLSX / CSV)"]
    F2 -->|"3. Triagem + dedup cross-portal"| G
    H["config/curriculo_base.json"] --> I["tailor_cvs.py"]
    G --> I
    I -->|"4. PDF 1 página ATS por vaga"| J["curriculos/personalizados/*.pdf"]
    J -->|"5. Upload exclusivo PDF"| K["Easy Apply (easy_apply_open/finish)"]
    J -->|"6. Upload incremental"| L["GitHub Releases"]
    L -->|"Links diretos de download"| B
    G -->|"7. push 4 abas + checkboxes"| B
    B -->|"8. Link da planilha + resumo por origem"| M["send_report.py (Gmail)"]
```

---

## Principais Funcionalidades

- **Coleta paralela ultrarrápida no LinkedIn (`prepare_collector.py`):**
  - Abre até 3 abas simultâneas no mesmo navegador Chrome via Playwright MCP.
  - Calcula janela dinâmica de busca (`>= 36h`, expandindo até 7 dias automaticamente se houver dias sem execução).
  - Deduplica vagas já vistas usando `job_id` e `seenFingerprints` (`empresa::cargo`) com paridade Python × JS.
  - Pré-filtra cargos excluídos, termos fora de domínio (`cargos_fora_dominio` / `termos_fora_de_escopo` + filtro opt-in `termos_relevancia_titulo`), exclusões condicionais por nível, senioridades indesejadas, contratação PJ/autônoma/temporária (configurável), escala 6x1 / finais de semana, cards de fora do escopo geográfico e cidades/regiões indisponíveis para presencial/híbrido.
  - Suporta lote extra (`pendingOverflow`) para dias com grande volume sem estourar timeout.
- **Coleta Externa Multi-Fontes em Paralelo (`collect_external_jobs.py` + `scripts/collectors/`):**
  - Arquitetura modular com conectores paralelos para **Gupy Portal**, **Páginas de Carreiras na Gupy** (`<empresa>.gupy.io`), **Pandapé** (`<empresa>.pandape.infojobs.com.br`), **Sólides** (com guarda contra falsos positivos de remoto em outros estados), **Indeed**, **Glassdoor** (via `python-jobspy` opcional) e **APIs gratuitas** (`SerpApi Google Jobs`, `Adzuna`, `Jooble`).
  - **Deduplicação cross-portal bidirecional (`tracker.job_fingerprint()`):** evita duplicar a mesma vaga entre LinkedIn, Gupy, Indeed, Sólides, Vagas.com, Catho etc., normalizando sufixos societários, localidade/modelo e removendo parâmetros UTM de URLs.
  - **Verificação leve de links ativos (`--verify-links`):** detecta páginas removidas ou silent-200 da Gupy antes de enviar para a planilha.
  - **Filtros determinísticos configuráveis e alertas (`alerta_triagem`):** avalia cidade vs estado (evitando falsos positivos do interior), remuneração mínima CLT, senioridades, vagas temporárias/PcD, termos fora de domínio, empresas rejeitadas anteriormente e bairros a evitar.
- **Currículos Mestres e Personalizados em PDF ATS (`generate_cvs.py` e `tailor_cvs.py`):**
  - Gera currículos mestres em `.md`, `.docx` e `.pdf` (1 página A4) para cada frente de atuação.
  - Gera um PDF **1 página ATS** adaptado para cada vaga aprovada, limpando sufixos geográficos/modelo do cargo e ajustando subtítulo, resumo profissional, competências e ordem de bullets conforme tags detectadas.
  - Valida automaticamente via `pypdf` se o PDF tem exatamente 1 página e preserva métricas e termos obrigatórios.
- **Easy Apply Seguro (`easy_apply_open.js` e `run_easy_apply_finish.js`):**
  - Envia **exclusivamente `.pdf`** personalizado.
  - Preenche apenas perguntas seguras configuradas em `respostas_padrao` (ex.: início imediato) e **nunca inventa** salário, disponibilidade para viagens ou perguntas desconhecidas — pausando e marcando como `Pendente - Ação Manual`.
- **Planilha Local + Google Sheets Bidirecional Incremental (`tracker.py`, `storage.py`, `gsheets_sync.py`, `sheets_auto_move.gs`):**
  - Persistência transacional em **SQLite WAL** (`planilhas/vagas.db`, com migração automática na primeira leitura se existir `historico_vagas.json` legado), checkpoints (`--resume`), telemetria de execução (`runs`) e flag `--no-export` para evitar reescritas intermediárias de `.xlsx`/`.csv`.
  - Mantém `vagas_linkedin.xlsx`, `vagas_linkedin.csv` (UTF-8 BOM, 18 colunas `A–R`) e 4 abas no Google Sheets com a Coluna R **`Origem`** + Coluna S oculta **`Job ID`** para sincronização incremental sem wipe destrutivo (preservando `Observações` manuais e reversões de status) e dropdown móvel na Coluna Q (`Motivo da Rejeição`), além de aba opt-in **`Métricas`** (`google_sheets.aba_metricas: true`):
    1. `Pendentes e Novas`
    2. `Histórico (Aplicadas)`
    3. `Histórico (Rejeitadas)`
    4. `Legenda`
  - **Apps Script (`sheets_auto_move.gs`):** ao marcar **Concluído** (Coluna A), pinta a linha de verde e move para `Histórico (Aplicadas)`; ao marcar **Rejeitado** (Coluna B), abre um **modal** perguntando o motivo, pinta de vermelho, grava na Coluna Q (`Motivo da Rejeição`) e move para `Histórico (Rejeitadas)`.
  - **Aprendizado contínuo & Scoring Explicável (`scoring.py`):** antes da próxima busca, `gsheets_sync.py pull` exporta os motivos para `config/rejeicoes_feedback.json`; o motor cruza cada vaga com `curriculo_base.json` + penalidades estruturadas de feedback, preenchendo `Compatibilidade (%)` e resumo de match/gaps em `Observações`.
- **Hospedagem de PDFs Escalável e Privada (`upload_pdfs_release.py`):**
  - Suporta particionamento mensal no GitHub Releases (`release_estrategia: "mensal"` -> `curriculos-YYYY-MM`), upload em lotes (`upload_chunk_size: 20`) com retry, provedor privado via Google Drive (`hospedagem_pdf.provedor: "gdrive"`) ou operação estritamente local (`"local"` / `github.habilitado: false`).
- **Resumo Diário Enriquecido & Analytics (`send_report.py`, `resumee metrics`):**
  - Envia e-mail em Markdown com contadores do dia, detalhamento **`Por origem:`**, **Top 5 Vagas Externas**, **Saúde dos Conectores** (última execução) e **Fila Pendente Acumulada**, além de funil completo no terminal via `uv run resumee metrics`.

---

## Pré-requisitos

| Ferramenta | Para que serve | Obrigatório? |
|---|---|---|
| **Python 3.10+** | Execução dos scripts | Sim |
| **[uv](https://docs.astral.sh/uv/)** | Execução isolada com dependências (`openpyxl`, `pypdf`, `python-docx`, `playwright`) | Sim (ou `pip install -r requirements.txt`) |
| **Node.js / `npx`** | Playwright MCP no navegador | Sim |
| **Google Chrome** | Navegação LinkedIn e renderização PDF | Sim (ou Chromium do Playwright) |
| **[GitHub CLI (`gh`)](https://cli.github.com/)** | Publicação incremental dos PDFs em Releases | Opcional (se `github.habilitado = true`) |
| **Antigravity + MCPs/Plugins** | Execução da Skill `/linkedin_vagas`, Playwright MCP, `gsheets` CLI e `gmail` CLI | Recomendado para automação completa |

---

## Passo a Passo de Configuração

### 1. Criar seu projeto a partir deste template

No GitHub, clique em **"Use this template"** (ou clone diretamente):

```bash
git clone https://github.com/PedroFAraujo/resumee-template.git meu-buscador-vagas
cd meu-buscador-vagas
```

### 2. Inicializar os arquivos locais (ou usar o Wizard interativo)

```bash
# Modo guiado interativo (recomendado para novos usuários):
uv run resumee setup --wizard

# Ou criação direta a partir dos arquivos de exemplo:
python3 scripts/setup.py
```

Esse comando cria (sem sobrescrever se já existirem):
- `config/perfil_busca.json` (a partir de `config/perfil_busca.example.json`)
- `config/curriculo_base.json` (a partir de `config/curriculo_base.example.json`)
- `.env` (a partir de `.env.example`)
- `planilhas/historico_vagas.json` e diretório `curriculos/personalizados/`

### 3. Configurar credenciais (`.env`)

Edite o arquivo `.env` na raiz do projeto:

```dotenv
LINKEDIN_EMAIL=seu.email@exemplo.com
LINKEDIN_PASSWORD=sua_senha_do_linkedin
CHROME_BIN=

# Opcionais para coleta externa complementar via API gratuita
SERPAPI_API_KEY=
ADZUNA_APP_ID=
ADZUNA_APP_KEY=
JOOBLE_API_KEY=
```

> Nunca suba o `.env` para o Git — ele já está protegido no `.gitignore`.

### 4. Configurar perfil de busca e integrações (`config/perfil_busca.json`)

Edite `config/perfil_busca.json` conforme seus dados e preferências:

| Seção | O que configurar |
|---|---|
| `candidato` | Nome completo, cidade, telefones, e-mail e URL do LinkedIn. |
| `linkedin_auth` | `auto_login: true` e `usar_env: true` (lê do `.env`). |
| `metricas_reais_confirmadas` | Seus números reais de impacto para garantir fidelidade nos currículos. |
| `filtros_linkedin.localidades` | Cidades/regiões desejadas e modelos (`Presencial`, `Híbrido`, `Remoto`). |
| `filtros_linkedin.cidades_permitidas_presencial` | Lista opcional de cidades aceitas para presencial/híbrido (vazio = qualquer cidade não restrita). |
| `filtros_linkedin.cargos_excluidos` | Termos de cargos a ignorar sempre (por similaridade). |
| `filtros_linkedin.excluir_senioridades` | Níveis/títulos a ignorar por fronteira de palavra (`Sênior`, `Sr`, `Gerente`, `Estágio`, etc.). |
| `filtros_linkedin.cargos_excluidos_condicionais` | Excluir apenas certos níveis de um termo (ex.: excluir `Sênior`, aceitar `Júnior`/`Pleno`). |
| `filtros_linkedin.tipos_contrato_excluidos` | Ex.: `["PJ", "Pessoa Jurídica"]` ou `[]` para aceitar qualquer regime. |
| `filtros_linkedin.excluir_finais_de_semana` | `true` para descartar escala 6x1 / trabalho aos sábados ou domingos. |
| `respostas_padrao` | Início imediato (`true`/`false`), `cidades_nao_disponiveis_presencial_hibrido` (ex.: `["Cidade X"]`) e `palavras_pausar_manual`. |
| `frentes` | Suas áreas-alvo (1 a 4 frentes), com `nome`, `cv_pdf`, `palavras_chave`, `buscas_booleanas` e `termos_busca`. |
| `fontes_externas` | Configuração dos conectores externos (`gupy_portal`, `gupy_empresas`, `pandape_empresas`, `solides_portal`, `jobspy`, `serpapi_google_jobs`, `adzuna`, `jooble`). |
| `github` | `habilitado` (`true`/`false`), `usuario`, `repo` (`usuario/repo-curriculos`) e `release_tag`. |
| `google_sheets` | `habilitado`, `conta_google` (opcional se usar conta padrão), `titulo_planilha`, `compartilhado_com` (deixe `spreadsheet_id` vazio para o `init` criar automaticamente). |
| `notificacao_email` | `habilitado`, `remetente` (conta do plugin Gmail), `destinatario`, `saudacao_nome` e `assunto_padrao`. |

> **Dica:** Você pode usar o sistema **só localmente** se quiser! Basta definir `"habilitado": false` em `github`, `google_sheets` e/ou `notificacao_email`.

### 5. Configurar sua base de currículo (`config/curriculo_base.json`)

O arquivo `config/curriculo_base.json` alimenta tanto os currículos mestres (`generate_cvs.py`) quanto a personalização automática por vaga (`tailor_cvs.py`).

Adapte para qualquer profissão editando:
1. **`candidato`:** `nome_completo`, `prefixo_arquivo` (usado no nome `CV_<Prefixo>_<Empresa>_<JobID>.pdf`), `linha_contato`, `cor_destaque_hex`.
2. **`verificacao_pdf.termos_obrigatorios`:** palavras/números reais que obrigatoriamente devem aparecer em todo PDF gerado (garante integridade após ajuste de escala para 1 página).
3. **`formacao` e `idiomas_cursos`:** suas graduações, certificações e idiomas.
4. **`tags_personalizacao`:** mapeamento de palavras-chave da vaga para `subtitulo`, `destaque_resumo` e `skill`.
   - *Exemplo para Engenheiro de Software:* crie tags como `backend_python`, `cloud_aws`, `arquitetura_api`, `devops_ci`.
   - *Exemplo para Marketing/Vendas:* crie tags como `crm_funil`, `midia_paga`, `seo_conteudo`, `b2b_enterprise`.
5. **`experiencias`:** suas empresas anteriores com `cargo_padrao`, `cargo_por_frente` e `bullets` anotados com `tags`, `frentes` e `prioridade`.
6. **`curriculos_mestres`:** 1 entrada por frente (alinhada ao campo `nome` em `perfil_busca.json -> frentes`).

Em seguida, gere e valide seus currículos mestres:

```bash
uv run --with python-docx --with pypdf --with playwright python3 scripts/generate_cvs.py
```

### 6. Configurar GitHub Releases (opcional, para links de download na planilha)

Autentique o `gh` CLI com sua conta do GitHub:

```bash
gh auth login --hostname github.com --web
```

Certifique-se de preencher `github.usuario` e `github.repo` em `config/perfil_busca.json`. Na primeira execução de `python3 scripts/upload_pdfs_release.py`, se o repositório e a release ainda não existirem, o script cria ambos automaticamente.

### 7. Configurar Google Sheets + Apps Script (opcional)

1. Inicialize a planilha online (certifique-se de que o plugin `gsheets` esteja conectado):
   ```bash
   uv run --with openpyxl python3 scripts/gsheets_sync.py init
   ```
   O comando cria a planilha no Google Drive, grava `spreadsheet_id` e `spreadsheet_url` automaticamente em `config/perfil_busca.json`, compartilha com `compartilhado_com` (se diferente da conta dona) e cria as 4 abas com formatação condicional.
2. Abra a planilha criada no navegador e vá em **Extensões → Apps Script**.
3. Cole o conteúdo completo de [`scripts/sheets_auto_move.gs`](scripts/sheets_auto_move.gs) e salve.
4. No seletor de funções no topo do editor, escolha **`instalarAutomacao`** e clique em **Executar** (autorize as permissões na primeira vez).
5. **Deploy opcional via CLI (`clasp`):** caso utilize [`@google/clasp`](https://github.com/google/clasp), copie `.clasp.json.example` para `.clasp.json`, preencha `scriptId` e publique com `npx @google/clasp push`.
6. Pronto! Marcar **Concluído** move a vaga em verde para `Histórico (Aplicadas)` e marcar **Rejeitado** abre o modal (ou dropdown rápido no mobile na Coluna Q) e move em vermelho para `Histórico (Rejeitadas)`.

### 8. Configurar Playwright MCP e instalar a Skill no Antigravity

Instale a skill parametrizada com o caminho absoluto do seu projeto:

```bash
python3 scripts/setup.py --install-skill --skill-name linkedin_vagas
```

Isso cria `~/.gemini/config/skills/linkedin_vagas/SKILL.md` e imprime o bloco exato para adicionar ao seu `~/.gemini/config/mcp_config.json` (com `--output-dir <SUA_PASTA>/.playwright-mcp` e `--allow-unrestricted-file-access`, necessários para o upload de PDFs no navegador).

### 9. Validar toda a configuração

```bash
python3 scripts/setup.py --validate
```

---

## Como Usar no Dia a Dia

### Modo Automático (via Skill no Chat do Antigravity)

Basta digitar no chat:

```text
/linkedin_vagas
```

O agente executará o ciclo completo:
1. Sincroniza suas marcações e motivos de rejeição do Google Sheets (`gsheets_sync.py pull`).
2. Gera os coletores com janela dinâmica e coleta novas vagas em abas paralelas no Chrome.
3. Filtra vagas fora do perfil, PJ, escalas proibidas, cidades restritas e vagas similares às suas rejeições anteriores.
4. Gera 1 PDF ATS personalizado para cada vaga aprovada antes de aplicar.
5. Envia candidaturas Easy Apply usando exclusivamente o PDF personalizado e respeitando suas `respostas_padrao`.
6. Atualiza `planilhas/vagas_linkedin.xlsx`, publica apenas os PDFs novos no GitHub Releases, sincroniza o Google Sheets (`gsheets_sync.py push`) e envia o resumo por e-mail (`send_report.py`).

### Gerenciando a Planilha Online

- **Vagas `Não Aplicado (Externo)` (amarelo)** ou **`Pendente - Ação Manual` (laranja):**
  - Baixe o PDF personalizado na coluna **Currículo Personalizado (PDF)**.
  - Acesse o **Link da Vaga** e conclua a candidatura.
  - Volte na planilha e marque **Concluído** (Coluna A).
- **Vagas que você não quer:**
  - Marque **Rejeitado** (Coluna B) e digite o motivo no modal (ex.: *"salário abaixo"*, *"exige inglês fluente"*, *"muito longe"*).
  - Na próxima execução, o agente lê `config/rejeicoes_feedback.json` e evita vagas semelhantes.

---

## Referência Rápida de Comandos

### CLI Unificado `resumee` (`pyproject.toml` + `uv.lock`)

```bash
# Setup, validação profunda (schemas, referências cruzadas, MCP e CLIs) e verificação anti-PII
uv run resumee setup
uv run resumee doctor
uv run resumee check-pii

# Gerar CVs mestres, preparar coletores e coletar fontes externas
uv run resumee build-cvs
uv run resumee prepare
uv run --extra jobspy resumee collect-external --verify-links

# Tracker, personalização paralela de PDFs, hospedagem, Sheets incremental, métricas e relatório
uv run resumee tracker stats
uv run resumee metrics --json
uv run resumee tailor --missing --workers 3 --no-export
uv run resumee upload-pdfs
uv run resumee sync pull --no-export
uv run resumee sync push
uv run resumee report --dry-run

# Opcional: operar múltiplos perfis isolados no mesmo repositório (sem tocar na raiz)
uv run resumee --profile ana setup
uv run resumee --profile ana doctor
```

> Todos os comandos legados (`python3 scripts/<script>.py ...`) continuam funcionando normalmente.

```bash
# Comandos diretos legados (compatibilidade total)
python3 scripts/setup.py
python3 scripts/setup.py --validate
python3 scripts/setup.py --install-skill --skill-name linkedin_vagas
uv run --with python-docx --with pypdf --with playwright python3 scripts/generate_cvs.py
uv run --with openpyxl python3 scripts/tracker.py stats
uv run --with playwright --with pypdf --with openpyxl python3 scripts/tailor_cvs.py --missing
python3 scripts/prepare_collector.py
uv run --with python-jobspy python3 scripts/collect_external_jobs.py --verify-links
uv run --extra dev python3 -W default -m unittest discover -s tests -v
python3 scripts/upload_pdfs_release.py
uv run --with openpyxl python3 scripts/gsheets_sync.py pull
uv run --with openpyxl python3 scripts/gsheets_sync.py push
python3 scripts/send_report.py --dry-run
```

---

## Adaptando para Outras Pessoas

Você pode criar uma cópia separada do repositório **ou** usar perfis isolados (`profiles/<nome>/`, ignorado pelo Git) no mesmo diretório:
1. Rode `uv run resumee --profile ana setup` (ou `RESUMEE_PROFILE=ana python3 scripts/setup.py`).
2. Preencha `profiles/ana/config/perfil_busca.json`, `profiles/ana/config/curriculo_base.json` e `profiles/ana/.env` (suporta `idioma_html`: `pt-BR`, `en-US` ou `es`).
3. Valide com `uv run resumee --profile ana doctor`.
4. Opcionalmente, instale uma skill dedicada com `python3 scripts/setup.py --profile ana --install-skill --skill-name linkedin_ana`.
5. **Isolamento de sessão do Playwright MCP por perfil (`BI-4`):** quando operar contas distintas do LinkedIn no mesmo computador, configure entradas separadas no `~/.gemini/config/mcp_config.json` apontando `--user-data-dir <PROJETO>/.browser_profile/<perfil>` e `--output-dir <PROJETO>/.playwright-mcp/profiles/<perfil>` para evitar mistura de cookies entre candidatos.

---

## Segurança e Privacidade

- Nunca faça commit de `.env`, `config/perfil_busca.json`, `config/curriculo_base.json`, `config/rejeicoes_feedback.json`, `profiles/`, `planilhas/*.json|xlsx|csv` ou `curriculos/*.pdf|docx|md`. Use `python3 scripts/check_pii.py` antes de qualquer commit.
- Se você optar por publicar PDFs no GitHub Releases de um repositório público, lembre-se de que os PDFs ficarão acessíveis pelo link direto da release (útil para baixar de qualquer dispositivo). Caso prefira manter tudo estritamente local, defina `"habilitado": false` em `github` no `config/perfil_busca.json`.
- O coletor e os scripts de Easy Apply **nunca** tentam contornar CAPTCHA ou 2FA — caso o LinkedIn solicite verificação, a execução para imediatamente para intervenção humana.

---

## Troubleshooting

- **PDF excedeu 1 página ao gerar:** reduza o tamanho do resumo ou a quantidade de `bullets` / `max_bullets` em `config/curriculo_base.json` (o renderizador tenta 3 níveis de escala automaticamente antes de falhar).
- **Playwright não encontra Chrome:** defina `CHROME_BIN=/caminho/para/chrome` no `.env`, ou instale o navegador do Playwright com `uv run --with playwright playwright install chromium`.
- **Upload de arquivo falha no Easy Apply:** confirme se `--allow-unrestricted-file-access` e o `--output-dir` correto estão configurados no `playwright` dentro de `~/.gemini/config/mcp_config.json`.
- **Erro de permissão no Google Sheets ou Gmail:** verifique as contas autenticadas no painel de Plugins do Antigravity (`gsheets` e `gmail`) e confirme se `google_sheets.conta_google` / `notificacao_email.remetente` correspondem a uma conta conectada (ou deixe vazio para usar a conta padrão).

---

## Licença

Distribuído sob a licença MIT. Veja [LICENSE](LICENSE).
