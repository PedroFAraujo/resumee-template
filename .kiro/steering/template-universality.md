# Universalidade do Template (`resumee-template`)

- **Zero hardcodes regionais ou de profissão:** nunca fixar cidades/estados (ex.: São Paulo, SP), cargos (ex.: Analista, Auxiliar) ou idiomas diretamente em regexes/lógicas de negócio. Use `scripts/rules.py` (`BR_STATES_CATALOG`, `build_outside_geo_spec`, `clean_job_title_for_display`) e configurações de `config/perfil_busca.json` / `config/curriculo_base.json`.
- **Retrocompatibilidade:** comandos legados (`python3 scripts/<script>.py`) e paths padrão na raiz (`config/`, `planilhas/`, `curriculos/`) devem funcionar sem exigir `--profile`.
- **Exemplos sincronizados:** toda nova chave em `perfil_busca.json` ou `curriculo_base.json` deve ter default seguro no código e documentação nos `*.example.json` + `config/schemas/*.schema.json`.
