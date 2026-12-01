#!/usr/bin/env python3
"""Suíte de testes da Fase 2: regras universais, paridade Python x JS, i18n, CLI/perfis, schemas e anti-PII."""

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

import check_pii  # noqa: E402
import cli  # noqa: E402
import collect_external_jobs as cej  # noqa: E402
import common  # noqa: E402
import generate_cvs  # noqa: E402
import prepare_collector  # noqa: E402
import rules  # noqa: E402
import schemas  # noqa: E402
import setup as setup_mod  # noqa: E402
import tailor_cvs  # noqa: E402
import tracker  # noqa: E402

PERFIL_EXAMPLE_PATH = REPO_ROOT / "config" / "perfil_busca.example.json"
CV_EXAMPLE_PATH = REPO_ROOT / "config" / "curriculo_base.example.json"


class TestRulesAndUniversality(unittest.TestCase):
    def test_universal_geography_bh_and_no_go_live_false_positive(self) -> None:
        perfil_bh = {
            "filtros_linkedin": {
                "localidades": [{"nome": "BH", "location": "Belo Horizonte, Minas Gerais, Brasil", "modelos": ["Presencial", "Híbrido"]}],
                "cidades_permitidas_presencial": ["Belo Horizonte", "Contagem"],
            }
        }
        spec_bh = rules.build_outside_geo_spec(perfil_bh)
        self.assertNotIn("mg", spec_bh["outside_uf_codes"])
        self.assertNotIn("minas gerais", spec_bh["outside_state_names"])
        self.assertIn("sp", spec_bh["outside_uf_codes"])
        self.assertIn("sao paulo", spec_bh["outside_cities"])

        # BH não deve ser bloqueado; Go-Live e 8am não devem disparar GO/AM
        self.assertFalse(rules.matches_outside_geo("analista de implantacao go-live 8am - belo horizonte, mg", spec_bh))
        self.assertTrue(rules.matches_outside_geo("analista de sistemas - campinas, sp", spec_bh))
        self.assertTrue(rules.matches_outside_geo("analista financeiro - curitiba / pr", spec_bh))

        # _evaluate_location usando outside_geo_spec para BH
        allowed, _, _ = cej._evaluate_location(
            "Centro, Belo Horizonte, MG",
            "on-site",
            allowed_cities=("belo horizonte",),
            allowed_neighborhoods=("centro",),
            outside_geo_spec=spec_bh,
        )
        self.assertTrue(allowed)

    def test_company_and_fingerprint_normalization(self) -> None:
        self.assertEqual(rules.normalize_company_name("Bimbo do Brasil Ltda."), "bimbo")
        self.assertEqual(rules.normalize_company_name("Bimbo Brasil S/A"), "bimbo")
        self.assertEqual(rules.normalize_company_name("Banco do Brasil S.A."), "banco do brasil")
        self.assertEqual(rules.normalize_company_name("NTT DATA Inc."), "ntt data")

        self.assertEqual(
            rules.job_fingerprint("Empresa Alfa", "Analista Administrativo(a) - BH / MG"),
            rules.job_fingerprint("Empresa Alfa Ltda.", "Analista Administrativo"),
        )
        self.assertEqual(
            rules.clean_job_title_for_display("Engenheiro de Dados - Belo Horizonte / MG | Empresa X"),
            "Engenheiro de Dados",
        )

    def test_active_seen_fingerprints_window_and_other_contract_and_neutral_score(self) -> None:
        today = dt.date(2026, 12, 1)
        vagas = {
            "1": {"Nome da Empresa": "Alfa", "Cargo": "Analista", "Status": "Não Aplicado (Externo)", "Data": "2026-10-01"},
            "2": {"Nome da Empresa": "Beta", "Cargo": "Analista", "Status": "Não Aplicado (Externo)", "Data": "2026-11-25"},
            "3": {"Nome da Empresa": "Gama", "Cargo": "Analista", "Status": "Rejeitado", "Data": "2026-01-01"},
        }
        fps = rules.active_seen_fingerprints(vagas, window_days=30, today=today, parse_date_fn=tracker.parse_date_any)
        self.assertNotIn("alfa::analista", fps)
        self.assertIn("beta::analista", fps)
        self.assertIn("gama::analista", fps)

        # Contrato não-PJ em filter_and_dedupe + score neutro
        perfil = json.loads(PERFIL_EXAMPLE_PATH.read_text(encoding="utf-8"))
        perfil["filtros_linkedin"]["tipos_contrato_excluidos"] = ["PJ", "Cooperado"]
        perfil["filtros_linkedin"]["palavras_penalidade_titulo"] = ["estagiario", "trainee"]
        raw = [
            {
                "job_id": "ext_coop",
                "fonte": "gupy_portal",
                "tipo_candidatura": "Externo (Gupy)",
                "frente": "Operações e Processos",
                "cargo": "Analista de Operações Pleno",
                "empresa": "Emp Coop",
                "localidade_modelo": "São Paulo, SP",
                "data_publicacao": "2026-12-01",
                "link_vaga": "https://emp.gupy.io/jobs/1",
                "descricao": "Regime cooperado com atuação em processos.",
                "_loc_allowed": True,
                "_loc_restrita": False,
            },
            {
                "job_id": "ext_ok",
                "fonte": "gupy_portal",
                "tipo_candidatura": "Externo (Gupy)",
                "frente": "Operações e Processos",
                "cargo": "Engenheiro de Operações Pleno",
                "empresa": "Emp CLT",
                "localidade_modelo": "São Paulo, SP",
                "data_publicacao": "2026-12-01",
                "link_vaga": "https://emp.gupy.io/jobs/2",
                "descricao": "Regime CLT, não é cooperado, melhoria contínua e processos.",
                "_loc_allowed": True,
                "_loc_restrita": False,
            },
        ]
        stats = {k: 0 for k in ("skipped_seen", "deduped_cross_source", "skipped_excluded", "skipped_seniority", "skipped_off_domain", "skipped_location", "skipped_pcd", "skipped_temporary", "skipped_salary", "skipped_pj", "skipped_contract", "skipped_weekend")}
        accepted = cej.filter_and_dedupe(raw, perfil, set(), set(), stats)
        self.assertEqual(stats["skipped_contract"], 1)
        self.assertEqual([j["job_id"] for j in accepted], ["ext_ok"])

        # Score neutro para profissões diferentes sem hardcode de analista/auxiliar
        s_eng = cej._compute_heuristic_score({"cargo": "Engenheiro de Processos", "descricao": "", "localidade_modelo": ""}, perfil)
        s_ana = cej._compute_heuristic_score({"cargo": "Analista de Processos", "descricao": "", "localidade_modelo": ""}, perfil)
        self.assertEqual(s_eng, s_ana)


class TestPythonJsFullParity(unittest.TestCase):
    def test_js_templates_syntax_and_full_parity(self) -> None:
        for tpl in (
            SCRIPTS_DIR / "js" / "collector.template.js",
            SCRIPTS_DIR / "js" / "easy_apply_finish.template.js",
        ):
            self.assertTrue(tpl.exists())
            subprocess.run(["node", "--check", str(tpl)], check=True)

        perfil = json.loads(PERFIL_EXAMPLE_PATH.read_text(encoding="utf-8"))
        outside_geo = rules.build_outside_geo_spec(perfil)

        helpers_m = re.search(
            r"const norm = .*?const isOutOfLocationCard = \(cardNorm, isRemoteSearch\) => \{.*?\n  \};",
            prepare_collector.JS_TEMPLATE,
            re.S,
        )
        self.assertIsNotNone(helpers_m)

        input_cfg = {
            "excludedTerms": perfil["filtros_linkedin"]["cargos_excluidos"],
            "excludedSeniorities": perfil["filtros_linkedin"]["excluir_senioridades"],
            "excludeTemporary": True,
            "excludeExclusivePcd": False,
            "offDomainTerms": perfil["filtros_linkedin"]["cargos_fora_dominio"],
            "profileRelevanceTerms": [],
            "allowedCities": perfil["filtros_linkedin"]["cidades_permitidas_presencial"],
            "allowedNeighborhoods": [],
            "avoidedNeighborhoods": ["Pinheiros"],
            "conditionalExclusions": perfil["filtros_linkedin"]["cargos_excluidos_condicionais"],
            "restrictedCities": [],
            "outsideGeo": outside_geo,
            "excludedContractTypes": ["PJ", "Cooperado"],
            "minSalary": 3200,
            "excludeWeekends": True,
        }

        fp_cases = [
            ("Bimbo do Brasil Ltda.", "Analista Administrativo(a) - BH / MG"),
            ("Banco do Brasil S/A", "Analista de Operações (Remoto)"),
            ("NTT DATA Inc.", "Engenheiro de Dados / São Paulo"),
        ]
        temp_cases = [
            ("Analista", "Contrato por prazo determinado de 6 meses."),
            ("Analista", "Vaga efetiva, não temporária, início imediato."),
        ]
        salary_cases = [
            ("Analista", "Benefícios: VR R$ 1.100"),
            ("Analista", "Salário R$ 2.500 + PLR R$ 5.000"),
            ("Analista", "Salário R$ 4.200 CLT"),
        ]
        loc_cases = [
            ("analista go-live 8am - sao paulo, sp", False),
            ("analista - belo horizonte, mg", False),
            ("analista - sao paulo, sp", True),
        ]

        script = (
            f"const INPUT = {json.dumps(input_cfg)};\n"
            + helpers_m.group(0)
            + """
const payload = JSON.parse(process.argv[1]);
const testOtherContract = (title, desc) => {
  const descNorm = norm(`${title} ${desc}`);
  for (const ct of otherExcludedContracts) {
    const rx = new RegExp(`(?:regime|contrato|vaga|modelo)[:\\\\s-]*${escapeRe(ct)}|(?<!\\\\w)${escapeRe(ct)}(?!\\\\w)`);
    const cm = rx.exec(descNorm);
    if (!cm) continue;
    const snip = descNorm.slice(Math.max(0, cm.index - 25), Math.min(descNorm.length, cm.index + cm[0].length + 25));
    if (new RegExp(`\\\\bnao\\\\s+(?:(?:e|sera|aceitamos|contratamos)\\\\s+)?(?:por\\\\s+|regime\\\\s+)?${escapeRe(ct)}\\\\b`).test(snip)) continue;
    return ct;
  }
  return '';
};
console.log(JSON.stringify({
  fps: payload.fpCases.map(([c, t]) => jobFingerprint(c, t)),
  temps: payload.tempCases.map(([t, d]) => isTemporaryJob(t, d)),
  sals: payload.salaryCases.map(([t, d]) => checkMinSalary(t, d, INPUT.minSalary)),
  locs: payload.locCases.map(([c, rem]) => isOutOfLocationCard(c, rem)),
  contracts: ['Regime cooperado', 'CLT, não cooperado'].map(d => testOtherContract('Analista', d)),
}));
"""
        )
        proc = subprocess.run(
            [
                "node",
                "-e",
                script,
                json.dumps(
                    {
                        "fpCases": fp_cases,
                        "tempCases": temp_cases,
                        "salaryCases": salary_cases,
                        "locCases": loc_cases,
                    }
                ),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        out = json.loads(proc.stdout)
        self.assertEqual(out["fps"], [rules.job_fingerprint(c, t) for c, t in fp_cases])
        self.assertEqual(out["temps"], [cej._is_temporary(t, d) for t, d in temp_cases])
        self.assertEqual(out["sals"], [cej._is_below_min_salary(t, d, 3200)[0] for t, d in salary_cases])
        self.assertEqual(out["locs"], [False, True, False])
        self.assertEqual(out["contracts"], ["cooperado", ""])

        # Bairro evitado no JS gera alerta_triagem + bairro_evitado_presencial (não hard-reject!)
        p_nb = dict(input_cfg)
        p_nb["searches"] = []
        p_nb["seenIds"] = []
        p_nb["seenFingerprints"] = []
        p_nb["maxParallelTabs"] = 1
        p_nb["directCandidates"] = [
            {"job_id": "555", "frente": "F1", "cv_pdf": "cv.pdf", "title_hint": "Analista", "card_text": "Pinheiros, São Paulo", "localidade_busca": "SP"},
        ]
        js_nb = prepare_collector.render_js_template(prepare_collector.JS_TEMPLATE, "__INPUT_JSON__", p_nb)
        harness = f"""
const fn = {js_nb};
function makeTab() {{
  let curUrl = 'https://www.linkedin.com/jobs/';
  return {{
    url: () => curUrl,
    goto: async (u) => {{ curUrl = u; }},
    waitForSelector: async () => {{}},
    waitForTimeout: async () => {{}},
    evaluate: async (fnEval) => {{
      if (fnEval.toString().includes('mainText')) {{
        return {{ h1: 'Analista de Operações', company: 'Emp Z', companyUrl: '', isEasyApply: true, alreadyApplied: false, closed: false, desc: 'Atuação em Pinheiros CLT', topText: 'São Paulo (Presencial)' }};
      }}
      return null;
    }},
    close: async () => {{}},
  }};
}}
fn({{ context: () => ({{ newPage: async () => makeTab() }}) }}).then(res => console.log(JSON.stringify(res.jobs[0])));
"""
        proc_nb = subprocess.run(["node", "-e", harness], capture_output=True, text=True, check=True)
        job_nb = json.loads(proc_nb.stdout)
        self.assertTrue(job_nb["bairro_evitado_presencial"])
        self.assertFalse(job_nb["cidade_restrita_presencial"])
        self.assertIn("bairro evitado", " ".join(job_nb["alerta_triagem"]).lower())


class TestCvI18n(unittest.TestCase):
    def test_generate_and_tailor_i18n(self) -> None:
        cfg_en = json.loads(CV_EXAMPLE_PATH.read_text(encoding="utf-8"))
        cfg_en["candidato"]["idioma_html"] = "en-US"
        cfg_en["resumo_template"]["abertura"] = "Data Analyst targeting {cargo} at {empresa}. "
        cfg_en["resumo_template"]["nota_setor_condicional"]["padrao"] = "Solid experience "
        cfg_en["resumo_template"]["fechamento"] = "Results-driven."

        md_en = generate_cvs.render_markdown(cfg_en, cfg_en["curriculos_mestres"][0], [])
        html_en = generate_cvs.render_html(cfg_en, "SUB", "SUM", "SK", [])
        self.assertIn("## PROFESSIONAL SUMMARY", md_en)
        self.assertIn("## SKILLS & TOOLS", md_en)
        self.assertIn("<h2>Professional Experience</h2>", html_en)
        summary_en = tailor_cvs.build_summary({"Cargo": "Data Analyst", "Nome da Empresa": "Acme"}, ["dados_bi"], cfg_en)
        self.assertIn("bringing ", summary_en)

        cfg_es = json.loads(json.dumps(cfg_en))
        cfg_es["candidato"]["idioma_html"] = "es-ES"
        md_es = generate_cvs.render_markdown(cfg_es, cfg_es["curriculos_mestres"][0], [])
        self.assertIn("## RESUMEN PROFESIONAL", md_es)
        summary_es = tailor_cvs.build_summary({"Cargo": "Analista", "Nome da Empresa": "Acme"}, ["dados_bi"], cfg_es)
        self.assertIn("reuniendo ", summary_es)


class TestProfilesAndCli(unittest.TestCase):
    def test_cli_profile_propagation_without_dual_import_and_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            prof_dir = Path(tmpdir) / "ana_profile"
            orig_env = dict(os.environ)
            try:
                cli.main(["--profile-dir", str(prof_dir), "setup"])
                self.assertNotIn("scripts.common", sys.modules)
                self.assertTrue((prof_dir / "config" / "perfil_busca.json").exists())
                self.assertEqual(common.PROFILE_DIR, prof_dir.resolve())
                self.assertEqual(tracker.HISTORICO_PATH, common.HISTORICO_PATH)

                # Testar override de perfil["arquivos"] e linkedin_auth.usar_env = False
                perfil = json.loads((prof_dir / "config" / "perfil_busca.json").read_text(encoding="utf-8"))
                perfil["arquivos"]["historico_json"] = "planilhas/custom_hist.json"
                perfil["linkedin_auth"]["usar_env"] = False
                perfil["linkedin_auth"]["email"] = "ana@exemplo.com"
                perfil["linkedin_auth"]["senha"] = "minha_senha_local"
                (prof_dir / "config" / "perfil_busca.json").write_text(json.dumps(perfil), encoding="utf-8")

                os.environ["LINKEDIN_EMAIL"] = "env@exemplo.com"
                os.environ["LINKEDIN_PASSWORD"] = "env_pass"
                self.assertEqual(common.get_linkedin_credentials(perfil), ("ana@exemplo.com", "minha_senha_local"))
                self.assertEqual(tracker._effective_historico_path(perfil), (prof_dir / "planilhas" / "custom_hist.json").resolve())

                out_buf = io.StringIO()
                with patch("sys.stdout", out_buf):
                    cli.main(["--profile-dir", str(prof_dir), "tracker", "stats"])
                stats = json.loads(out_buf.getvalue())
                self.assertEqual(stats["total"], 0)
            finally:
                os.environ.clear()
                os.environ.update(orig_env)
                common.configure_profile(None, None)


class TestSchemasAndDoctor(unittest.TestCase):
    def test_example_schemas_cross_refs_mcp_and_gh_auth(self) -> None:
        perfil = json.loads(PERFIL_EXAMPLE_PATH.read_text(encoding="utf-8"))
        cv_cfg = json.loads(CV_EXAMPLE_PATH.read_text(encoding="utf-8"))
        self.assertEqual(schemas.validate_schema(perfil, "perfil_busca.schema.json"), [])
        self.assertEqual(schemas.validate_schema(cv_cfg, "curriculo_base.schema.json"), [])

        # Erro de schema + frente órfã + termo obrigatório ausente + senha plaintext
        perfil_bad = json.loads(json.dumps(perfil))
        perfil_bad["frentes"].append({"nome": "Frente Orfa", "cv_pdf": "x.pdf"})
        perfil_bad["fontes_externas"]["gupy_portal"]["termos"].append({"termo": "x", "frente": "Inexistente"})
        perfil_bad["linkedin_auth"]["senha"] = "MinhaSenhaReal123"
        cv_bad = json.loads(json.dumps(cv_cfg))
        cv_bad["verificacao_pdf"]["termos_obrigatorios"].append("TOKEN_INEXISTENTE_XYZ")

        issues, warnings = schemas.validate_cross_references(perfil_bad, cv_bad)
        self.assertTrue(any("Frente Orfa" in i for i in issues))
        self.assertTrue(any("Inexistente" in i for i in issues))
        self.assertTrue(any("TOKEN_INEXISTENTE_XYZ" in w for w in warnings))
        self.assertTrue(any("texto plano" in w for w in warnings))

        # mcp_config.json divergente e gh auth status falhando em cmd_validate
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            mcp_file = tmp / "mcp_config.json"
            mcp_file.write_text(
                json.dumps({"mcpServers": {"playwright": {"command": "npx", "args": ["--output-dir", "/tmp/other"]}}}),
                encoding="utf-8",
            )
            out_buf = io.StringIO()
            with patch.object(setup_mod.common, "PERFIL_PATH", PERFIL_EXAMPLE_PATH), patch.object(
                setup_mod.common, "CURRICULO_BASE_PATH", CV_EXAMPLE_PATH
            ), patch.object(setup_mod, "_check_tool", return_value=True), patch.object(
                setup_mod.common, "find_chrome_bin", return_value="/usr/bin/chrome"
            ), patch.object(
                setup_mod.subprocess, "run", return_value=subprocess.CompletedProcess(["gh"], 1, "", "not logged in")
            ), patch("sys.stdout", out_buf):
                setup_mod.cmd_validate(as_json=True, mcp_config_path=mcp_file)
            rep = json.loads(out_buf.getvalue())
            self.assertEqual(rep["cli_auth"].get("gh"), "unauthenticated")
            self.assertTrue(any("--output-dir" in w for w in rep["warnings"]))
            self.assertTrue(any("--allow-unrestricted-file-access" in w for w in rep["warnings"]))


class TestPiiGuard(unittest.TestCase):
    def test_repo_is_clean_and_guard_catches_dynamic_fixtures(self) -> None:
        if (REPO_ROOT / ".git").exists():
            tracked = check_pii._tracked_files(REPO_ROOT)
        else:
            tracked = [
                p
                for base in ("scripts", "tests")
                for p in (REPO_ROOT / base).rglob("*")
                if p.is_file() and "__pycache__" not in p.parts
            ]
        self.assertEqual(check_pii.scan_files(tracked, root=REPO_ROOT), [])

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            bad_txt = tmp / "sample_leak.py"
            # Construção dinâmica para não acionar o check_pii no próprio arquivo de teste
            fake_email = "francisco.real" + "@" + "gmail.com"
            fake_path = "/" + "Users" + "/" + "francisco_real" + "/projeto"
            fake_tok = "ghp_" + ("AbCdEf1234567890" * 2)
            bad_txt.write_text(f"a = '{fake_email}'\nb = '{fake_path}'\nc = '{fake_tok}'\n", encoding="utf-8")

            env_file = tmp / ".env"
            env_file.write_text("X=1\n", encoding="utf-8")

            findings = check_pii.scan_files([bad_txt, env_file], root=tmp)
            rules_hit = {f["rule"] for f in findings}
            self.assertEqual(rules_hit, {"non_example_email", "local_user_path", "secret_token", "forbidden_personal_file"})


if __name__ == "__main__":
    unittest.main()
