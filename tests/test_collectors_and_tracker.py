#!/usr/bin/env python3
"""Suíte de testes unitários autocontida para tracker, coletor multi-fontes, tailor_cvs e send_report (sem rede)."""

from __future__ import annotations

import datetime as dt
import io
import json
import re
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import collect_external_jobs as cej  # noqa: E402
from collectors import common as cej_common  # noqa: E402
import gsheets_sync  # noqa: E402
import prepare_collector  # noqa: E402
import send_report  # noqa: E402
import tailor_cvs  # noqa: E402
import tracker  # noqa: E402

PERFIL_EXAMPLE_PATH = REPO_ROOT / "config" / "perfil_busca.example.json"


class TestTracker(unittest.TestCase):
    def setUp(self) -> None:
        self.safe_re = re.compile(r"^[a-zA-Z0-9_-]+$")

    def test_extract_job_id_portals(self) -> None:
        cases = [
            ("https://www.linkedin.com/jobs/view/4491397086/", "4491397086"),
            ("https://www.linkedin.com/jobs/search/?currentJobId=4481599277", "4481599277"),
            ("https://empresaalfa.gupy.io/jobs/12804676", "gupy_12804676"),
            (
                "https://empresabeta.gupy.io/job/eyJqb2JJZCI6MTI5NjE4NTIsInNvdXJjZSI6Imd1cHlfcG9ydGFsIn0=?jobBoardSource=gupy_portal",
                "gupy_12961852",
            ),
            ("https://br.indeed.com/viewjob?jk=448f973a1a318018", "indeed_448f973a1a318018"),
            ("https://www.glassdoor.com.br/job-listing/j?jl=1010338164504", "glassdoor_1010338164504"),
            ("https://empresagama.pandape.infojobs.com.br/Detail/3966531", "pandape_3966531"),
            ("https://empresadelta.solides.jobs/vacancies/960171?origem=portal", "solides_960171"),
            ("https://empresadelta.vagas.solides.com.br/vaga/950578", "solides_950578"),
        ]
        for url, expected in cases:
            got = tracker.extract_job_id(url)
            self.assertEqual(got, expected)
            self.assertRegex(got, self.safe_re)

        u1 = tracker.extract_job_id("https://www.infojobs.com.br/vaga/123?utm_source=google")
        u2 = tracker.extract_job_id("https://www.infojobs.com.br/vaga/123?utm_source=bing")
        self.assertEqual(u1, u2)
        self.assertTrue(u1.startswith("ext_"))
        self.assertRegex(u1, self.safe_re)

    def test_job_fingerprint_equivalence_and_confidential(self) -> None:
        fp1 = tracker.job_fingerprint("Horizonte Participações S/A", "Analista de Operações Pleno - SP")
        fp2 = tracker.job_fingerprint("Horizonte", "Analista de Operações Pleno")
        self.assertEqual(fp1, "horizonte::analista de operacoes pleno")
        self.assertEqual(fp1, fp2)

        for conf in ("Empresa Confidencial", "CONFIDENCIAL", "Não informado", "Sigilosa", ""):
            self.assertEqual(tracker.job_fingerprint(conf, "Assistente Administrativo"), "")

    def test_normalize_company_name(self) -> None:
        self.assertEqual(tracker.normalize_company_name("Horizonte Holding S/A"), "horizonte")
        self.assertEqual(tracker.normalize_company_name("Alfa Serviços Ltda."), "alfa servicos")
        self.assertEqual(tracker.normalize_company_name("Grupo Omega S.A."), "grupo omega")

    def test_python_js_fingerprint_parity(self) -> None:
        cases = [
            ("Horizonte Participações S/A", "Analista de Operações Pleno - SP"),
            ("Alfa Holding Ltda.", "Analista de Dados (Remoto)"),
            ("Empresa Confidencial", "Analista de Projetos"),
            ("Beta Digital", "Especialista BI / São Paulo"),
        ]
        js_fn_match = re.search(
            r"const GENERIC_COMPANIES = .*?const jobFingerprint = \(company, title\) => \{.*?\n  \};",
            prepare_collector.JS_TEMPLATE,
            re.S,
        )
        self.assertIsNotNone(js_fn_match)
        script = (
            "const norm = (s) => (s || '').normalize('NFD').replace(/[\\u0300-\\u036f]/g, '').toLowerCase().trim();\n"
            + js_fn_match.group(0)
            + "\nconst cases = JSON.parse(process.argv[1]);\n"
            + "console.log(JSON.stringify(cases.map(([c, t]) => jobFingerprint(c, t))));\n"
        )
        proc = subprocess.run(
            ["node", "-e", script, json.dumps(cases)],
            capture_output=True,
            text=True,
            check=True,
        )
        js_fps = json.loads(proc.stdout)
        py_fps = [tracker.job_fingerprint(c, t) for c, t in cases]
        self.assertEqual(js_fps, py_fps)

    def test_cmd_upsert_cross_portal_dedupe(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            hist_path = tmp / "historico_vagas.json"
            csv_path = tmp / "vagas_linkedin.csv"
            xlsx_path = tmp / "vagas_linkedin.xlsx"
            today_str = dt.date.today().isoformat()

            payload = [
                {
                    "Nome da Empresa": "Horizonte S/A",
                    "Cargo": "Analista de Dados Pleno",
                    "Data": today_str,
                    "Status": "Não Aplicado (Externo)",
                    "Link da Vaga": "https://horizonte.gupy.io/jobs/111222",
                },
                {
                    "Nome da Empresa": "Horizonte Participações Ltda.",
                    "Cargo": "Analista de Dados Pleno - SP",
                    "Data": today_str,
                    "Status": "Não Aplicado (Externo)",
                    "Link da Vaga": "https://br.indeed.com/viewjob?jk=abc123def",
                },
            ]
            out_buf = io.StringIO()
            with patch.object(tracker, "PLANILHAS_DIR", tmp), patch.object(
                tracker, "HISTORICO_PATH", hist_path
            ), patch.object(tracker, "CSV_PATH", csv_path), patch.object(
                tracker, "XLSX_PATH", xlsx_path
            ), patch.object(
                tracker, "export_tables", return_value=None
            ), patch("sys.stdout", out_buf):
                tracker.cmd_upsert(json.dumps(payload))

            summary = json.loads(out_buf.getvalue())
            self.assertEqual(summary["added"], 1)
            self.assertEqual(summary["skipped_duplicates"], 1)
            self.assertEqual(summary["total"], 1)

    def test_infer_origem_columns_and_sheets_wrap(self) -> None:
        self.assertEqual(tracker.infer_origem("Easy Apply", "https://www.linkedin.com/jobs/view/1/"), "LinkedIn")
        self.assertEqual(tracker.infer_origem("Externo", "https://www.linkedin.com/jobs/view/2/"), "LinkedIn")
        self.assertEqual(tracker.infer_origem("Externo (Gupy)", "https://empresa.gupy.io/jobs/123"), "Gupy")
        self.assertEqual(tracker.infer_origem("Externo (Pandapé)", "https://empresa.pandape.infojobs.com.br/Detail/1"), "Pandapé")
        self.assertEqual(tracker.infer_origem("Externo (Sólides)", "https://empresa.solides.jobs/vacancies/1"), "Sólides")
        self.assertEqual(tracker.infer_origem("Externo (vagas.com.br)", "https://www.vagas.com.br/vagas/v123"), "Vagas.com")
        self.assertEqual(tracker.infer_origem("Externo (Catho)", "https://www.catho.com.br/vagas/x/1/"), "Catho")
        self.assertEqual(tracker.infer_origem("Externo (Indeed)", "https://br.indeed.com/viewjob?jk=abc"), "Indeed")
        self.assertEqual(tracker.infer_origem("Externo (Glassdoor)", "https://www.glassdoor.com.br/job-listing/j?jl=1"), "Glassdoor")
        self.assertEqual(tracker.infer_origem("Externo (carreiras.empresa.com.br)", "https://carreiras.empresa.com.br/vaga/1"), "carreiras.empresa.com.br")
        self.assertEqual(tracker.infer_origem("", "https://carreiras.empresa.com.br/vaga/1"), "Site da Empresa")

        self.assertEqual(len(tracker.COLUMNS), 19)
        self.assertEqual(tracker.COLUMNS[-2:], ["Origem", "Estágio"])
        self.assertEqual(len(tracker.COLUMN_WIDTHS), 19)
        self.assertEqual(len(gsheets_sync.SHEET_COLUMNS), 20)
        self.assertEqual(gsheets_sync.SHEET_COLUMNS[:18], tracker.COLUMNS[:18])
        self.assertEqual(gsheets_sync.SHEET_COLUMNS[-2:], ["Job ID", "Estágio"])
        self.assertEqual(len(gsheets_sync.COL_WIDTHS_PX), 20)

        perfil = json.loads(PERFIL_EXAMPLE_PATH.read_text(encoding="utf-8"))
        _, row = tracker.normalize_row(
            {
                "Nome da Empresa": "Empresa Teste",
                "Cargo": "Analista de Operações",
                "Status": "Não Aplicado (Externo)",
                "Tipo de Candidatura": "Externo (portal.exemplo.com.br)",
                "Link da Vaga": "https://portal.exemplo.com.br/vaga/1",
            }
        )
        grid = gsheets_sync._build_sheet_rows([row], perfil)
        data_cells = grid[1]["values"]
        col_idx = {name: i for i, name in enumerate(tracker.COLUMNS)}
        self.assertEqual(data_cells[col_idx["Tipo de Candidatura"]]["userEnteredFormat"]["wrapStrategy"], "WRAP")
        self.assertEqual(data_cells[col_idx["Origem"]]["userEnteredFormat"]["wrapStrategy"], "WRAP")
        self.assertEqual(data_cells[col_idx["Link da Vaga"]]["userEnteredFormat"]["wrapStrategy"], "CLIP")
        self.assertEqual(data_cells[col_idx["Link do Site da Empresa"]]["userEnteredFormat"]["wrapStrategy"], "CLIP")


class TestLocationAndFilters(unittest.TestCase):
    def setUp(self) -> None:
        self.perfil = json.loads(PERFIL_EXAMPLE_PATH.read_text(encoding="utf-8"))
        self.allowed_cities = cej._get_allowed_cities(self.perfil)

    def test_evaluate_location_accepts_configured_and_remote(self) -> None:
        accepted_cases = [
            ("São Paulo, São Paulo", "hybrid", False, "São Paulo", "São Paulo"),
            ("Guarulhos, SP, Brazil", "", False, "", ""),
            ("Osasco, SP, Brazil", "", False, "", ""),
            ("Santo André, SP, Brazil", "", False, "", ""),
            ("São Caetano do Sul, SP, Brazil", "", False, "", ""),
            ("Belo Horizonte, MG", "remote", True, "Belo Horizonte", "Minas Gerais"),
            ("Brazil", "", True, "", ""),
        ]
        for loc, wt, is_rem, city, state in accepted_cases:
            allowed, restrita, _ = cej._evaluate_location(
                loc,
                wt,
                is_remote_flag=is_rem,
                city=city,
                state=state,
                allowed_cities=self.allowed_cities,
            )
            self.assertTrue(allowed, f"Deveria aceitar: {loc} (wt={wt}, rem={is_rem})")
            self.assertFalse(restrita)

    def test_evaluate_location_rejects_outside_and_restricted(self) -> None:
        rejected_non_restricted = [
            ("Sorocaba, São Paulo", "on-site", False, "Sorocaba", "São Paulo"),
            ("Piracicaba, São Paulo", "on-site", False, "Piracicaba", "São Paulo"),
            ("Campinas, São Paulo", "on-site", False, "Campinas", "São Paulo"),
            ("Brazil", "", False, "", ""),
            ("Centro, Belo Horizonte, MG", "", False, "", ""),
        ]
        for loc, wt, is_rem, city, state in rejected_non_restricted:
            allowed, restrita, _ = cej._evaluate_location(
                loc,
                wt,
                is_remote_flag=is_rem,
                city=city,
                state=state,
                allowed_cities=self.allowed_cities,
            )
            self.assertFalse(allowed, f"Deveria rejeitar: {loc}")
            self.assertFalse(restrita)

        restricted = ("barueri", "alphaville")
        for loc in ("Barueri, SP", "Alphaville, SP"):
            allowed, restrita, _ = cej._evaluate_location(
                loc,
                "on-site",
                False,
                allowed_cities=self.allowed_cities,
                restricted_regions=restricted,
            )
            self.assertFalse(allowed)
            self.assertTrue(restrita, f"Deveria marcar restrita: {loc}")

        # Remoto em região restrita continua permitido
        allowed_rem, restrita_rem, _ = cej._evaluate_location(
            "Barueri, SP",
            "remote",
            True,
            allowed_cities=self.allowed_cities,
            restricted_regions=restricted,
        )
        self.assertTrue(allowed_rem)
        self.assertFalse(restrita_rem)

        # Sem cidades permitidas configuradas, aceita qualquer cidade não restrita
        allowed_any, _, _ = cej._evaluate_location("Curitiba, PR", "on-site", False, allowed_cities=())
        self.assertTrue(allowed_any)

    def test_seniority_and_domain_filters(self) -> None:
        for title in (
            "Analista de Implantação SR",
            "Analista de Operações Sênior",
            "Coordenador de Projetos",
            "Gerente Administrativo",
            "Estágio em Dados",
            "Aprendiz Administrativo",
        ):
            self.assertTrue(cej._is_excluded_seniority(title, self.perfil), title)

        for title in (
            "Analista de Processos Pleno",
            "Analista de Dados",
            "Assistente Administrativo",
            "Analista de Operações JR",
        ):
            self.assertFalse(cej._is_excluded_seniority(title, self.perfil), title)

        perfil_domain = json.loads(json.dumps(self.perfil))
        perfil_domain["filtros_linkedin"]["cargos_fora_dominio"] = ["desenvolvedor", "vendedor"]
        self.assertTrue(cej._is_off_domain_title("Analista Desenvolvedor(a) SR", perfil_domain))
        self.assertTrue(cej._is_off_domain_title("Vendedor Interno", perfil_domain))
        self.assertTrue(cej._is_off_domain_title("Recrutamento Interno - Analista de Processos", perfil_domain))
        self.assertFalse(cej._is_off_domain_title("Analista de Dados Pleno", perfil_domain))

        perfil_domain["filtros_linkedin"]["termos_fora_de_escopo"] = ["devops", "sac"]
        self.assertTrue(cej._is_off_domain_title("Especialista DevOps", perfil_domain))
        self.assertTrue(cej._is_off_domain_title("Atendente de SAC", perfil_domain))

        perfil_domain["filtros_linkedin"]["termos_relevancia_titulo"] = ["operacoes", "dados", "bi", "administrativ"]
        self.assertTrue(cej._is_profile_relevant_title("Analista de BI Pleno", perfil_domain))
        self.assertTrue(cej._is_profile_relevant_title("Analista Administrativo Pleno", perfil_domain))
        self.assertFalse(cej._is_profile_relevant_title("Analista Contábil", perfil_domain))
        self.assertFalse(cej._is_profile_relevant_title("Analista Imobiliário", perfil_domain))

        self.assertTrue(cej._is_exclusive_pcd("Analista Administrativo (Vaga Exclusiva para Pessoas com Deficiência)"))

    def test_salary_pcd_temporary_pj_and_weekend(self) -> None:
        self.assertEqual(cej._is_below_min_salary("Auxiliar", "Salário R$ 2.100,00 CLT", 3200), (True, 2100))
        self.assertEqual(cej._is_below_min_salary("Analista", "Salário R$ 4.500,00 CLT", 3200), (False, 4500))
        self.assertEqual(cej._is_below_min_salary("Analista", "Vale refeição R$ 900 e salário R$ 4.000", 3200), (False, 4000))
        self.assertEqual(cej._is_below_min_salary("Analista", "A combinar", 3200), (False, None))

        self.assertTrue(cej._is_exclusive_pcd("Analista Administrativo (Exclusiva PCD)"))
        self.assertTrue(cej._is_exclusive_pcd("Analista de Dados - Vaga afirmativa pessoas com deficiência"))
        self.assertFalse(cej._is_exclusive_pcd("Analista de Dados Pleno (Todas as pessoas são bem-vindas)"))

        self.assertTrue(cej._is_temporary("Assistente Temporário", ""))
        self.assertTrue(cej._is_temporary("Analista", "", job_type="vacancy_type_temporary"))
        self.assertFalse(cej._is_temporary("Analista CLT", "Vaga efetiva, não temporária."))

        is_pj1, _ = cej._detect_pj("Analista", "Contratação PJ ou Autônomo")
        is_pj2, _ = cej._detect_pj("Analista", "Remuneração 100% comissionado")
        is_pj3, _ = cej._detect_pj("Analista", "Regime CLT, não é PJ.")
        self.assertTrue(is_pj1)
        self.assertTrue(is_pj2)
        self.assertFalse(is_pj3)

        wk1, _ = cej._detect_weekend("Atendente", "Escala 6x1 com atuação aos sábados")
        wk2, _ = cej._detect_weekend("Analista", "Segunda a sexta, folga aos sábados e domingos")
        self.assertTrue(wk1)
        self.assertFalse(wk2)

    def test_infer_frente_title_first(self) -> None:
        self.assertEqual(
            cej._infer_frente(
                "Analista de Operações e Backoffice",
                "Experiência desejável com análise de dados e indicadores.",
                self.perfil,
            ),
            "Operações e Processos",
        )
        self.assertEqual(
            cej._infer_frente(
                "Analista de BI",
                "Atuação em rotinas administrativas.",
                self.perfil,
            ),
            "Análise e Dados",
        )
        self.assertEqual(
            cej._infer_frente(
                "Analista de Implantação",
                "Acompanhamento de cronograma e projetos.",
                self.perfil,
            ),
            "Gestão de Projetos",
        )


class TestPandapeDateAndDedupe(unittest.TestCase):
    def setUp(self) -> None:
        self.perfil = json.loads(PERFIL_EXAMPLE_PATH.read_text(encoding="utf-8"))

    def test_parse_pandape_date(self) -> None:
        ref = dt.date(2026, 4, 15)
        self.assertEqual(cej._parse_pandape_date("Hoje", today=ref), "2026-04-15")
        self.assertEqual(cej._parse_pandape_date("Ontem", today=ref), "2026-04-14")
        self.assertEqual(cej._parse_pandape_date("Há 3 dias", today=ref), "2026-04-12")
        self.assertEqual(cej._parse_pandape_date("10 abr", today=ref), "2026-04-10")
        self.assertEqual(cej._parse_pandape_date("20 dez", today=dt.date(2026, 1, 5)), "2025-12-20")

    def test_filter_and_dedupe_priority_and_feedback_alerts(self) -> None:
        raw = [
            {
                "job_id": "indeed_xyz",
                "fonte": "indeed",
                "tipo_candidatura": "Externo (Indeed)",
                "frente": "Análise e Dados",
                "cargo": "Analista de Dados Pleno",
                "empresa": "Empresa Alfa Ltda.",
                "localidade_modelo": "São Paulo, SP",
                "data_publicacao": "2026-04-15",
                "link_vaga": "https://br.indeed.com/viewjob?jk=xyz",
                "descricao": "Atuação com Power BI, SQL e construção de dashboards para tomada de decisão.",
                "_loc_allowed": True,
                "_loc_restrita": False,
            },
            {
                "job_id": "gupy_123456",
                "fonte": "gupy_empresas",
                "tipo_candidatura": "Externo (Gupy)",
                "frente": "Análise e Dados",
                "cargo": "Analista de Dados Pleno - SP",
                "empresa": "Empresa Alfa S/A",
                "localidade_modelo": "São Paulo, SP (Híbrido)",
                "data_publicacao": "2026-04-15",
                "link_vaga": "https://empresaalfa.gupy.io/jobs/123456",
                "descricao": "Atuação com Power BI, SQL, indicadores e modelagem de dados.",
                "_loc_allowed": True,
                "_loc_restrita": False,
            },
            {
                "job_id": "solides_999",
                "fonte": "solides_portal",
                "tipo_candidatura": "Externo (Sólides)",
                "frente": "Operações e Processos",
                "cargo": "Analista de Operações",
                "empresa": "Beta Logística",
                "localidade_modelo": "São Paulo, SP",
                "data_publicacao": "2026-04-15",
                "link_vaga": "https://beta.vagas.solides.com.br/vaga/999",
                "descricao": "",
                "_loc_allowed": True,
                "_loc_restrita": False,
            },
        ]
        stats = {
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
        feedback = {
            "rejeicoes": [
                {"empresa": "Beta Logística", "cargo": "Auxiliar Administrativo", "motivo_rejeicao": "salário baixo"}
            ]
        }
        accepted = cej.filter_and_dedupe(raw, self.perfil, set(), set(), stats, feedback=feedback)
        self.assertEqual(len(accepted), 2)
        self.assertEqual(stats["deduped_cross_source"], 1)
        by_id = {j["job_id"]: j for j in accepted}
        self.assertIn("gupy_123456", by_id)
        self.assertNotIn("indeed_xyz", by_id)
        self.assertGreater(by_id["gupy_123456"]["score_heuristico"], by_id["solides_999"]["score_heuristico"])
        alertas = " | ".join(by_id["solides_999"]["alerta_triagem"])
        self.assertIn("Sem descrição coletada", alertas)
        self.assertIn("Empresa já rejeitada anteriormente", alertas)

    def test_collect_solides_portal_no_false_remote(self) -> None:
        perfil_sol = json.loads(json.dumps(self.perfil))
        perfil_sol["fontes_externas"]["solides_portal"] = {
            "habilitado": True,
            "localidades": ["São Paulo - SP"],
            "incluir_remoto": True,
            "termos": [{"termo": "Analista de Operações", "frente": "Operações e Processos"}],
        }
        today_str = dt.date.today().isoformat()
        fake_payload = {
            "data": {
                "data": [
                    {
                        "id": 1001,
                        "slug": "emp1",
                        "title": "Analista de Operações Pleno",
                        "companyName": "Empresa RJ",
                        "createdAt": today_str,
                        "homeOffice": False,
                        "city": {"name": "Rio de Janeiro"},
                        "state": {"name": "Rio de Janeiro", "code": "RJ"},
                        "description": "Atuação 100% presencial no Rio de Janeiro.",
                    },
                    {
                        "id": 1002,
                        "slug": "emp2",
                        "title": "Analista de Operações Pleno (Remoto)",
                        "companyName": "Empresa Remota",
                        "createdAt": today_str,
                        "homeOffice": True,
                        "city": {"name": "Belo Horizonte"},
                        "state": {"name": "Minas Gerais", "code": "MG"},
                        "description": "Trabalho remoto.",
                    },
                ]
            }
        }
        stats: dict = {"connectors": {}, "skipped_seen": 0, "deduped_cross_source": 0, "skipped_excluded": 0, "skipped_seniority": 0, "skipped_off_domain": 0, "skipped_location": 0, "skipped_pcd": 0, "skipped_temporary": 0, "skipped_salary": 0, "skipped_pj": 0, "skipped_weekend": 0}
        with patch.object(cej_common, "_fetch_text", return_value=json.dumps(fake_payload)):
            raw = cej.collect_solides_portal(perfil_sol, hours=24, stats=stats)
        filtered = cej.filter_and_dedupe(raw, perfil_sol, set(), set(), stats)
        ids = {j["job_id"] for j in filtered}
        self.assertNotIn("solides_1001", ids)
        self.assertIn("solides_1002", ids)


class TestLivenessTailorAndReport(unittest.TestCase):
    def test_liveness_checks(self) -> None:
        gupy_inactive_html = '<html><script id="__NEXT_DATA__" type="application/json">{"props":{"pageProps":{}}}</script></html>'
        with patch.object(cej_common, "_fetch_text", return_value=gupy_inactive_html):
            st, reason = cej.check_job_liveness("https://empresa.gupy.io/jobs/999")
        self.assertEqual((st, reason), ("closed", "gupy_inactive_or_missing_job"))

        gupy_ok_html = '<html><script id="__NEXT_DATA__" type="application/json">{"props":{"pageProps":{"job":{"status":"published"}}}}</script></html>'
        with patch.object(cej_common, "_fetch_text", return_value=gupy_ok_html):
            st, reason = cej.check_job_liveness("https://empresa.gupy.io/jobs/1000")
        self.assertEqual((st, reason), ("active", "gupy_ok"))

        with patch.object(
            cej_common,
            "_fetch_text",
            side_effect=urllib.error.HTTPError("https://x", 404, "Not Found", {}, None),
        ):
            st, _ = cej.check_job_liveness("https://br.indeed.com/viewjob?jk=abc")
        self.assertEqual(st, "closed")

        with patch.object(
            cej_common,
            "_fetch_text",
            side_effect=urllib.error.HTTPError("https://x", 403, "Forbidden", {}, None),
        ):
            st, _ = cej.check_job_liveness("https://br.indeed.com/viewjob?jk=abc")
        self.assertEqual(st, "unverified")

    def test_clean_cargo_title_and_report(self) -> None:
        self.assertEqual(tailor_cvs._clean_cargo_title("Analista de Operações Pleno | Empresa X"), "Analista de Operações Pleno")
        self.assertEqual(tailor_cvs._clean_cargo_title("Analista de Dados (Remoto)"), "Analista de Dados")
        self.assertEqual(tailor_cvs._clean_cargo_title("Analista de Projetos - São Paulo / SP"), "Analista de Projetos")

        md = send_report.build_markdown(
            [
                {"Status": "Aplicado", "Tipo de Candidatura": "Easy Apply", "Nome da Empresa": "A", "Cargo": "C1"},
                {"Status": "Não Aplicado (Externo)", "Tipo de Candidatura": "Externo (Gupy)", "Nome da Empresa": "B", "Cargo": "C2"},
                {"Status": "Não Aplicado (Externo)", "Tipo de Candidatura": "Externo (Sólides)", "Nome da Empresa": "C", "Cargo": "C3"},
            ],
            "30/11/2026",
            greeting_name="Maria",
            sheet_url="https://docs.google.com/spreadsheets/d/EXEMPLO/edit",
        )
        self.assertIn("LinkedIn e portais externos", md)
        self.assertIn("Olá Maria,", md)
        self.assertIn("**Por origem:**", md)
        self.assertIn("Externo (Gupy): 1", md)
        self.assertIn("Externo (Sólides): 1", md)

        md_orig = send_report.build_markdown(
            [
                {"Status": "Aplicado", "Tipo de Candidatura": "Easy Apply", "Origem": "LinkedIn", "Nome da Empresa": "A", "Cargo": "C1"},
                {"Status": "Não Aplicado (Externo)", "Tipo de Candidatura": "Externo (gupy.io)", "Origem": "Gupy", "Nome da Empresa": "B", "Cargo": "C2"},
                {"Status": "Não Aplicado (Externo)", "Tipo de Candidatura": "Externo (vagas.com.br)", "Origem": "Vagas.com", "Nome da Empresa": "C", "Cargo": "C3"},
            ],
            "01/12/2026",
            greeting_name="Maria",
            sheet_url="https://docs.google.com/spreadsheets/d/EXEMPLO/edit",
        )
        self.assertIn("LinkedIn: 1", md_orig)
        self.assertIn("Gupy: 1", md_orig)
        self.assertIn("Vagas.com: 1", md_orig)

        for marker in ("isOffDomainTitle", "isRelevantTitle", "isOutOfLocationCard", "origem: 'LinkedIn'"):
            self.assertIn(marker, prepare_collector.JS_TEMPLATE)

    def test_cmd_upsert_score_preserves_triage_and_supports_force_rescore(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            hist_path = tmp / "historico_vagas.json"
            db_path = tmp / "vagas.db"
            csv_path = tmp / "vagas_linkedin.csv"
            xlsx_path = tmp / "vagas_linkedin.xlsx"
            today_str = dt.date.today().isoformat()

            perfil_stub = {
                "filtros_linkedin": {"nivel": "Pleno", "janela_dedup_dias": 30},
                "frentes": [
                    {
                        "nome": "Suprimentos",
                        "palavras_chave": ["suprimentos", "compras", "contratos"],
                    }
                ],
            }
            cv_stub = {
                "skills_padrao": ["ERP Sienge", "Compras"],
                "tags_personalizacao": {
                    "suprimentos": {
                        "subtitulo": "COMPRAS E COTAÇÕES",
                        "keywords": ["compras", "cotacao"],
                    }
                },
            }

            with patch.object(tracker, "PLANILHAS_DIR", tmp), patch.object(
                tracker, "HISTORICO_PATH", hist_path
            ), patch.object(tracker, "DB_PATH", db_path), patch.object(
                tracker, "CSV_PATH", csv_path
            ), patch.object(tracker, "XLSX_PATH", xlsx_path), patch.object(
                tracker.common, "load_perfil", return_value=perfil_stub
            ), patch.object(
                tracker, "_load_optional_cv_and_feedback", return_value=(cv_stub, tracker.scoring.FeedbackRules())
            ):
                # 1. Vaga com score e [Score ...] pré-calculados pelo triage deve preservar ambos mesmo com resumo curto
                payload_precomputed = [
                    {
                        "job_id": "9001001",
                        "Data": today_str,
                        "Frente": "Suprimentos",
                        "Nome da Empresa": "Construtora Horizonte",
                        "Cargo": "Analista de Suprimentos e Contratos",
                        "Localidade / Modelo": "São Paulo, SP (Presencial)",
                        "Compatibilidade": 95,
                        "Descrição Resumida": "Resumo curto para planilha.",
                        "Link da Vaga": "https://www.linkedin.com/jobs/view/9001001/",
                        "Status": "Não Aplicado (Externo)",
                        "Observações": "Nota prévia | [Score 95% | Match: ERP, SUPORTE, COMPRAS]",
                    },
                    # 2. Vaga sem Compatibilidade explícita mas com [Score XX% ...] nas observações extrai 88 sem duplicar
                    {
                        "job_id": "9001002",
                        "Data": today_str,
                        "Frente": "Suprimentos",
                        "Nome da Empresa": "Grupo Atlântico",
                        "Cargo": "Comprador Pleno",
                        "Localidade / Modelo": "São Paulo, SP (Presencial)",
                        "Descrição Resumida": "Resumo curto.",
                        "Link da Vaga": "https://www.linkedin.com/jobs/view/9001002/",
                        "Status": "Não Aplicado (Externo)",
                        "Observações": "[Score 88% | Match: COMPRAS E COTAÇÕES]",
                    },
                    # 3. Vaga sem score pré-calculado calcula via scoring.score_job usando Descrição completa quando fornecida
                    {
                        "job_id": "9001003",
                        "Data": today_str,
                        "Frente": "Suprimentos",
                        "Nome da Empresa": "Vértice Serviços",
                        "Cargo": "Analista de Compras Pleno",
                        "Localidade / Modelo": "São Paulo, SP (Híbrido)",
                        "Descrição Resumida": "Resumo curto.",
                        "Descrição": "Atuação com compras, cotações, gestão de contratos, fornecedores e suprimentos em ambiente corporativo utilizando ERP Sienge e planilhas gerenciais.",
                        "Link da Vaga": "https://www.linkedin.com/jobs/view/9001003/",
                        "Status": "Não Aplicado (Externo)",
                        "Observações": "",
                    },
                ]
                with patch("sys.stdout", io.StringIO()):
                    tracker.cmd_upsert(json.dumps(payload_precomputed), no_export=True, auto_score=True)

                saved = tracker.load_historico(db_path=db_path, legacy_json_path=hist_path)["vagas"]
                self.assertEqual(saved["9001001"]["Compatibilidade (%)"], 95)
                self.assertEqual(
                    saved["9001001"]["Observações"],
                    "Nota prévia | [Score 95% | Match: ERP, SUPORTE, COMPRAS]",
                )
                self.assertEqual(saved["9001001"]["Observações"].count("[Score "), 1)

                self.assertEqual(saved["9001002"]["Compatibilidade (%)"], 88)
                self.assertEqual(saved["9001002"]["Observações"], "[Score 88% | Match: COMPRAS E COTAÇÕES]")

                score_calc = saved["9001003"]["Compatibilidade (%)"]
                self.assertIsInstance(score_calc, int)
                self.assertGreaterEqual(score_calc, 70)
                self.assertEqual(saved["9001003"]["Observações"].count("[Score "), 1)

                # 4. --force-rescore via CLI recalcula e substitui [Score ...] sem duplicar
                payload_rescore = [
                    {
                        "job_id": "9001001",
                        "Data": today_str,
                        "Frente": "Suprimentos",
                        "Nome da Empresa": "Construtora Horizonte",
                        "Cargo": "Analista de Suprimentos e Contratos",
                        "Localidade / Modelo": "São Paulo, SP (Presencial)",
                        "Compatibilidade": 95,
                        "Descrição Resumida": "Resumo curto para planilha.",
                        "Link da Vaga": "https://www.linkedin.com/jobs/view/9001001/",
                        "Status": "Aplicado",
                        "Observações": "Nota prévia | [Score 95% | Match: ERP, SUPORTE, COMPRAS]",
                    }
                ]
                rescore_file = tmp / "rescore.json"
                rescore_file.write_text(json.dumps(payload_rescore, ensure_ascii=False), encoding="utf-8")
                with patch.object(
                    sys,
                    "argv",
                    ["tracker.py", "upsert", "--json", str(rescore_file), "--no-export", "--score", "--force-rescore"],
                ), patch("sys.stdout", io.StringIO()):
                    tracker.main()

                rescored = tracker.load_historico(db_path=db_path, legacy_json_path=hist_path)["vagas"]["9001001"]
                self.assertNotEqual(rescored["Compatibilidade (%)"], 95)
                self.assertIn("Nota prévia |", rescored["Observações"])
                self.assertEqual(rescored["Observações"].count("[Score "), 1)
                self.assertIn(f"[Score {rescored['Compatibilidade (%)']}%", rescored["Observações"])


if __name__ == "__main__":
    unittest.main()
