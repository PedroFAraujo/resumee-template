# Paridade Python × JS e Contratos

- **Regras compartilhadas:** filtros de título, remoto (com negação), PJ (com isenção de clientes/carteira PJ), outros regimes contratuais, temporário, salário mínimo, janela de `seenFingerprints` e `jobFingerprint()` devem permanecer idênticos entre Python (`scripts/rules.py`, `scripts/collectors/filters.py`) e JS (`scripts/js/collector.template.js`).
- **Contrato das 18 colunas:** manter alinhamento estrito entre `tracker.COLUMNS`, `tracker.COLUMN_WIDTHS`, `gsheets_sync.COL_WIDTHS_PX` e as constantes `COL_*` de `scripts/sheets_auto_move.gs`.
- **Sem dual-import em CLI:** `scripts/cli.py` deve resolver `scripts/` em `sys.path` e importar módulos com o mesmo nome canônico usado na execução direta.
