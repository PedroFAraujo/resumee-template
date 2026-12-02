#!/usr/bin/env python3
"""Suíte de testes de regressão da Fase 1 (100% offline/mockada)."""

from __future__ import annotations

import datetime as dt
import io
import json
import os
import re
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

import collect_external_jobs as cej  # noqa: E402
from collectors import common as cej_common  # noqa: E402
import common  # noqa: E402
import generate_cvs  # noqa: E402
import gsheets_sync  # noqa: E402
import prepare_collector  # noqa: E402
import send_report  # noqa: E402
import setup as setup_mod  # noqa: E402
import tailor_cvs  # noqa: E402
import tracker  # noqa: E402
import upload_pdfs_release  # noqa: E402

PERFIL_EXAMPLE_PATH = REPO_ROOT / "config" / "perfil_busca.example.json"
CV_EXAMPLE_PATH = REPO_ROOT / "config" / "curriculo_base.example.json"


class TestCommonAndSetup(unittest.TestCase):
    def test_atomic_write_and_redact_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "state.json"
            common.atomic_write_json(target, {"ok": True, "n": 2})
            self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"ok": True, "n": 2})

            # Simula falha no os.replace garantindo limpeza do .tmp
            with patch("common.os.replace", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    common.atomic_write_text(target, "corrupted")
            leftovers = [p for p in Path(tmpdir).iterdir() if p.name.endswith(".tmp")]
            self.assertEqual(leftovers, [])

        with patch.dict(os.environ, {"SERPAPI_API_KEY": "secret_serp_12345", "JOOBLE_API_KEY": "secret_joo_98765"}):
            raw = (
                "HTTP Error for https://serpapi.com/search.json?q=test&api_key=secret_serp_12345 "
                "and https://br.jooble.org/api/secret_joo_98765 and app_key=inline_abc"
            )
            redacted = common.redact_secrets(raw)
            self.assertNotIn("secret_serp_12345", redacted)
            self.assertNotIn("secret_joo_98765", redacted)
            self.assertNotIn("inline_abc", redacted)
            self.assertIn("[REDACTED]", redacted)

    def test_setup_validate_no_duplicate_keys_and_timeout(self) -> None:
        with patch("setup.subprocess.run", side_effect=subprocess.TimeoutExpired(cmd=["gh"], timeout=15)) as mock_run:
            self.assertFalse(setup_mod._check_tool(["python3", "--version"]))
            self.assertEqual(mock_run.call_args.kwargs.get("timeout"), 15)

        out_buf = io.StringIO()
        with patch("setup.common.PERFIL_PATH", PERFIL_EXAMPLE_PATH), patch(
            "setup.common.CURRICULO_BASE_PATH", CV_EXAMPLE_PATH
        ), patch("setup._check_tool", return_value=True), patch(
            "setup.common.find_chrome_bin", return_value="/usr/bin/chrome"
        ), patch("sys.stdout", out_buf):
            code = setup_mod.cmd_validate(as_json=True)
        self.assertEqual(code, 0)
        report = json.loads(out_buf.getvalue())
        self.assertIn("external_api_keys", report)
        self.assertNotIn("external_apis", report)


class TestTrackerHardening(unittest.TestCase):
    def test_sanitize_spreadsheet_text_and_atomic_save(self) -> None:
        self.assertEqual(tracker.sanitize_spreadsheet_text("=CMD|'/C calc'!A0"), "'=CMD|'/C calc'!A0")
        self.assertEqual(tracker.sanitize_spreadsheet_text("+SUM(1,2)"), "'+SUM(1,2)")
        self.assertEqual(tracker.sanitize_spreadsheet_text("@SUM(A1)"), "'@SUM(A1)")
        self.assertEqual(tracker.sanitize_spreadsheet_text("-cmd"), "'-cmd")
        self.assertEqual(tracker.sanitize_spreadsheet_text("\t=1"), "'\t=1")
        self.assertEqual(tracker.sanitize_spreadsheet_text("-10"), "-10")
        self.assertEqual(tracker.sanitize_spreadsheet_text("-12.5%"), "-12.5%")
        self.assertEqual(tracker.sanitize_spreadsheet_text("https://empresa.gupy.io/jobs/1"), "https://empresa.gupy.io/jobs/1")
        self.assertTrue(tracker.sanitize_spreadsheet_text(True) is True)

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            hist_path = tmp / "historico_vagas.json"
            csv_path = tmp / "vagas_linkedin.csv"
            xlsx_path = tmp / "vagas_linkedin.xlsx"
            with patch.object(tracker, "PLANILHAS_DIR", tmp), patch.object(
                tracker, "HISTORICO_PATH", hist_path
            ), patch.object(tracker, "CSV_PATH", csv_path), patch.object(
                tracker, "XLSX_PATH", xlsx_path
            ):
                data = {
                    "vagas": {
                        "1": {
                            "Concluído": False,
                            "Rejeitado": False,
                            "Data": dt.date.today().isoformat(),
                            "Frente": "Dados",
                            "Nome da Empresa": "=1+1",
                            "Cargo": "Analista",
                            "Localidade / Modelo": "Remoto",
                            "Compatibilidade (%)": "80",
                            "Tipo de Candidatura": "Externo (Gupy)",
                            "Status": "Não Aplicado (Externo)",
                            "CV Utilizado": "",
                            "Currículo Personalizado (PDF)": "",
                            "Descrição Resumida": "+IMPORTXML()",
                            "Link da Vaga": "https://empresa.gupy.io/jobs/1",
                            "Link do Site da Empresa": "Não informado",
                            "Observações": "@alerta",
                            "Motivo da Rejeição": "",
                            "Origem": "Gupy",
                        }
                    }
                }
                tracker.save_historico(data)
                self.assertTrue(hist_path.with_name("vagas.db").exists())
                self.assertEqual(tracker.load_historico()["vagas"]["1"]["Nome da Empresa"], "=1+1")
                if tracker.Workbook is not None:
                    tracker.export_tables(data)
                    csv_txt = csv_path.read_text(encoding="utf-8-sig")
                    self.assertIn("'=1+1", csv_txt)
                    self.assertIn("'+IMPORTXML()", csv_txt)
                    self.assertIn("'@alerta", csv_txt)


class TestFiltersApisAndLiveness(unittest.TestCase):
    def setUp(self) -> None:
        self.perfil = json.loads(PERFIL_EXAMPLE_PATH.read_text(encoding="utf-8"))

    def test_remote_negation_pj_clients_and_salary_anchors(self) -> None:
        self.assertFalse(cej._has_remote_signal("Modelo presencial, não é remoto"))
        self.assertFalse(cej._has_remote_signal("Atuação Presencial (não remoto)"))
        self.assertFalse(cej._has_remote_signal("Sem possibilidade de home office"))
        self.assertTrue(cej._has_remote_signal("Trabalho 100% remoto"))

        # Negação de remoto em _evaluate_location
        allowed, _, _ = cej._evaluate_location(
            "Curitiba, PR (não remoto)",
            "",
            allowed_cities=("sao paulo",),
        )
        self.assertFalse(allowed)

        # Sólides: remoto após 600 chars e negação de remoto
        perfil_sol = json.loads(json.dumps(self.perfil))
        perfil_sol["fontes_externas"]["solides_portal"] = {
            "habilitado": True,
            "localidades": ["São Paulo - SP"],
            "incluir_remoto": True,
            "termos": [{"termo": "Analista", "frente": "Operações e Processos"}],
        }
        today_str = dt.date.today().isoformat()
        long_prefix = "Atuação em processos internos corporativos. " * 20
        fake_payload = {
            "data": {
                "data": [
                    {
                        "id": 2001,
                        "slug": "emp-a",
                        "title": "Analista de Operações",
                        "companyName": "Empresa Remoto Tardio",
                        "createdAt": today_str,
                        "homeOffice": False,
                        "city": {"name": "Belo Horizonte"},
                        "state": {"name": "Minas Gerais", "code": "MG"},
                        "description": long_prefix + " Modalidade: trabalho 100% remoto para todo o Brasil.",
                    },
                    {
                        "id": 2002,
                        "slug": "emp-b",
                        "title": "Analista de Operações",
                        "companyName": "Empresa Nao Remota",
                        "createdAt": today_str,
                        "homeOffice": False,
                        "city": {"name": "Belo Horizonte"},
                        "state": {"name": "Minas Gerais", "code": "MG"},
                        "description": "Modelo presencial, não é remoto.",
                    },
                ]
            }
        }
        stats: dict = {
            "connectors": {},
            "skipped_seen": 0,
            "deduped_cross_source": 0,
            "skipped_excluded": 0,
            "skipped_seniority": 0,
            "skipped_off_domain": 0,
            "skipped_location": 0,
            "skipped_pcd": 0,
            "skipped_temporary": 0,
            "skipped_salary": 0,
            "skipped_pj": 0,
            "skipped_weekend": 0,
        }
        with patch.object(cej_common, "_fetch_text", return_value=json.dumps(fake_payload)):
            raw = cej.collect_solides_portal(perfil_sol, hours=24, stats=stats)
        filtered = cej.filter_and_dedupe(raw, perfil_sol, set(), set(), stats)
        ids = {j["job_id"] for j in filtered}
        self.assertIn("solides_2001", ids)
        self.assertNotIn("solides_2002", ids)

        # Isenção de clientes/carteira PJ
        self.assertFalse(cej._detect_pj("Analista", "Atendimento a clientes PJ e faturamento corporativo.")[0])
        self.assertFalse(cej._detect_pj("Analista", "Gestão de carteira de Pessoa Jurídica e onboarding.")[0])
        self.assertTrue(cej._detect_pj("Analista", "Contratação regime PJ.")[0])

        # Âncora de salário vs benefício/PLR
        self.assertEqual(cej._is_below_min_salary("Analista", "Benefícios: VR R$ 1.100 e VA R$ 800", 3200), (False, None))
        self.assertEqual(cej._is_below_min_salary("Analista", "Salário R$ 2.200 + PLR R$ 6.000", 3200), (True, 2200))
        self.assertEqual(cej._is_below_min_salary("Analista", "Salário R$ 4.000 + VR R$ 900", 3200), (False, 4000))

        # Word boundary em termos curtos de _is_excluded_title
        p_short = json.loads(json.dumps(self.perfil))
        p_short["filtros_linkedin"]["cargos_excluidos"] = ["ti"]
        p_short["filtros_linkedin"]["cargos_excluidos_condicionais"] = [
            {"termo": "coord", "excluir_niveis": ["sr"]}
        ]
        self.assertFalse(cej._is_excluded_title("Analista Administrativo", p_short))
        self.assertTrue(cej._is_excluded_title("Analista de TI", p_short))
        self.assertFalse(cej._is_excluded_title("Coordenador Srsly", p_short))
        self.assertTrue(cej._is_excluded_title("Coord Sr de Operações", p_short))

    def test_serpapi_error_adzuna_env_vars_redaction_and_solides_liveness(self) -> None:
        # SerpApi: payload["error"] e redaction
        stats_serp: dict = {"connectors": {}}
        with patch.dict(os.environ, {"SERPAPI_API_KEY": "serp_secret_999"}), patch.object(
            cej_common, "_fetch_text", return_value=json.dumps({"error": "Invalid API key serp_secret_999"})
        ):
            items = cej.collect_serpapi(self.perfil, 24, stats_serp)
        self.assertEqual(items, [])
        self.assertEqual(stats_serp["connectors"]["serpapi"]["status"], "error")
        self.assertNotIn("serp_secret_999", json.dumps(stats_serp))
        self.assertIn("[REDACTED]", json.dumps(stats_serp))

        # Adzuna: env_vars customizadas e redaction em exceção
        p_adz = json.loads(json.dumps(self.perfil))
        p_adz["fontes_externas"]["adzuna"]["env_vars"] = ["CUSTOM_ADZ_ID", "CUSTOM_ADZ_KEY"]
        stats_adz: dict = {"connectors": {}}
        with patch.dict(os.environ, {"CUSTOM_ADZ_ID": "adz_id_1234", "CUSTOM_ADZ_KEY": "adz_key_5678"}), patch.object(
            cej_common, "_fetch_text", side_effect=RuntimeError("GET https://api.adzuna.com?app_id=adz_id_1234&app_key=adz_key_5678 failed")
        ):
            cej.collect_adzuna(p_adz, 24, stats_adz)
        dumped_adz = json.dumps(stats_adz)
        self.assertNotIn("adz_id_1234", dumped_adz)
        self.assertNotIn("adz_key_5678", dumped_adz)
        self.assertIn("[REDACTED]", dumped_adz)

        # Jooble: redaction da chave na URL
        stats_joo: dict = {"connectors": {}}
        with patch.dict(os.environ, {"JOOBLE_API_KEY": "jooble_secret_xyz"}), patch.object(
            cej_common, "_post_json", side_effect=RuntimeError("POST https://br.jooble.org/api/jooble_secret_xyz 500")
        ):
            cej.collect_jooble(self.perfil, 24, stats_joo)
        dumped_joo = json.dumps(stats_joo)
        self.assertNotIn("jooble_secret_xyz", dumped_joo)
        self.assertIn("[REDACTED]", dumped_joo)

        # Liveness Sólides sem __NEXT_DATA__
        with patch.object(cej_common, "_fetch_text", return_value="<html><body>Carregando...</body></html>"):
            st, reason = cej.check_job_liveness("https://empresa.vagas.solides.com.br/vaga/123")
        self.assertEqual((st, reason), ("unverified", "solides_missing_next_data"))


class TestPrepareCollectorAndEasyApply(unittest.TestCase):
    def setUp(self) -> None:
        self.perfil = json.loads(PERFIL_EXAMPLE_PATH.read_text(encoding="utf-8"))

    def test_easy_apply_finish_removed_and_dynamic_hours_br_date(self) -> None:
        self.assertFalse((SCRIPTS_DIR / "easy_apply_finish.js").exists())
        today_br = (dt.date.today() - dt.timedelta(days=3)).strftime("%d-%m-%Y")
        hist = {"vagas": {"1": {"Data": today_br}}}
        hrs = prepare_collector.compute_dynamic_hours(self.perfil, hist)
        self.assertEqual(hrs, 96)

    def test_python_js_filter_parity(self) -> None:
        # Extrai funções de JS_TEMPLATE
        helpers_m = re.search(
            r"const norm = .*?const isOutOfLocationCard = \(cardNorm, isRemoteSearch\) => \{.*?\n  \};",
            prepare_collector.JS_TEMPLATE,
            re.S,
        )
        self.assertIsNotNone(helpers_m)

        input_cfg = {
            "excludedTerms": self.perfil["filtros_linkedin"]["cargos_excluidos"] + ["TI"],
            "excludedSeniorities": self.perfil["filtros_linkedin"]["excluir_senioridades"],
            "excludeTemporary": True,
            "excludeExclusivePcd": False,
            "offDomainTerms": self.perfil["filtros_linkedin"]["cargos_fora_dominio"],
            "profileRelevanceTerms": [],
            "allowedCities": self.perfil["filtros_linkedin"]["cidades_permitidas_presencial"],
            "allowedNeighborhoods": [],
            "avoidedNeighborhoods": [],
            "conditionalExclusions": [{"termo": "Coord", "excluir_niveis": ["Sr"]}],
            "restrictedCities": [],
            "excludedContractTypes": ["PJ"],
            "excludeWeekends": True,
        }
        title_cases = [
            "Analista Administrativo Pleno",
            "Analista de TI",
            "Coord Srsly",
            "Coordenador Srsly",
            "Coord Sr de Operações",
            "Estágio em Dados",
        ]
        remote_cases = [
            "São Paulo, SP (Remoto)",
            "Curitiba, PR (não é remoto)",
            "Presencial (não remoto)",
            "Trabalho 100% remoto",
        ]
        pj_cases = [
            "Atendimento a clientes PJ e faturamento",
            "Contratação PJ",
            "Regime CLT, não é PJ",
        ]
        script = (
            f"const INPUT = {json.dumps(input_cfg)};\n"
            + helpers_m.group(0)
            + """
const { titleCases, remoteCases, pjCases } = JSON.parse(process.argv[1]);
const testPJ = (txt) => {
  const descNorm = norm(txt);
  const pjMatch = descNorm.match(/(?:regime|modelo|tipo\\s+de\\s+contrato|contratacao|vaga)[:\\s-]*(?:de\\s*)?(?:pj|pessoa\\s+juridica)\\b|\\bpessoa\\s+juridica\\b|\\(pj\\)|\\bpj\\b|\\bautonom[oa]\\b|100%\\s*comissionad[oa]/);
  if (!pjMatch || pjMatch.index === undefined) return false;
  const idx = pjMatch.index;
  const pjTrecho = descNorm.slice(Math.max(0, idx - 35), Math.min(descNorm.length, idx + 65));
  const negatedOrVendor = /nao\\s*(?:e\\s*|aceitamos\\s*|sera\\s*)?(?:pj|pessoa\\s+juridica|autonom[oa])|fornecedor(?:es)?\\s*(?:pj|pessoa\\s+juridica)|parceiros?\\s*(?:pj|pessoa\\s+juridica)|clt\\b.*nao\\s*(?:pj|pessoa\\s+juridica)|(?:clientes?|carteira|contas?|cadastr\\w*|faturamento|atendimento|produtos?|segmento|credito|vendas?|suporte)\\s*(?:de\\s+|para\\s+|a\\s+)?(?:pj|pessoa\\s+juridica)/.test(pjTrecho);
  const strongPJ = /(?:regime|modelo|tipo\\s+de\\s+contrato|contratacao|vaga)[:\\s-]*(?:de\\s*)?(?:pj|pessoa\\s+juridica)|\\(pj\\)|(?:pj|pessoa\\s+juridica)\\s*(?:ou|\\/)\\s*clt|clt\\s*(?:ou|\\/)\\s*(?:pj|pessoa\\s+juridica)|\\bautonom[oa]\\b|100%\\s*comissionad[oa]/.test(pjTrecho);
  return !negatedOrVendor && (strongPJ || !/\\bclt\\b/.test(pjTrecho));
};
console.log(JSON.stringify({
  titles: titleCases.map(t => isExcludedTitle(t)),
  remotes: remoteCases.map(r => isRemoteText(r)),
  pjs: pjCases.map(p => testPJ(p)),
}));
"""
        )
        proc = subprocess.run(
            ["node", "-e", script, json.dumps({"titleCases": title_cases, "remoteCases": remote_cases, "pjCases": pj_cases})],
            capture_output=True,
            text=True,
            check=True,
        )
        js_out = json.loads(proc.stdout)

        p_py = json.loads(json.dumps(self.perfil))
        p_py["filtros_linkedin"]["cargos_excluidos"] = input_cfg["excludedTerms"]
        p_py["filtros_linkedin"]["cargos_excluidos_condicionais"] = input_cfg["conditionalExclusions"]
        self.assertEqual(
            js_out["titles"],
            [cej._is_excluded_title(t, p_py) or cej._is_excluded_seniority(t, p_py) for t in title_cases],
        )
        self.assertEqual(js_out["remotes"], [cej._has_remote_signal(r) for r in remote_cases])
        self.assertEqual(js_out["pjs"], [cej._detect_pj("Analista", p)[0] for p in pj_cases])

    def test_worker_pool_no_tab_collision_and_no_fp_poisoning(self) -> None:
        # 1) Worker pool com 4 frentes e 3 abas garante no máximo 1 trabalho simultâneo por aba
        input_payload = {
            "seenIds": [],
            "seenFingerprints": [],
            "excludedTerms": [],
            "excludedSeniorities": [],
            "excludeTemporary": True,
            "excludeExclusivePcd": False,
            "offDomainTerms": [],
            "profileRelevanceTerms": [],
            "allowedCities": [],
            "allowedNeighborhoods": [],
            "avoidedNeighborhoods": [],
            "conditionalExclusions": [],
            "restrictedCities": [],
            "excludedContractTypes": ["PJ"],
            "excludeWeekends": True,
            "maxParallelTabs": 3,
            "searches": [
                {"frente": f"F{i}", "cv_pdf": "cv.pdf", "query": f"q{i}", "localidade_label": "SP", "is_remote": False, "url": f"https://www.linkedin.com/jobs/search/?k=F{i}"}
                for i in range(1, 5)
            ],
            "directCandidates": [],
        }
        js_code = prepare_collector.JS_TEMPLATE.replace("__INPUT_JSON__", json.dumps(input_payload))
        harness = f"""
const fn = {js_code};
let nextTabId = 0;
let maxConcurrentPerTab = 0;
function makeTab() {{
  const id = ++nextTabId;
  let curUrl = 'https://www.linkedin.com/jobs/';
  let inFlight = 0;
  return {{
    id,
    url: () => curUrl,
    goto: async (u) => {{
      inFlight++;
      if (inFlight > maxConcurrentPerTab) maxConcurrentPerTab = inFlight;
      await new Promise(r => setTimeout(r, 15));
      curUrl = u;
      inFlight--;
    }},
    waitForSelector: async () => {{}},
    waitForTimeout: async () => {{}},
    evaluate: async (fnEval) => {{
      const src = fnEval.toString();
      if (src.includes('sduiCards')) {{
        const k = new URL(curUrl).searchParams.get('k');
        return [{{ jobId: '100' + k.slice(1), title: 'Analista ' + k, cardText: 'Analista ' + k + '\\nEmpresa ' + k }}];
      }}
      if (src.includes('mainText')) {{
        const idNum = curUrl.match(/\\/view\\/(\\d+)/)?.[1] || '1';
        return {{ h1: 'Analista ' + idNum, company: 'Empresa ' + idNum, companyUrl: '', isEasyApply: true, alreadyApplied: false, closed: false, desc: 'CLT seg a sex', topText: 'São Paulo' }};
      }}
      return null;
    }},
    close: async () => {{}},
  }};
}}
const page = {{ context: () => ({{ newPage: async () => makeTab() }}) }};
fn(page).then(res => {{
  console.log(JSON.stringify({{ maxConcurrentPerTab, jobsCount: res.jobs.length, tabsCreated: nextTabId }}));
}});
"""
        proc = subprocess.run(["node", "-e", harness], capture_output=True, text=True, check=True)
        out = json.loads(proc.stdout)
        self.assertEqual(out["tabsCreated"], 3)
        self.assertEqual(out["maxConcurrentPerTab"], 1)
        self.assertEqual(out["jobsCount"], 4)

        # 2) Vaga fechada NÃO envenena seenFpSet para vaga aberta com mesmo fingerprint
        input_fp = dict(input_payload)
        input_fp["searches"] = []
        input_fp["directCandidates"] = [
            {"job_id": "111", "frente": "F1", "cv_pdf": "cv.pdf", "title_hint": "Analista", "card_text": "", "localidade_busca": "SP"},
            {"job_id": "222", "frente": "F1", "cv_pdf": "cv.pdf", "title_hint": "Analista", "card_text": "", "localidade_busca": "SP"},
        ]
        js_fp = prepare_collector.JS_TEMPLATE.replace("__INPUT_JSON__", json.dumps(input_fp))
        harness_fp = f"""
const fn = {js_fp};
function makeTab() {{
  let curUrl = 'https://www.linkedin.com/jobs/';
  return {{
    url: () => curUrl,
    goto: async (u) => {{ curUrl = u; }},
    waitForSelector: async () => {{}},
    waitForTimeout: async () => {{}},
    evaluate: async (fnEval) => {{
      if (fnEval.toString().includes('mainText')) {{
        const isFirst = curUrl.includes('/111/');
        return {{ h1: 'Analista de Dados', company: 'Empresa X', companyUrl: '', isEasyApply: true, alreadyApplied: false, closed: isFirst, desc: 'CLT', topText: 'São Paulo' }};
      }}
      return null;
    }},
    close: async () => {{}},
  }};
}}
const page = {{ context: () => ({{ newPage: async () => makeTab() }}) }};
fn(page).then(res => {{
  console.log(JSON.stringify({{ skippedDuplicateFp: res.stats.skippedDuplicateFp, jobIds: res.jobs.map(j => j.job_id) }}));
}});
"""
        proc_fp = subprocess.run(["node", "-e", harness_fp], capture_output=True, text=True, check=True)
        out_fp = json.loads(proc_fp.stdout)
        self.assertEqual(out_fp["skippedDuplicateFp"], 0)
        self.assertIn("222", out_fp["jobIds"])

    def test_easy_apply_open_and_finish_guards(self) -> None:
        open_js = (SCRIPTS_DIR / "easy_apply_open.js").read_text(encoding="utf-8")
        finish_js = prepare_collector.FINISH_JS_TEMPLATE.replace(
            "__FINISH_CFG_JSON__",
            json.dumps({"immediateStart": True, "availableWeekends": False, "restrictedCities": [], "pauseTokens": ["salar"]}),
        )

        harness = f"""
const openFn = {open_js};
const finishFn = {finish_js};

function makeLoc(opts) {{
  return {{
    isVisible: async () => Boolean(opts.visible),
    count: async () => opts.count ?? (opts.items ? opts.items.length : (opts.visible ? 1 : 0)),
    nth: (i) => makeLoc(opts.items[i] || {{}}),
    first: () => makeLoc(opts),
    innerText: async () => opts.text || '',
    allInnerTexts: async () => opts.texts || [],
    click: async () => {{ if (opts.onClick) await opts.onClick(); }},
    waitFor: async () => {{}},
    locator: (sel) => opts.sub ? opts.sub(sel) : makeLoc({{ visible: false, count: 0, items: [] }}),
    getByRole: (_r, p) => opts.getByRole ? opts.getByRole(p) : makeLoc({{ visible: false }}),
    filter: () => makeLoc({{ visible: false }}),
  }};
}}

async function run() {{
  // 1) CAPTCHA/checkpoint em easy_apply_open
  const resBlocked = await openFn({{
    url: () => 'https://www.linkedin.com/checkpoint/challenge/123',
    waitForTimeout: async () => {{}},
    locator: () => makeLoc({{ text: '' }}),
  }});

  // 2) .docx selecionado em modal com seção de currículo -> bloqueado
  const dlgDocx = makeLoc({{
    visible: true,
    text: 'Currículo\\nCV_Antigo.docx',
    getByRole: (p) => /Enviar candidatura/i.test(String(p.name)) ? makeLoc({{ visible: true }}) : makeLoc({{ visible: false }}),
    sub: (sel) => {{
      if (sel.includes('jobs-document-upload-redesign-card__container--selected')) {{
        return makeLoc({{ count: 1, items: [{{ visible: true, text: 'CV_Antigo.docx' }}] }});
      }}
      if (sel.includes('jobs-document-upload-redesign-card__container')) {{
        return makeLoc({{ count: 1, items: [{{ visible: true, text: 'CV_Antigo.docx' }}] }});
      }}
      return makeLoc({{ count: 0, items: [], texts: [] }});
    }},
  }});
  const resDocx = await finishFn({{
    url: () => 'https://www.linkedin.com/jobs/view/1/',
    waitForTimeout: async () => {{}},
    locator: () => makeLoc({{ text: '' }}),
    getByRole: () => dlgDocx,
  }});

  // 3) 1-clique sem seção de currículo + confirmação real -> APPLIED
  let submitted = false;
  const dlg1Click = makeLoc({{
    visible: true,
    text: 'Revisar candidatura',
    getByRole: (p) => /Enviar candidatura/i.test(String(p.name))
      ? makeLoc({{ visible: !submitted, onClick: async () => {{ submitted = true; }} }})
      : makeLoc({{ visible: false }}),
    sub: () => makeLoc({{ count: 0, items: [], texts: [] }}),
  }});
  const res1Click = await finishFn({{
    url: () => 'https://www.linkedin.com/jobs/view/2/',
    waitForTimeout: async () => {{}},
    locator: () => makeLoc({{ text: submitted ? 'Sua candidatura foi enviada' : '' }}),
    getByRole: () => dlg1Click,
  }});

  // 4) Submit não fecha modal e não confirma -> SUBMIT_UNCONFIRMED
  const dlgUnconfirmed = makeLoc({{
    visible: true,
    text: 'Revisar candidatura',
    getByRole: (p) => /Enviar candidatura/i.test(String(p.name))
      ? makeLoc({{ visible: true, onClick: async () => {{}} }})
      : makeLoc({{ visible: false }}),
    sub: () => makeLoc({{ count: 0, items: [], texts: [] }}),
  }});
  const resUnconfirmed = await finishFn({{
    url: () => 'https://www.linkedin.com/jobs/view/3/',
    waitForTimeout: async () => {{}},
    locator: () => makeLoc({{ text: '' }}),
    getByRole: () => dlgUnconfirmed,
  }});

  console.log(JSON.stringify({{ resBlocked, resDocx, res1Click, resUnconfirmed }}));
}}
run();
"""
        proc = subprocess.run(["node", "-e", harness], capture_output=True, text=True, check=True)
        res = json.loads(proc.stdout)
        self.assertEqual(res["resBlocked"]["status"], "BLOCKED_VERIFICATION")
        self.assertEqual(res["resDocx"]["status"], "NEEDS_INPUT")
        self.assertEqual(res["resDocx"]["reason"], "NON_PDF_RESUME_SELECTED")
        self.assertEqual(res["res1Click"]["status"], "APPLIED")
        self.assertEqual(res["resUnconfirmed"]["status"], "NEEDS_INPUT")
        self.assertEqual(res["resUnconfirmed"]["reason"], "SUBMIT_UNCONFIRMED")


class TestCvsAndTailor(unittest.TestCase):
    def setUp(self) -> None:
        self.cv_cfg = json.loads(CV_EXAMPLE_PATH.read_text(encoding="utf-8"))

    def test_detect_tags_word_boundaries_and_symbols(self) -> None:
        vaga_false = {
            "Frente": "Operações",
            "Cargo": "Analista Administrativo (Híbrido)",
            "Descrição Resumida": "Acompanhamento consolidado e disponibilidade para atuar em backoffice.",
            "Observações": "",
        }
        tags_false = tailor_cvs.detect_tags(vaga_false, self.cv_cfg)
        self.assertNotIn("dados_bi", tags_false)

        vaga_dados = {
            "Frente": "Dados",
            "Cargo": "Analista de Dados",
            "Descrição Resumida": "Construção de painéis em Power BI e SQL.",
            "Observações": "",
        }
        tags_dados = tailor_cvs.detect_tags(vaga_dados, self.cv_cfg)
        self.assertIn("dados_bi", tags_dados)

        cfg_symbols = {
            "tags_personalizacao": {
                "stack_ms": {"keywords": ["c++", "c#", ".net"]},
            }
        }
        tags_sym = tailor_cvs.detect_tags(
            {"Cargo": "Desenvolvedor C++, C# e .NET", "Descrição Resumida": ""},
            cfg_symbols,
        )
        self.assertEqual(tags_sym, ["stack_ms"])

    def test_build_summary_cleans_cargo_and_sanitize_hex_color(self) -> None:
        vaga = {
            "Cargo": "Analista de Dados Pleno - São Paulo / SP | Empresa X",
            "Nome da Empresa": "Empresa X",
            "Frente": "Análise e Dados",
        }
        summary = tailor_cvs.build_summary(vaga, ["dados_bi"], self.cv_cfg)
        self.assertIn("Analista de Dados Pleno (Empresa X)", summary)
        self.assertNotIn("São Paulo / SP", summary)

        cfg_bad = json.loads(json.dumps(self.cv_cfg))
        cfg_bad["candidato"]["cor_destaque_hex"] = "red; background: url(evil)"
        html_out = generate_cvs.render_html(cfg_bad, "SUB", "RES", "SK", [])
        self.assertIn("#164e78", html_out)
        self.assertNotIn("url(evil)", html_out)

    def test_build_skills_preserves_required_pdf_terms_within_max_skills(self) -> None:
        cfg = {
            "resumo_template": {"max_skills": 4},
            "verificacao_pdf": {"termos_obrigatorios": ["IntegracaoX"]},
            "skills_padrao": ["Skill Base", "IntegracaoX (Plataforma)"],
            "curriculos_mestres": [
                {"frente": "Operações", "skills_extras_frente": ["Extra 1", "Extra 2"]}
            ],
            "tags_personalizacao": {
                "t1": {"skill": "Skill Tag 1"},
                "t2": {"skill": "Skill Tag 2"},
                "t3": {"skill": "Skill Tag 3"},
            },
        }
        result = tailor_cvs.build_skills({"Frente": "Operações"}, ["t1", "t2", "t3"], cfg)
        parts = result.split(" • ")
        self.assertEqual(len(parts), 4)
        self.assertIn("IntegracaoX (Plataforma)", parts)

    def test_render_one_page_pdf_dom_height_tolerance(self) -> None:
        class FakePage:
            def __init__(self, heights_by_scale: dict[int, int]) -> None:
                self.heights = heights_by_scale
                self.cur_scale = 0
                self.pdf_calls: list[int] = []

            def emulate_media(self, media: str = "print") -> None:
                pass

            def set_viewport_size(self, size: dict) -> None:
                for idx, (w, _) in enumerate(generate_cvs.SCALE_A4_BOX_PX):
                    if size["width"] == w:
                        self.cur_scale = idx

            def set_content(self, html_str: str, wait_until: str = "load") -> None:
                pass

            def evaluate(self, _expr: str) -> int:
                return self.heights[self.cur_scale]

            def pdf(self, path: str, **_kwargs) -> None:
                self.pdf_calls.append(self.cur_scale)
                Path(path).write_bytes(b"%PDF-1.4 mock")

        with tempfile.TemporaryDirectory() as tmpdir:
            pdf_path = Path(tmpdir) / "cv.pdf"
            # Caso 1: scale 0 estoura (> 1050 + 8 = 1058), scale 1 cabe (<= 1062 + 8)
            p1 = FakePage({0: 1150, 1: 1055, 2: 980})
            with patch.object(generate_cvs, "verify_pdf", return_value=True):
                generate_cvs.render_one_page_pdf(self.cv_cfg, "S", "R", "K", [], pdf_path, page=p1)
            self.assertEqual(p1.pdf_calls, [1])

            # Caso 2: tolerância positiva (+8px): 1054 <= 1050 + 8 -> mantém scale 0!
            p2 = FakePage({0: 1054, 1: 990, 2: 950})
            with patch.object(generate_cvs, "verify_pdf", return_value=True):
                generate_cvs.render_one_page_pdf(self.cv_cfg, "S", "R", "K", [], pdf_path, page=p2)
            self.assertEqual(p2.pdf_calls, [0])

    def test_tailor_cvs_empty_skips_export_and_isolates_batch_failures(self) -> None:
        # 1) Sem targets -> não chama export_tables
        with tempfile.TemporaryDirectory() as tmpdir1:
            tmp1 = Path(tmpdir1)
            with patch.object(tailor_cvs.common, "load_curriculo_base", return_value=self.cv_cfg), patch.object(
                tailor_cvs.common, "load_perfil", return_value={}
            ), patch.object(tailor_cvs.common, "PERSONALIZADOS_DIR", tmp1), patch.object(
                tailor_cvs.tracker, "_effective_db_path", return_value=tmp1 / "vagas.db"
            ), patch.object(tailor_cvs.tracker, "load_historico", return_value={"vagas": {}}), patch.object(
                tailor_cvs.tracker, "export_tables"
            ) as mock_export, patch.object(sys, "argv", ["tailor_cvs.py", "--missing"]):
                tailor_cvs.main()
        mock_export.assert_not_called()

        # 2) Falha em 1 vaga do lote -> salva sucesso da outra e sai com código 1
        hist = {
            "vagas": {
                "ok_1": {"Cargo": "Analista", "Nome da Empresa": "Alfa", "Currículo Personalizado (PDF)": ""},
                "fail_2": {"Cargo": "Analista", "Nome da Empresa": "Beta", "Currículo Personalizado (PDF)": ""},
            }
        }

        def fake_gen(jid: str, _v: dict, _cfg: dict, page=None, chrome_bin=None, out_dir=None, **_kwargs):
            if jid == "fail_2":
                raise AssertionError("excedeu 1 página")
            return jid, "/tmp/ok_1.pdf"

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            with patch.object(tailor_cvs.common, "load_curriculo_base", return_value=self.cv_cfg), patch.object(
                tailor_cvs.common, "load_perfil", return_value={}
            ), patch.object(tailor_cvs.common, "PERSONALIZADOS_DIR", tmp), patch.object(
                tailor_cvs.tracker, "_effective_db_path", return_value=tmp / "vagas.db"
            ), patch.object(tailor_cvs.tracker, "load_historico", return_value=hist), patch.object(
                tailor_cvs, "generate_for_job", side_effect=fake_gen
            ), patch.object(tailor_cvs.tracker, "save_historico") as mock_save, patch.object(
                tailor_cvs.tracker, "export_tables"
            ) as mock_exp, patch.dict(sys.modules, {"playwright": None, "playwright.sync_api": None}), patch.object(
                sys, "argv", ["tailor_cvs.py", "--missing"]
            ):
                with self.assertRaises(SystemExit) as cm:
                    tailor_cvs.main()
                self.assertEqual(cm.exception.code, 1)
            mock_save.assert_called_once()
            mock_exp.assert_called_once()
            self.assertEqual(hist["vagas"]["ok_1"]["Currículo Personalizado (PDF)"], "/tmp/ok_1.pdf")
            self.assertEqual(hist["vagas"]["fail_2"]["Currículo Personalizado (PDF)"], "")


class TestSyncAndReport(unittest.TestCase):
    def setUp(self) -> None:
        self.perfil = json.loads(PERFIL_EXAMPLE_PATH.read_text(encoding="utf-8"))

    def test_gsheets_parse_pull_and_single_info_in_push(self) -> None:
        raw_blocks = (
            "--- Pendentes e Novas ---\n"
            + json.dumps([tracker.COLUMNS])
            + "\n--- Histórico (Rejeitadas) ---\n"
            + json.dumps([
                tracker.COLUMNS,
                [False, True, "01-12-2026", "Dados", "Emp X", "Analista", "SP", "80", "Externo", "Rejeitado", "", "", "", "https://www.linkedin.com/jobs/view/999/", "", "", "salário abaixo", "LinkedIn"],
            ])
        )
        parsed = gsheets_sync._parse_read_all(raw_blocks)
        self.assertIn("Pendentes e Novas", parsed)
        self.assertIn("Histórico (Rejeitadas)", parsed)

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            fb_path = tmp / "rejeicoes_feedback.json"
            hist_data = {
                "vagas": {
                    "999": {
                        "Nome da Empresa": "Emp X",
                        "Cargo": "Analista",
                        "Link da Vaga": "https://www.linkedin.com/jobs/view/999/",
                        "Status": "Pendente - Ação Manual",
                        "Concluído": False,
                        "Rejeitado": False,
                        "Observações": "",
                        "Motivo da Rejeição": "",
                    }
                }
            }
            with patch.object(gsheets_sync, "_run_gsheets", return_value=raw_blocks), patch.object(
                gsheets_sync.tracker, "load_historico", return_value=hist_data
            ), patch.object(gsheets_sync.tracker, "save_historico"), patch.object(
                gsheets_sync.tracker, "export_tables"
            ), patch.object(gsheets_sync.common, "FEEDBACK_PATH", fb_path):
                res = gsheets_sync.pull_updates("sheet123", "")
            self.assertEqual(res["pulled_rejected"], 1)
            self.assertEqual(res["updated_reasons"], 1)
            self.assertEqual(hist_data["vagas"]["999"]["Status"], "Rejeitado")
            self.assertTrue(fb_path.exists())

        # push_all deve chamar readonly info apenas 1 vez quando as 4 abas já existem
        info_payload = {
            "sheets": [
                {"properties": {"sheetId": idx, "title": t, "gridProperties": {"rowCount": 100, "columnCount": 18}}, "conditionalFormats": []}
                for idx, t in enumerate([gsheets_sync.TAB_PENDENTES, gsheets_sync.TAB_HISTORICO, gsheets_sync.TAB_REJEITADAS, gsheets_sync.TAB_LEGENDA])
            ]
        }
        calls: list[list[str]] = []

        def fake_gsheets(args: list[str], _acc: str):
            calls.append(args)
            if args[:2] == ["readonly", "info"]:
                return info_payload
            return {}

        with patch.object(gsheets_sync, "_run_gsheets", side_effect=fake_gsheets), patch.object(
            gsheets_sync.tracker, "load_historico", return_value={"vagas": {}}
        ):
            gsheets_sync.push_all("sheet123", "", self.perfil)
        info_calls = [c for c in calls if c[:2] == ["readonly", "info"]]
        self.assertEqual(len(info_calls), 1)

        # Sanitiza \n/\r em HYPERLINK
        grid = gsheets_sync._build_sheet_rows(
            [{"Nome da Empresa": "E", "Cargo": "C", "Link da Vaga": "https://ex.com/\nfoo"}],
            self.perfil,
        )
        col_link = tracker.COLUMNS.index("Link da Vaga")
        formula = grid[1]["values"][col_link]["userEnteredValue"]["formulaValue"]
        self.assertNotIn("\n", formula)

    def test_send_report_br_date_github_copy_cleanup_and_timeouts(self) -> None:
        md_no_gh = send_report.build_markdown([], "01/12/2026", "Maria", github_enabled=False)
        self.assertIn("curriculos/personalizados/", md_no_gh)
        self.assertNotIn("cada link baixa", md_no_gh)

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            hist_path = tmp / "historico_vagas.json"
            hist_path.write_text(
                json.dumps(
                    {
                        "vagas": {
                            "v1": {
                                "Data": "01-12-2026",
                                "Status": "Aplicado",
                                "Nome da Empresa": "Alfa",
                                "Cargo": "Analista",
                                "Origem": "LinkedIn",
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            perfil_send = json.loads(json.dumps(self.perfil))
            perfil_send["notificacao_email"]["destinatario"] = "real@exemplo.com"
            perfil_send["github"]["habilitado"] = False

            seen_timeouts: list[int | None] = []

            def fake_subproc(cmd, **_kwargs):
                seen_timeouts.append(_kwargs.get("timeout"))
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            out_buf = io.StringIO()
            with patch.object(send_report.common, "load_perfil", return_value=perfil_send), patch.object(
                send_report.common, "HISTORICO_PATH", hist_path
            ), patch.object(send_report.common, "PLAYWRIGHT_DIR", tmp), patch.object(
                send_report.subprocess, "run", side_effect=fake_subproc
            ), patch("sys.stdout", out_buf), patch.object(
                sys, "argv", ["send_report.py", "--date", "2026-12-01"]
            ):
                send_report.main()
            res = json.loads(out_buf.getvalue())
            self.assertEqual(res["status"], "sent")
            self.assertEqual(seen_timeouts, [45])
            # Arquivo temporário deve ser removido após envio
            leftovers = list(tmp.glob("resumo_linkedin_*.md"))
            self.assertEqual(leftovers, [])

        # upload_pdfs_release passa timeout ao subprocess.run
        with patch.object(upload_pdfs_release.subprocess, "run") as mock_gh:
            mock_gh.return_value = subprocess.CompletedProcess(["gh"], 0, stdout="user", stderr="")
            upload_pdfs_release._run_gh(["gh", "api", "user"], timeout=30)
            self.assertEqual(mock_gh.call_args.kwargs.get("timeout"), 30)

        # Contrato do Apps Script sheets_auto_move.gs
        gs_src = (SCRIPTS_DIR / "sheets_auto_move.gs").read_text(encoding="utf-8")
        for marker in ("COL_JOB_ID = 19", "LockService.getDocumentLock()", "_isLinhaVazia", "_encontrarLinhaVaga"):
            self.assertIn(marker, gs_src)


if __name__ == "__main__":
    unittest.main()
