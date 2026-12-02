#!/usr/bin/env python3
"""Testes de integração do Lote 3 (UX Easy Apply, auto-compactação, funil Estágio e setup --wizard) — sem PII."""

from __future__ import annotations

import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import check_pii  # noqa: E402
import cli  # noqa: E402
import common  # noqa: E402
import gsheets_sync  # noqa: E402
import prepare_collector  # noqa: E402
import schemas  # noqa: E402
import storage  # noqa: E402
import tailor_cvs  # noqa: E402
import tracker  # noqa: E402

PERFIL_EXAMPLE_PATH = REPO_ROOT / "config" / "perfil_busca.example.json"
CV_EXAMPLE_PATH = REPO_ROOT / "config" / "curriculo_base.example.json"


def _run_easy_apply_harness(finish_cfg: dict, *, step_sequence: list[dict]) -> dict:
    """Executa easy_apply_finish.template.js em Node com mock fiel de page/dialog do Playwright."""
    rendered = prepare_collector.render_js_template(
        prepare_collector.FINISH_JS_TEMPLATE,
        "__FINISH_CFG_JSON__",
        finish_cfg,
    )
    harness = f"""
const finishFn = {rendered};
const steps = {json.dumps(step_sequence, ensure_ascii=False)};
let stepIdx = 0;
const actions = {{ fills: [], selects: [], clicks: [] }};

function makeLocator(items) {{
  return {{
    count: async () => items.length,
    nth: (i) => items[i],
    first: () => items[0] || makeMissing(),
    filter: ({{ hasText }}) => makeLocator(items.filter(it => hasText.test(it._text || ''))),
    allInnerTexts: async () => items.map(it => it._text || ''),
    isVisible: async () => items.length > 0 && items[0]._visible !== false,
    innerText: async () => items[0] ? (items[0]._text || '') : '',
  }};
}}

function makeMissing() {{
  return {{
    isVisible: async () => false,
    count: async () => 0,
    innerText: async () => '',
    click: async () => {{}},
  }};
}}

function wrapGroup(g) {{
  const opts = (g.options || []).map((opt) => ({{
    _text: opt.label,
    _visible: true,
    isVisible: async () => true,
    innerText: async () => opt.label,
    click: async () => {{ g.checked = true; actions.clicks.push({{ group: g.text, option: opt.label }}); }},
  }}));
  return {{
    isVisible: async () => true,
    innerText: async () => [g.text, ...opts.map(o => o._text)].join('\\n'),
    locator: (sel) => {{
      if (sel.includes('checked')) return {{ count: async () => (g.checked ? 1 : 0) }};
      return makeLocator(opts);
    }},
  }};
}}

function wrapInput(inp) {{
  return {{
    isVisible: async () => true,
    inputValue: async () => inp.value || '',
    evaluate: async () => `${{inp.label || ''}}`,
    fill: async (val) => {{ inp.value = String(val); actions.fills.push({{ label: inp.label, value: String(val) }}); }},
  }};
}}

function wrapSelect(selObj) {{
  const optLocs = (selObj.options || []).map((o) => ({{
    isVisible: async () => true,
    innerText: async () => o.label,
    getAttribute: async (attr) => (attr === 'value' ? o.value : null),
  }}));
  return {{
    isVisible: async () => true,
    inputValue: async () => selObj.value || '',
    evaluate: async () => `${{selObj.label || ''}}`,
    locator: () => makeLocator(optLocs),
    selectOption: async (val) => {{
      const chosen = typeof val === 'object' ? (selObj.options[val.index]?.value || '') : val;
      selObj.value = chosen;
      actions.selects.push({{ label: selObj.label, value: chosen }});
    }},
  }};
}}

const dialog = {{
  isVisible: async () => stepIdx < steps.length,
  innerText: async () => (steps[stepIdx] ? steps[stepIdx].dialogText || '' : ''),
  getByRole: (_role, {{ name }}) => ({{
    isVisible: async () => {{
      const cur = steps[stepIdx];
      if (!cur) return false;
      if (cur.hasSubmit && name.test('Enviar candidatura')) return true;
      if (cur.hasNext && name.test('Avançar')) return true;
      return false;
    }},
    click: async () => {{
      const cur = steps[stepIdx];
      if (cur && cur.hasSubmit && name.test('Enviar candidatura')) {{
        stepIdx = steps.length;
        return;
      }}
      if (cur && cur.requireFilled) {{
        const missingInp = (cur.inputs || []).filter(i => i.required && !i.value).map(i => `Campo obrigatório: ${{i.label}}`);
        const missingSel = (cur.selects || []).filter(s => s.required && !s.value).map(s => `Campo obrigatório: ${{s.label}}`);
        const missingGrp = (cur.groups || []).filter(g => g.required && !g.checked).map(g => `Campo obrigatório: ${{g.text}}`);
        const errs = [...missingInp, ...missingSel, ...missingGrp];
        if (errs.length > 0) {{
          cur.errors = errs;
          return;
        }}
      }}
      stepIdx += 1;
    }},
  }}),
  locator: (sel) => {{
    const cur = steps[stepIdx] || {{}};
    if (sel.includes('artdeco-inline-feedback--error')) {{
      return makeLocator((cur.errors || []).map(e => ({{ _text: e, _visible: true }})));
    }}
    if (sel.includes('radiogroup')) {{
      return makeLocator((cur.groups || []).map(wrapGroup));
    }}
    if (sel.includes('input[type="text"]')) {{
      return makeLocator((cur.inputs || []).map(wrapInput));
    }}
    if (sel === 'select') {{
      return makeLocator((cur.selects || []).map(wrapSelect));
    }}
    return makeLocator([]);
  }},
}};

const page = {{
  url: () => 'https://www.linkedin.com/jobs/view/123/',
  waitForTimeout: async () => {{}},
  getByRole: () => dialog,
  locator: () => ({{ innerText: async () => (stepIdx >= steps.length ? 'Candidatura enviada com sucesso' : '') }}),
}};

(async () => {{
  const res = await finishFn(page);
  console.log(JSON.stringify({{ result: res, actions }}));
}})();
"""
    proc = subprocess.run(["node", "-e", harness], capture_output=True, text=True, check=True)
    return json.loads(proc.stdout)


class TestBatch3EasyApplyAndCompaction(unittest.TestCase):
    def setUp(self) -> None:
        self.perfil = json.loads(PERFIL_EXAMPLE_PATH.read_text(encoding="utf-8"))
        self.cv_cfg = json.loads(CV_EXAMPLE_PATH.read_text(encoding="utf-8"))

    def test_easy_apply_opt_in_null_keeps_pause_and_configured_fills_safely(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            pw = tmp / ".playwright-mcp"
            pw.mkdir(parents=True, exist_ok=True)
            cfg_dir = tmp / "config"
            cfg_dir.mkdir(parents=True, exist_ok=True)
            p_null = json.loads(json.dumps(self.perfil))
            p_null.pop("arquivos", None)
            (cfg_dir / "perfil_busca.json").write_text(json.dumps(p_null, ensure_ascii=False), encoding="utf-8")
            out_js = pw / "run_collector.js"
            fin_js = pw / "run_finish.js"

            try:
                with patch("sys.argv", ["prepare_collector.py", "--out", str(out_js), "--finish-out", str(fin_js)]), patch(
                    "sys.stdout", io.StringIO()
                ):
                    common.configure_profile(profile_dir=tmp)
                    prepare_collector.main()
            finally:
                os.environ.pop("RESUMEE_PROFILE_DIR", None)
                common.configure_profile()

            fin_text = fin_js.read_text(encoding="utf-8")
            self.assertIn('"salaryClt": null', fin_text)
            self.assertIn('"englishLevel": null', fin_text)
            self.assertIn('"hybridAvailableCities": []', fin_text)

        base_step = {
            "hasNext": True,
            "inputs": [
                {"label": "Qual sua pretensão salarial CLT?", "value": "", "required": True},
                {"label": "Qual sua pretensão salarial PJ?", "value": "", "required": False},
            ],
            "selects": [
                {
                    "label": "Qual seu nível de inglês?",
                    "value": "",
                    "required": True,
                    "options": [
                        {"label": "Select an option", "value": ""},
                        {"label": "Básico (A1/A2)", "value": "basic"},
                        {"label": "Intermediário (B1/B2)", "value": "intermediate"},
                        {"label": "Fluente (C2)", "value": "fluent"},
                    ],
                }
            ],
            "groups": [
                {
                    "text": "Disponibilidade para modelo híbrido em Campinas?",
                    "required": True,
                    "checked": False,
                    "options": [{"label": "Sim"}, {"label": "Não"}],
                },
                {
                    "text": "Disponibilidade para atuar presencial em Barueri?",
                    "required": False,
                    "checked": False,
                    "options": [{"label": "Sim"}, {"label": "Não"}],
                },
            ],
            "requireFilled": True,
        }

        # 1) Quando null/vazio, não preenche nenhuma pergunta sensível e pausa em NEEDS_INPUT
        cfg_null = {
            "immediateStart": True,
            "availableWeekends": False,
            "restrictedCities": ["Barueri"],
            "pauseTokens": ["viag", "salar", "pretens", "remunerac", "planta"],
            "salaryClt": None,
            "englishLevel": None,
            "hybridAvailableCities": [],
        }
        res_null = _run_easy_apply_harness(cfg_null, step_sequence=[json.loads(json.dumps(base_step))])
        self.assertEqual(res_null["result"]["status"], "NEEDS_INPUT")
        self.assertEqual(res_null["actions"]["fills"], [])
        self.assertEqual(res_null["actions"]["selects"], [])
        self.assertEqual(res_null["actions"]["clicks"], [])

        # 2) Quando opt-in configurado, preenche CLT, inglês e cidade disponível, sem tocar em PJ nem Barueri
        cfg_optin = {
            **cfg_null,
            "salaryClt": "5200",
            "englishLevel": "Intermediário",
            "hybridAvailableCities": ["Campinas"],
        }
        res_opt = _run_easy_apply_harness(
            cfg_optin,
            step_sequence=[
                json.loads(json.dumps(base_step)),
                {"hasSubmit": True, "dialogText": "Revisar candidatura"},
            ],
        )
        self.assertEqual(res_opt["result"]["status"], "APPLIED")
        self.assertEqual(res_opt["actions"]["fills"], [{"label": "Qual sua pretensão salarial CLT?", "value": "5200"}])
        self.assertEqual(res_opt["actions"]["selects"], [{"label": "Qual seu nível de inglês?", "value": "intermediate"}])
        self.assertEqual(
            res_opt["actions"]["clicks"],
            [{"group": "Disponibilidade para modelo híbrido em Campinas?", "option": "Sim"}],
        )

    def test_tailor_cvs_auto_compaction_fallback_and_required_terms(self) -> None:
        cv = json.loads(json.dumps(self.cv_cfg))
        cv["resumo_template"]["max_destaques"] = 4
        cv["verificacao_pdf"] = {"termos_obrigatorios": ["MARIA OLIVEIRA", "Van Exemplo"]}
        # Coloca "Van Exemplo" no último bullet da experiência mais antiga e amplia bullets para testar redução
        cv["experiencias"][-1]["max_bullets"] = 2
        cv["experiencias"][-1]["bullets"] = [
            {"texto": "Rotina administrativa complementar sem termo obrigatório.", "tags": ["processos"], "frentes": ["Operações e Processos"], "prioridade": 1},
            {"texto": "Implantação operacional utilizando Van Exemplo com SLA.", "tags": ["erp_sistemas"], "frentes": ["Operações e Processos"], "prioridade": 2},
        ]
        vaga = {
            "Nome da Empresa": "Empresa Teste",
            "Cargo": "Analista de Operações",
            "Frente": "Operações e Processos",
            "Descrição Resumida": "Processos, Power BI, SQL, projetos, ERP, SLA, chamados.",
        }

        seen_calls: list[tuple[int, int]] = []

        def fake_render(_cfg, _sub, summary, _skills, exps, _pdf_path, **_kwargs):
            n_dest = len([s for s in summary.split(";") if s.strip()])
            n_bullets_oldest = len(exps[-1]["bullets"])
            seen_calls.append((n_dest, n_bullets_oldest))
            # Simula estouro de 1 página enquanto houver > 2 destaques OU > 1 bullet na experiência antiga
            if n_dest > 2 or n_bullets_oldest > 1:
                raise AssertionError("CV.pdf excedeu 1 página mesmo após ajuste de escala.")
            # Verifica preservação obrigatória mesmo após compactação
            joined_exps = " ".join(b for e in exps for b in e["bullets"])
            self.assertIn("Van Exemplo", joined_exps)

        with tempfile.TemporaryDirectory() as tmpdir:
            meta: dict = {}
            with patch.object(tailor_cvs.generate_cvs, "render_one_page_pdf", side_effect=fake_render), patch(
                "sys.stdout", io.StringIO()
            ):
                _jid, pdf_str = tailor_cvs.generate_for_job(
                    "job_compact_1",
                    vaga,
                    cv,
                    out_dir=Path(tmpdir),
                    meta_out=meta,
                )
            self.assertTrue(pdf_str.endswith("job_compact_1.pdf"))
            self.assertTrue(meta["compacted"])
            self.assertGreaterEqual(meta["compaction_level"], 2)
            self.assertEqual(seen_calls[-1], (2, 1))

            # Se continuar estourando em todos os níveis, mantém AssertionError
            with patch.object(
                tailor_cvs.generate_cvs,
                "render_one_page_pdf",
                side_effect=AssertionError("CV.pdf excedeu 1 página mesmo após ajuste de escala."),
            ):
                with self.assertRaises(AssertionError):
                    tailor_cvs.generate_for_job("job_fail", vaga, cv, out_dir=Path(tmpdir))


class TestBatch3FunnelAndWizard(unittest.TestCase):
    def setUp(self) -> None:
        self.perfil = json.loads(PERFIL_EXAMPLE_PATH.read_text(encoding="utf-8"))

    def test_sqlite_estagio_migration_sheets_20cols_apps_script_and_metrics(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            db_path = tmp / "vagas.db"

            # 1) Cria banco legado sem a coluna `estagio` (schema antigo de 9 colunas)
            with sqlite3.connect(str(db_path)) as conn:
                conn.executescript(
                    """
                    CREATE TABLE jobs (
                        job_id TEXT PRIMARY KEY,
                        data_json TEXT NOT NULL,
                        status TEXT NOT NULL DEFAULT '',
                        data_coleta TEXT NOT NULL DEFAULT '',
                        origem TEXT NOT NULL DEFAULT '',
                        frente TEXT NOT NULL DEFAULT '',
                        empresa TEXT NOT NULL DEFAULT '',
                        cargo TEXT NOT NULL DEFAULT '',
                        updated_at TEXT NOT NULL
                    );
                    """
                )
                row_app = {
                    "job_id": "101",
                    "Status": "Aplicado",
                    "Concluído": True,
                    "Data": "2026-12-01",
                    "Origem": "LinkedIn",
                    "Frente": "Operações e Processos",
                    "Nome da Empresa": "Empresa A",
                    "Cargo": "Analista",
                    "Link da Vaga": "https://www.linkedin.com/jobs/view/101/",
                }
                row_pen = {
                    "job_id": "102",
                    "Status": "Não Aplicado (Externo)",
                    "Concluído": False,
                    "Data": "2026-12-01",
                    "Origem": "Gupy",
                    "Frente": "Operações e Processos",
                    "Nome da Empresa": "Empresa B",
                    "Cargo": "Analista B",
                    "Link da Vaga": "https://empresab.gupy.io/jobs/102",
                }
                conn.execute(
                    "INSERT INTO jobs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    ("101", json.dumps(row_app), "Aplicado", "2026-12-01", "LinkedIn", "Operações e Processos", "Empresa A", "Analista", "2026-12-01T10:00:00"),
                )
                conn.execute(
                    "INSERT INTO jobs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    ("102", json.dumps(row_pen), "Não Aplicado (Externo)", "2026-12-01", "Gupy", "Operações e Processos", "Empresa B", "Analista B", "2026-12-01T10:00:00"),
                )

            loaded = storage.load_all_jobs(db_path)
            self.assertEqual(set(loaded["vagas"].keys()), {"101", "102"})
            with sqlite3.connect(str(db_path)) as conn:
                col_names = [r[1] for r in conn.execute("PRAGMA table_info(jobs);").fetchall()]
            self.assertIn("estagio", col_names)

            loaded["vagas"]["101"]["Estágio"] = "Entrevista"
            storage.save_all_jobs(loaded, db_path)
            reloaded = storage.load_all_jobs(db_path)
            self.assertEqual(reloaded["vagas"]["101"]["Estágio"], "Entrevista")

            # 2) compute_metrics inclui por_estagio + taxa_avanco_pct
            metrics = tracker.compute_metrics(reloaded)
            self.assertEqual(metrics["por_estagio"], {"Entrevista": 1})
            self.assertEqual(metrics["summary"]["avanco_entrevista_count"], 1)
            self.assertEqual(metrics["summary"]["taxa_avanco_pct"], 100.0)

            # 3) push_all detecta abas de 19 colunas e migra incrementalmente para 20 colunas (Coluna T = Estágio)
            headers_19 = list(gsheets_sync.SHEET_COLUMNS[:19])
            row_101_19 = list(gsheets_sync._desired_display_tuple(reloaded["vagas"]["101"], self.perfil)[:19])
            row_102_19 = list(gsheets_sync._desired_display_tuple(reloaded["vagas"]["102"], self.perfil)[:19])
            read_all_19 = {
                gsheets_sync.TAB_PENDENTES: [headers_19, row_102_19],
                gsheets_sync.TAB_HISTORICO: [headers_19, row_101_19],
                gsheets_sync.TAB_REJEITADAS: [headers_19],
            }
            info_19 = {
                "sheets": [
                    {"properties": {"sheetId": idx + 1, "title": t, "gridProperties": {"rowCount": 50, "columnCount": 19}}}
                    for idx, t in enumerate([gsheets_sync.TAB_PENDENTES, gsheets_sync.TAB_HISTORICO, gsheets_sync.TAB_REJEITADAS, gsheets_sync.TAB_LEGENDA, gsheets_sync.TAB_METRICAS])
                ]
            }
            captured_batches: list[dict] = []

            def fake_gsheets(args: list[str], _acc: str, timeout: int = 60):
                if args[:2] == ["readonly", "info"]:
                    return info_19
                if args[:2] == ["readonly", "read-all"]:
                    return read_all_19
                if args[:2] == ["mutate", "raw-batch"]:
                    payload = json.loads(Path(args[args.index("-f") + 1]).read_text(encoding="utf-8"))
                    captured_batches.append(payload)
                    return {"ok": True}
                return {}

            p_met = json.loads(json.dumps(self.perfil))
            p_met.setdefault("google_sheets", {})["aba_metricas"] = True
            p_met.setdefault("arquivos", {})["db_sqlite"] = str(db_path)

            with patch.object(gsheets_sync, "_run_gsheets", side_effect=fake_gsheets), patch.object(
                gsheets_sync.tracker, "load_historico", return_value=reloaded
            ):
                push_res = gsheets_sync.push_all("sheet_xyz", "", p_met, full_rebuild=False)

            for tab in (gsheets_sync.TAB_PENDENTES, gsheets_sync.TAB_HISTORICO, gsheets_sync.TAB_REJEITADAS):
                self.assertEqual(push_res["sync_modes"][tab]["mode"], "incremental")
                self.assertTrue(push_res["sync_modes"][tab]["migrated_columns"])

            reqs = captured_batches[0]["requests"]
            self.assertTrue(any(r.get("updateSheetProperties", {}).get("properties", {}).get("gridProperties", {}).get("columnCount") == 20 for r in reqs))
            dv_col_t = [
                r["setDataValidation"]
                for r in reqs
                if "setDataValidation" in r and r["setDataValidation"]["range"]["startColumnIndex"] == 19
            ]
            # Validação de lista na Coluna T exclusiva da aba Histórico (Aplicadas) (sheetId=2)
            self.assertEqual(len(dv_col_t), 1)
            self.assertEqual(dv_col_t[0]["range"]["sheetId"], 2)
            self.assertIn("Entrevista", [v["userEnteredValue"] for v in dv_col_t[0]["rule"]["condition"]["values"]])

            # Dashboard Métricas inclui bloco "Funil Pós-Aplicação" e mantém gráficos sem colisão
            upd_met = [r["updateCells"] for r in reqs if r.get("updateCells", {}).get("start", {}).get("sheetId") == 5]
            met_texts = [
                c.get("userEnteredValue", {}).get("stringValue", "")
                for r in upd_met[0]["rows"]
                for c in r.get("values", [])
            ]
            self.assertIn("Funil Pós-Aplicação", met_texts)

            # 4) pull_updates lê Coluna T (Estágio) de Histórico (Aplicadas) sem sobrescrever Observações
            reloaded["vagas"]["101"]["Observações"] = "Nota manual protegida"
            row_101_20 = list(gsheets_sync._desired_display_tuple(reloaded["vagas"]["101"], self.perfil))
            row_101_20[19] = "Teste Técnico"
            raw_pull = {gsheets_sync.TAB_HISTORICO: [list(gsheets_sync.SHEET_COLUMNS), row_101_20]}
            with patch.object(gsheets_sync, "_run_gsheets", return_value=raw_pull), patch.object(
                gsheets_sync.tracker, "load_historico", return_value=reloaded
            ), patch.object(gsheets_sync.tracker, "save_historico"), patch.object(
                gsheets_sync.tracker, "export_tables"
            ), patch.object(gsheets_sync.common, "FEEDBACK_PATH", tmp / "fb.json"):
                pull_res = gsheets_sync.pull_updates("sheet_xyz", "", no_export=True)
            self.assertEqual(pull_res["updated_stages"], 1)
            self.assertEqual(reloaded["vagas"]["101"]["Estágio"], "Teste Técnico")
            self.assertEqual(reloaded["vagas"]["101"]["Observações"], "Nota manual protegida")

            # 5) Apps Script preserva 20 colunas + LockService
            gs_code = (SCRIPTS_DIR / "sheets_auto_move.gs").read_text(encoding="utf-8")
            for marker in ("COL_ESTAGIO = 20", "NUM_COLS = 20", "COL_JOB_ID = 19", "LockService.getDocumentLock()"):
                self.assertIn(marker, gs_code)

    def test_setup_wizard_generates_valid_configs_and_cross_refs(self) -> None:
        for answers in (
            [
                "Joana Silva",
                "joana@exemplo.com",
                "Belo Horizonte – MG",
                "pt-BR",
                "Dados e BI",
                "Analista de BI, Analista de Dados",
                "Remoto, Híbrido",
                "3500",
                "sheet_demo_123",
                "joanauser/vagas-pdf",
                "joana@exemplo.com",
            ],
            [""] * 11,  # Enter em tudo usando defaults
        ):
            with tempfile.TemporaryDirectory() as tmpdir:
                tmp = Path(tmpdir)
                it = iter(answers)
                out_buf = io.StringIO()
                try:
                    with patch("builtins.input", side_effect=lambda _p="", seq=it: next(seq)), patch(
                        "sys.stdout", out_buf
                    ), self.assertRaises(SystemExit) as exit_ctx:
                        cli.main(["--profile-dir", str(tmp), "setup", "--wizard"])
                    self.assertEqual(exit_ctx.exception.code, 0)
                finally:
                    os.environ.pop("RESUMEE_PROFILE_DIR", None)
                    os.environ.pop("RESUMEE_PROFILE", None)
                    common.configure_profile()

                perfil_out = json.loads((tmp / "config" / "perfil_busca.json").read_text(encoding="utf-8"))
                cv_out = json.loads((tmp / "config" / "curriculo_base.json").read_text(encoding="utf-8"))
                self.assertEqual(schemas.validate_schema(perfil_out, "perfil_busca.schema.json"), [])
                self.assertEqual(schemas.validate_schema(cv_out, "curriculo_base.schema.json"), [])
                issues, _warnings = schemas.validate_cross_references(perfil_out, cv_out)
                self.assertEqual(issues, [], msg=out_buf.getvalue())
                if answers[0]:
                    self.assertEqual(perfil_out["candidato"]["nome"], "Joana Silva")
                    self.assertEqual(perfil_out["frentes"][0]["nome"], "Dados e BI")
                    self.assertEqual(cv_out["curriculos_mestres"][0]["frente"], "Dados e BI")
                    self.assertEqual(perfil_out["filtros_linkedin"]["salario_minimo_clt"], 3500)
                    self.assertEqual(perfil_out["github"]["usuario"], "joanauser")

    def test_check_pii_passes_on_batch3_files(self) -> None:
        findings = check_pii.scan_files(
            [
                Path("scripts/setup.py"),
                Path("scripts/storage.py"),
                Path("scripts/tracker.py"),
                Path("scripts/gsheets_sync.py"),
                Path("scripts/tailor_cvs.py"),
                Path("scripts/prepare_collector.py"),
                Path("tests/test_batch3_ux_and_funnel.py"),
            ],
            root=REPO_ROOT,
        )
        self.assertEqual(findings, [])


if __name__ == "__main__":
    unittest.main()
