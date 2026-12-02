#!/usr/bin/env python3
"""Testes de regressão do Lote 1 (Quick Wins) — 100% offline/mockados e sem PII."""

from __future__ import annotations

import datetime as dt
import io
import json
import subprocess
import sys
import tempfile
import types
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from collectors import apis  # noqa: E402
from collectors import gupy  # noqa: E402
from collectors import jobspy_sites  # noqa: E402
from collectors import liveness  # noqa: E402
import generate_cvs  # noqa: E402
import gsheets_sync  # noqa: E402
import prepare_collector  # noqa: E402
import rules  # noqa: E402
import schemas  # noqa: E402
import scoring  # noqa: E402
import send_report  # noqa: E402
import setup as setup_mod  # noqa: E402
import tailor_cvs  # noqa: E402


class TestCollectorsQuickWins(unittest.TestCase):
    def test_serpapi_location_resolution_and_dash_normalization(self) -> None:
        perfil = {
            "candidato": {"cidade": "Cidade Alpha – SP"},
            "filtros_linkedin": {
                "localidades": [
                    {"nome": "Remoto", "location": "Brasil", "modelos": ["Remoto"]},
                    {"nome": "Principal", "location": "Campinas, São Paulo, Brasil", "modelos": ["Presencial"]},
                ]
            },
        }
        loc = apis._resolve_serpapi_location({}, perfil)
        self.assertEqual(loc, "Campinas, State of Sao Paulo, Brazil")

        perfil_sem_loc = {"candidato": {"cidade": "Santo André – SP"}, "filtros_linkedin": {"localidades": []}}
        self.assertEqual(
            apis._resolve_serpapi_location({}, perfil_sem_loc),
            "Santo Andre, State of Sao Paulo, Brazil",
        )

        self.assertEqual(
            apis._normalize_serpapi_location("São Paulo, São Paulo, Brasil"),
            "Sao Paulo, State of Sao Paulo, Brazil",
        )
        self.assertEqual(
            apis._normalize_serpapi_location("Brasília, Distrito Federal, Brasil"),
            "Brasilia, Federal District, Brazil",
        )
        self.assertEqual(
            apis._normalize_serpapi_location("Belo Horizonte, Minas Gerais, Brasil"),
            "Belo Horizonte, State of Minas Gerais, Brazil",
        )
        self.assertEqual(
            apis._normalize_serpapi_location("Sao Paulo, State of Sao Paulo, Brazil"),
            "Sao Paulo, State of Sao Paulo, Brazil",
        )
        self.assertEqual(apis._normalize_serpapi_location("Brasil"), "Brazil")
        self.assertEqual(
            apis._normalize_serpapi_location("Austin, Texas, United States"),
            "Austin, Texas, United States",
        )

    def test_gupy_portal_pagination_404_treated_as_end_of_results(self) -> None:
        now_iso = dt.datetime.now(dt.timezone.utc).isoformat()
        p1_jobs = [
            {
                "id": 1000 + i,
                "name": f"Analista de Sistemas {i}",
                "type": "vacancy_type_effective",
                "publishedDate": now_iso,
                "city": "São Paulo",
                "state": "SP",
                "workplaceType": "remote",
                "jobUrl": f"https://empresaexemplo.gupy.io/job/{1000 + i}",
                "careerPageName": "Empresa Exemplo",
                "description": "Atendimento ERP",
            }
            for i in range(12)
        ]
        ssr_html = (
            '<html><script id="__NEXT_DATA__" type="application/json">'
            + json.dumps({"props": {"pageProps": {"initialJobList": {"data": p1_jobs}}}})
            + "</script></html>"
        )
        perfil = {
            "candidato": {"cidade": "São Paulo – SP"},
            "filtros_linkedin": {
                "localidades": [{"location": "Brasil", "modelos": ["Remoto"]}],
                "cidades_permitidas_presencial": ["São Paulo"],
                "estados_permitidos_presencial": ["SP"],
            },
            "fontes_externas": {
                "gupy_portal": {
                    "habilitado": True,
                    "estados": ["SP"],
                    "incluir_remoto": False,
                    "max_pages": 3,
                    "termos": [{"termo": "Analista de Sistemas", "frente": "Sistemas"}],
                }
            },
        }

        def fake_fetch_404(url: str, **_kwargs):
            if url.startswith("https://portal.gupy.io"):
                return ssr_html
            raise urllib.error.HTTPError(url, 404, "HTTP 404", {}, None)  # type: ignore[arg-type]

        stats_404: dict = {"connectors": {}}
        with patch.object(gupy.common, "_fetch_text", side_effect=fake_fetch_404):
            items = gupy.collect_gupy_portal(perfil, hours=48, stats=stats_404)
        self.assertEqual(len(items), 12)
        self.assertEqual(stats_404["connectors"]["gupy_portal"]["status"], "ok")
        self.assertEqual(stats_404["connectors"]["gupy_portal"]["errors"], [])

        def fake_fetch_500(url: str, **_kwargs):
            if url.startswith("https://portal.gupy.io"):
                return ssr_html
            raise urllib.error.HTTPError(url, 500, "HTTP 500", {}, None)  # type: ignore[arg-type]

        stats_500: dict = {"connectors": {}}
        with patch.object(gupy.common, "_fetch_text", side_effect=fake_fetch_500):
            items_500 = gupy.collect_gupy_portal(perfil, hours=48, stats=stats_500)
        self.assertEqual(len(items_500), 12)
        self.assertEqual(stats_500["connectors"]["gupy_portal"]["status"], "partial")
        self.assertEqual(len(stats_500["connectors"]["gupy_portal"]["errors"]), 1)

    def test_serpapi_empty_results_not_treated_as_error(self) -> None:
        perfil = {
            "candidato": {"cidade": "São Paulo – SP"},
            "filtros_linkedin": {"localidades": [{"location": "São Paulo, São Paulo, Brasil", "modelos": ["Presencial"]}]},
            "fontes_externas": {
                "serpapi_google_jobs": {
                    "habilitado": True,
                    "queries": [{"termo": "Analista ERP", "frente": "Sistemas"}],
                }
            },
        }
        stats_empty: dict = {"connectors": {}}
        empty_resp = json.dumps({"error": "Google hasn't returned any results for this query."})
        with patch.dict("os.environ", {"SERPAPI_API_KEY": "fake_key"}), patch.object(
            apis.common, "_fetch_text", return_value=empty_resp
        ):
            items = apis.collect_serpapi(perfil, hours=36, stats=stats_empty)
        self.assertEqual(items, [])
        self.assertEqual(stats_empty["connectors"]["serpapi"]["status"], "ok")
        self.assertEqual(stats_empty["connectors"]["serpapi"]["raw"], 0)
        self.assertEqual(stats_empty["connectors"]["serpapi"]["errors"], [])

        stats_err: dict = {"connectors": {}}
        real_err_resp = json.dumps({"error": "Invalid API key."})
        with patch.dict("os.environ", {"SERPAPI_API_KEY": "fake_key"}), patch.object(
            apis.common, "_fetch_text", return_value=real_err_resp
        ):
            apis.collect_serpapi(perfil, hours=36, stats=stats_err)
        self.assertEqual(stats_err["connectors"]["serpapi"]["status"], "error")
        self.assertEqual(len(stats_err["connectors"]["serpapi"]["errors"]), 1)
        self.assertIn("Invalid API key.", stats_err["connectors"]["serpapi"]["errors"][0])

    def test_jooble_filters_stale_job_age(self) -> None:
        perfil = {
            "candidato": {"cidade": "São Paulo, SP"},
            "filtros_linkedin": {"localidades": [{"location": "São Paulo, SP", "modelos": ["Presencial"]}]},
            "fontes_externas": {
                "jooble": {
                    "habilitado": True,
                    "queries": [{"termo": "Analista", "frente": "Operações"}],
                }
            },
        }
        payload = {
            "jobs": [
                {
                    "title": "Analista Antigo",
                    "company": "Empresa A",
                    "location": "São Paulo, SP",
                    "link": "https://br.jooble.org/desc/111?jobAge=35",
                    "updated": dt.datetime.now(dt.timezone.utc).isoformat(),
                    "snippet": "Vaga antiga",
                },
                {
                    "title": "Analista Recente",
                    "company": "Empresa B",
                    "location": "São Paulo, SP",
                    "link": "https://br.jooble.org/desc/222?jobAge=2",
                    "updated": dt.datetime.now(dt.timezone.utc).isoformat(),
                    "snippet": "Vaga recente",
                },
            ]
        }
        stats: dict = {"connectors": {}}
        with patch.dict("os.environ", {"JOOBLE_API_KEY": "fake_key"}), patch.object(
            apis.common, "_post_json", return_value=payload
        ):
            items = apis.collect_jooble(perfil, hours=48, stats=stats)
        self.assertEqual([i["cargo"] for i in items], ["Analista Recente"])

    def test_jobspy_circuit_breaker_stops_after_two_timeouts(self) -> None:
        perfil = {
            "candidato": {"cidade": "São Paulo, SP"},
            "filtros_linkedin": {"localidades": [{"location": "São Paulo, SP", "modelos": ["Presencial"]}]},
            "fontes_externas": {
                "jobspy": {
                    "habilitado": True,
                    "sites": ["glassdoor"],
                    "max_consecutive_timeouts": 2,
                    "queries": [
                        {"termo": "Q1", "frente": "F1"},
                        {"termo": "Q2", "frente": "F1"},
                        {"termo": "Q3", "frente": "F1"},
                        {"termo": "Q4", "frente": "F1"},
                    ],
                }
            },
        }
        calls: list[str] = []

        def fake_scrape(**kwargs):
            calls.append(kwargs["search_term"])
            raise TimeoutError("Connection timed out after 15000 milliseconds")

        fake_jobspy = types.ModuleType("jobspy")
        fake_jobspy.scrape_jobs = fake_scrape  # type: ignore[attr-defined]
        stats: dict = {"connectors": {}}
        with patch.dict(sys.modules, {"jobspy": fake_jobspy}), patch.object(jobspy_sites.time, "sleep"):
            jobspy_sites.collect_jobspy_site("glassdoor", perfil, 48, stats)

        self.assertEqual(calls, ["Q1", "Q2"])
        self.assertTrue(any("circuit_breaker" in e for e in stats["connectors"]["glassdoor"]["errors"]))

    def test_liveness_pandape_com_br_and_unverified_stale_filtering(self) -> None:
        with patch.object(liveness, "_fetch_capped", return_value="<html><body><h1>Analista</h1></body></html>"):
            st, reason = liveness.check_job_liveness("https://empresa.pandape.com.br/Detail/123")
        self.assertEqual((st, reason), ("active", "pandape_ok"))

        with patch.object(liveness, "_fetch_capped", return_value="<html><body>vaga encerrada</body></html>"):
            st2, reason2 = liveness.check_job_liveness("https://empresa.pandape.com.br/Detail/124")
        self.assertEqual((st2, reason2), ("closed", "pandape_closed"))

        jobs = [
            {
                "job_id": "stale_jooble",
                "fonte": "jooble",
                "link_vaga": "https://br.jooble.org/desc/1?jobAge=35",
                "data_publicacao": dt.date.today().isoformat(),
                "score_heuristico": 80,
                "alerta_triagem": [],
            },
            {
                "job_id": "fresh_unverified",
                "fonte": "jooble",
                "link_vaga": "https://br.jooble.org/desc/2?jobAge=1",
                "data_publicacao": dt.date.today().isoformat(),
                "score_heuristico": 80,
                "alerta_triagem": [],
            },
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "vagas.db"
            stats: dict = {}
            with patch.object(liveness, "check_job_liveness", return_value=("unverified", "http_403")):
                surviving = liveness.verify_jobs_liveness(jobs, stats, db_path=db_path, max_unverified_age_days=7)

        self.assertEqual(stats.get("skipped_unverified_stale"), 1)
        self.assertEqual([j["job_id"] for j in surviving], ["fresh_unverified"])
        self.assertEqual(surviving[0]["score_heuristico"], 70)
        self.assertTrue(any("não verificável" in a for a in surviving[0]["alerta_triagem"]))


class TestPdfCollectorAndEasyApplyQuickWins(unittest.TestCase):
    def test_verify_pdf_normalizes_multiline_whitespace(self) -> None:
        class FakePage:
            def extract_text(self) -> str:
                return "CANDIDATO MODELO\nSistema\nIntegrado Alpha"

        class FakeReader:
            def __init__(self, _p: str) -> None:
                self.pages = [FakePage()]

        cfg = {
            "candidato": {"nome_completo": "CANDIDATO MODELO"},
            "verificacao_pdf": {"termos_obrigatorios": ["Sistema Integrado Alpha"]},
        }
        with tempfile.TemporaryDirectory() as tmpdir, patch.object(generate_cvs, "PdfReader", FakeReader):
            pdf = Path(tmpdir) / "cv.pdf"
            pdf.write_bytes(b"%PDF-1.4")
            self.assertTrue(generate_cvs.verify_pdf(pdf, cfg))

    def test_build_experiences_protects_required_term_bullet(self) -> None:
        cfg = {
            "candidato": {"nome_completo": "CANDIDATO", "linha_contato": "Cidade"},
            "verificacao_pdf": {"termos_obrigatorios": ["METRICA_999"]},
            "formacao": [],
            "idiomas_cursos": [],
            "skills_padrao": ["Excel"],
            "experiencias": [
                {
                    "empresa": "Empresa X",
                    "periodo": "2024",
                    "cargo_padrao": "Analista",
                    "max_bullets": 2,
                    "bullets": [
                        {"texto": "Bullet A", "tags": ["t1"], "frentes": ["Op"], "prioridade": 1},
                        {"texto": "Bullet B", "tags": ["t1"], "frentes": ["Op"], "prioridade": 2},
                        {"texto": "Entrega com METRICA_999 comprovada", "tags": [], "frentes": [], "prioridade": 3},
                    ],
                }
            ],
        }
        exps = tailor_cvs.build_experiences({"Frente": "Op"}, ["t1"], cfg)
        bullets = exps[0]["bullets"]
        self.assertEqual(len(bullets), 2)
        self.assertTrue(any("METRICA_999" in b for b in bullets))

    def test_collector_js_trims_footer_and_raises_cap_to_4500(self) -> None:
        self.assertIn(".slice(0, 4500)", prepare_collector.JS_TEMPLATE)
        self.assertIn("Ative um alerta para vagas semelhantes", prepare_collector.JS_TEMPLATE)

    def test_easy_apply_finish_ignores_upload_success_toast(self) -> None:
        fn_src = prepare_collector.FINISH_JS_TEMPLATE
        self.assertIn("IGNORABLE_INFO_RE", fn_src)
        js_probe = """
        const raw = ['Upload do currículo concluído', 'Resume uploaded', 'Campo obrigatório ausente'];
        const IGNORABLE_INFO_RE = /upload do curr[ií]culo conclu[ií]do|curr[ií]culo enviado|curr[ií]culo carregado|resume uploaded|upload complete|application submitted|candidatura enviada/i;
        const filtered = raw.map(e => (e || '').trim()).filter(e => Boolean(e) && !IGNORABLE_INFO_RE.test(e));
        console.log(JSON.stringify(filtered));
        """
        res = subprocess.run(["node", "-e", js_probe], capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(res.stdout), ["Campo obrigatório ausente"])


class TestFeedbackSyncReportAndDoctorQuickWins(unittest.TestCase):
    def test_feedback_loop_ignores_reasons_aggregators_and_frente_keywords(self) -> None:
        self.assertIn("jobbol", rules.GENERIC_COMPANIES)
        perfil = {
            "candidato": {"nome": "Teste", "email": "teste@exemplo.com"},
            "filtros_linkedin": {"localidades": [{"location": "São Paulo, SP", "modelos": ["Presencial"]}]},
            "frentes": [{"nome": "Suprimentos", "cv_pdf": "cv.pdf", "palavras_chave": ["compras", "contratos"]}],
            "feedback_loop": {
                "ignorar_motivos": ["Catho"],
                "agregadores_ignorar_empresa": ["Consultoria Gama"],
            },
        }
        self.assertEqual(schemas.validate_schema(perfil, "perfil_busca.schema.json"), [])
        feedback = {
            "rejeicoes": [
                {"empresa": "Construtora Alfa", "motivo_rejeicao": "Catho"},
                {"empresa": "Consultoria Gama", "motivo_rejeicao": "Falta compras"},
                {"empresa": "Jobbol", "motivo_rejeicao": "Falta compras"},
                {"empresa": "Empresa Real Beta", "motivo_rejeicao": "Exige python"},
                {"empresa": "Empresa Real Beta 2", "motivo_rejeicao": "Exige python"},
            ]
        }
        fb_rules = scoring.extract_feedback_rules(feedback, perfil=perfil)
        self.assertNotIn("construtora alfa", fb_rules.rejected_companies)
        self.assertNotIn("consultoria gama", fb_rules.rejected_companies)
        self.assertNotIn("jobbol", fb_rules.rejected_companies)
        self.assertIn("empresa real beta", fb_rules.rejected_companies)
        self.assertNotIn("compras", fb_rules.penalty_keywords)
        self.assertIn("python", fb_rules.penalty_keywords)

    def test_gsheets_sync_aborts_on_read_all_failure_and_resolves_duplicate_tabs(self) -> None:
        info_payload = {
            "sheets": [
                {"properties": {"sheetId": idx, "title": t, "gridProperties": {"rowCount": 100, "columnCount": 19}}, "conditionalFormats": []}
                for idx, t in enumerate([gsheets_sync.TAB_PENDENTES, gsheets_sync.TAB_HISTORICO, gsheets_sync.TAB_REJEITADAS, gsheets_sync.TAB_LEGENDA])
            ]
        }

        def failing_read(_args: list[str], _acc: str):
            if _args[:2] == ["readonly", "info"]:
                return info_payload
            raise RuntimeError("transient network error")

        with patch.object(gsheets_sync, "_run_gsheets", side_effect=failing_read), patch.object(
            gsheets_sync.tracker, "load_historico", return_value={"vagas": {}}
        ):
            with self.assertRaises(RuntimeError):
                gsheets_sync.push_all("sheet123", "", {"google_sheets": {}})

        # Duplicata entre Pendentes (cópia antiga) e Histórico (terminal) não deve reverter nem apagar observação manual
        raw_dup = (
            "--- Pendentes e Novas ---\n"
            + json.dumps([
                gsheets_sync.SHEET_COLUMNS,
                [False, False, "01-12-2026", "Op", "Emp Z", "Analista", "SP", "80", "Externo", "Não Aplicado (Externo)", "", "", "", "https://ex.com/1", "", "Obs manual", "", "LinkedIn", "job_1"],
            ])
            + "\n--- Histórico (Aplicadas) ---\n"
            + json.dumps([
                gsheets_sync.SHEET_COLUMNS,
                [True, False, "01-12-2026", "Op", "Emp Z", "Analista", "SP", "80", "Externo", "Aplicado", "", "", "", "https://ex.com/1", "", "", "", "LinkedIn", "job_1"],
            ])
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            fb_path = Path(tmpdir) / "fb.json"
            hist_data = {
                "vagas": {
                    "job_1": {
                        "Nome da Empresa": "Emp Z",
                        "Cargo": "Analista",
                        "Link da Vaga": "https://ex.com/1",
                        "Status": "Aplicado",
                        "Concluído": True,
                        "Rejeitado": False,
                        "Observações": "",
                        "Motivo da Rejeição": "",
                    }
                }
            }
            with patch.object(gsheets_sync, "_run_gsheets", return_value=raw_dup), patch.object(
                gsheets_sync.tracker, "load_historico", return_value=hist_data
            ), patch.object(gsheets_sync.tracker, "save_historico"), patch.object(
                gsheets_sync.tracker, "export_tables"
            ), patch.object(gsheets_sync.common, "FEEDBACK_PATH", fb_path):
                res = gsheets_sync.pull_updates("sheet123", "", no_export=True)
            self.assertEqual(res["reverted_status"], 0)
            self.assertEqual(hist_data["vagas"]["job_1"]["Status"], "Aplicado")
            self.assertEqual(hist_data["vagas"]["job_1"]["Observações"], "Obs manual")

    def test_send_report_proactive_alerts(self) -> None:
        today = dt.date(2026, 12, 2)
        all_jobs = [
            {"Status": "Não Aplicado (Externo)", "Data": "2026-11-24"},
            {"Status": "Aplicado", "Data": "2026-11-20"},
        ]
        recent_runs = [
            {"metrics": {"connectors": {"serpapi": {"status": "partial", "raw": 0, "errors": ["HTTP 400"]}}}},
            {"metrics": {"connectors": {"serpapi": {"status": "ok", "raw": 0, "errors": []}}}},
            {"metrics": {"connectors": {"serpapi": {"status": "ok", "raw": 0, "errors": []}}}},
        ]
        alerts = send_report.build_proactive_alerts(all_jobs, recent_runs, today=today)
        self.assertTrue(any("Fila pendente envelhecida" in a for a in alerts))
        self.assertTrue(any("Erros na última coleta" in a for a in alerts))
        self.assertTrue(any("Conectores zerados" in a for a in alerts))

        md = send_report.build_markdown([], "02/12/2026", "Candidato", proactive_alerts=alerts)
        self.assertIn("### Alertas Proativos", md)

    def test_setup_doctor_checks_gh_active_account_and_google_clis_and_skill_flags(self) -> None:
        skill_path = REPO_ROOT / "skill" / "SKILL.template.md"
        if skill_path.exists():
            skill_txt = skill_path.read_text(encoding="utf-8")
            self.assertIn("--no-export --score", skill_txt)
            self.assertIn("--workers 3 --no-export", skill_txt)

        gh_out = (
            "github.com\n"
            "  ✓ Logged in to github.com account UserExpected (keyring)\n"
            "  - Active account: false\n"
            "  ✓ Logged in to github.com account UserWrong (keyring)\n"
            "  - Active account: true\n"
        )
        self.assertEqual(setup_mod._parse_gh_active_account(gh_out), "UserWrong")

        perfil = {
            "candidato": {"nome": "Candidato", "email": "candidato@exemplo.com"},
            "filtros_linkedin": {"localidades": [{"location": "São Paulo, SP", "modelos": ["Presencial"]}]},
            "frentes": [{"nome": "F1", "cv_pdf": "c.pdf"}],
            "github": {"habilitado": True, "usuario": "UserExpected", "repo": "UserExpected/cvs"},
            "google_sheets": {"habilitado": True, "conta_google": "candidato@exemplo.com"},
            "notificacao_email": {"habilitado": True, "remetente": "candidato@exemplo.com"},
        }
        tools = {"gh": True, "gsheets": True, "gmail": True}

        def fake_run(cmd, **_kwargs):
            if cmd[:2] == ["gh", "auth"]:
                return subprocess.CompletedProcess(cmd, 0, gh_out, "")
            if cmd[0] == "gsheets":
                return subprocess.CompletedProcess(cmd, 0, '{"authenticated": false}', "")
            if cmd[0] == "gmail":
                return subprocess.CompletedProcess(cmd, 0, '{"authenticated": true}', "")
            return subprocess.CompletedProcess(cmd, 1, "", "")

        with patch.object(setup_mod.subprocess, "run", side_effect=fake_run):
            auth = setup_mod._check_cli_auth(perfil, tools)
        self.assertEqual(auth["gh"], "wrong_account:UserWrong")
        self.assertEqual(auth["gsheets"], "unauthenticated")
        self.assertEqual(auth["gmail"], "authenticated")

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            p_path = tmp / "perfil.json"
            c_path = tmp / "cv.json"
            p_path.write_text(json.dumps(perfil), encoding="utf-8")
            c_path.write_text((REPO_ROOT / "config" / "curriculo_base.example.json").read_text(encoding="utf-8"), encoding="utf-8")
            mcp_file = tmp / "mcp.json"
            mcp_file.write_text("{}", encoding="utf-8")
            buf = io.StringIO()
            with patch.object(setup_mod.common, "PERFIL_PATH", p_path), patch.object(
                setup_mod.common, "CURRICULO_BASE_PATH", c_path
            ), patch.object(setup_mod, "_check_tool", return_value=True), patch.object(
                setup_mod.common, "find_chrome_bin", return_value="/usr/bin/chrome"
            ), patch.object(setup_mod.subprocess, "run", side_effect=fake_run), patch("sys.stdout", buf):
                setup_mod.cmd_validate(as_json=True, mcp_config_path=mcp_file)
            rep = json.loads(buf.getvalue())
            self.assertTrue(any("gh auth switch --user UserExpected" in w for w in rep["warnings"]))
            self.assertTrue(any("Google Sheets CLI" in w for w in rep["warnings"]))
