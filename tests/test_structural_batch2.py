#!/usr/bin/env python3
"""Testes de integração e regressão do Lote 2 (melhorias estruturais) — 100% offline e sem PII."""

from __future__ import annotations

import datetime as dt
import io
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import check_pii  # noqa: E402
import cli  # noqa: E402
import collect_external_jobs as cej  # noqa: E402
from collectors import jobspy_sites  # noqa: E402
from collectors import liveness  # noqa: E402
import common  # noqa: E402
import generate_cvs  # noqa: E402
import gsheets_sync  # noqa: E402
import prepare_collector  # noqa: E402
import rules  # noqa: E402
import scoring  # noqa: E402
import send_report  # noqa: E402
import storage  # noqa: E402
import tracker  # noqa: E402
import triage  # noqa: E402

PERFIL_EXAMPLE_PATH = REPO_ROOT / "config" / "perfil_busca.example.json"
CV_EXAMPLE_PATH = REPO_ROOT / "config" / "curriculo_base.example.json"


class TestScoringAndTriageBatch2(unittest.TestCase):
    def setUp(self) -> None:
        self.perfil = json.loads(PERFIL_EXAMPLE_PATH.read_text(encoding="utf-8"))
        self.cv_cfg = json.loads(CV_EXAMPLE_PATH.read_text(encoding="utf-8"))

    def test_scoring_recalibration_hard_gaps_and_no_cross_frente_inflation(self) -> None:
        # 1) Vaga com título aderente e vários hard-gaps obrigatórios precisa cair < 70%
        vaga_gaps = {
            "Cargo": "Analista de Operações Pleno",
            "Nome da Empresa": "Empresa Beta",
            "Localidade / Modelo": "São Paulo, SP (Híbrido)",
            "Descrição Resumida": (
                "Atuação em operações, processos e backoffice administrativo. "
                "Requisitos obrigatórios: SAP, Python, Kubernetes, Docker e Inglês fluente."
            ),
        }
        bd_gaps = scoring.score_job(vaga_gaps, self.perfil, cv_cfg=self.cv_cfg)
        self.assertGreaterEqual(len(bd_gaps.missing_skills), 3)
        self.assertLess(bd_gaps.score, 70)
        self.assertTrue(any(p.startswith("gaps_obrigatorios(-") for p in bd_gaps.penalties))

        # 2) Vaga aderente na frente correta pontua alto sem inflar com keywords de outra frente
        vaga_clean = {
            "Cargo": "Analista de Operações e Processos Pleno",
            "Nome da Empresa": "Empresa Alfa",
            "Localidade / Modelo": "São Paulo, SP (Remoto)",
            "Descrição Resumida": (
                "Atuação em mapeamento de processos, SLA, qualidade, backoffice e automação "
                "com indicadores operacionais e Excel avançado para melhoria contínua."
            ),
        }
        vaga_stuffed = dict(vaga_clean)
        vaga_stuffed["Descrição Resumida"] = (
            vaga_clean["Descrição Resumida"]
            + " Conhecimento extra em python, sql, power bi, bi, implantacao, onboarding, erp."
        )
        bd_clean = scoring.score_job(vaga_clean, self.perfil, cv_cfg=self.cv_cfg)
        self.assertGreaterEqual(bd_clean.score, 75)

        # Mesmo título e apenas keywords extras de outras frentes: frente única impede salto artificial de keyword de frente
        vaga_other_frentes = {
            "Cargo": "Analista Administrativo",
            "Nome da Empresa": "Empresa Gama",
            "Localidade / Modelo": "São Paulo, SP (Presencial)",
            "Descrição Resumida": "Operações, processos, backoffice, dados, bi, sql, python, implantacao, onboarding, erp.",
        }
        vaga_single_frente = {
            "Cargo": "Analista Administrativo",
            "Nome da Empresa": "Empresa Gama",
            "Localidade / Modelo": "São Paulo, SP (Presencial)",
            "Descrição Resumida": "Operações, processos e backoffice.",
        }
        s_multi = scoring.score_job(vaga_other_frentes, self.perfil, cv_cfg=None).score
        s_single = scoring.score_job(vaga_single_frente, self.perfil, cv_cfg=None).score
        # Máximo ganho de descrição da única frente selecionada tem teto de +8 (não acumula 10 hits cross-frente)
        self.assertLessEqual(s_multi - s_single, 8)

    def test_resumee_triage_end_to_end_cli_with_globs_dedupe_and_sqlite(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            pw_dir = tmp / ".playwright-mcp"
            pw_dir.mkdir(parents=True, exist_ok=True)
            cfg_dir = tmp / "config"
            cfg_dir.mkdir(parents=True, exist_ok=True)
            p_clean = json.loads(json.dumps(self.perfil))
            p_clean.pop("arquivos", None)
            (cfg_dir / "perfil_busca.json").write_text(json.dumps(p_clean, ensure_ascii=False), encoding="utf-8")
            (cfg_dir / "curriculo_base.json").write_text(json.dumps(self.cv_cfg, ensure_ascii=False), encoding="utf-8")
            db_path = tmp / "planilhas" / "vagas.db"

            # Banco já tem 1 vaga vista recentemente
            storage.save_all_jobs(
                {
                    "vagas": {
                        "99900011": {
                            "job_id": "99900011",
                            "Nome da Empresa": "Banco Exemplo",
                            "Cargo": "Analista de Operações",
                            "Status": "Não Aplicado (Externo)",
                            "Data": dt.date.today().isoformat(),
                            "Link da Vaga": "https://www.linkedin.com/jobs/view/99900011/",
                        }
                    }
                },
                db_path,
            )

            # Lote LinkedIn 1 (via glob): inclui vaga duplicada do banco, Easy Apply + externa Greenhouse
            lote1 = {
                "jobs": [
                    {
                        "job_id": "99900011",
                        "empresa": "Banco Exemplo",
                        "cargo": "Analista de Operações",
                        "tipo_candidatura": "Easy Apply",
                        "link_vaga": "https://www.linkedin.com/jobs/view/99900011/",
                        "localidade_modelo": "São Paulo, SP (Híbrido)",
                        "descricao": "Atuação com processos e backoffice.",
                    },
                    {
                        "job_id": "88800022",
                        "empresa": "Horizonte Corporativo Ltda",
                        "cargo": "Analista de Operações e Processos Pleno",
                        "tipo_candidatura": "Easy Apply",
                        "link_vaga": "https://www.linkedin.com/jobs/view/88800022/",
                        "localidade_modelo": "São Paulo, SP (Remoto)",
                        "descricao": (
                            "Mapeamento de processos operacionais, gestão de backoffice, qualidade, controle de SLA, "
                            "melhoria contínua e indicadores de desempenho com Excel avançado."
                        ),
                    },
                    {
                        "job_id": "77700033",
                        "empresa": "Nuvem Tech",
                        "cargo": "Analista de Processos Pleno",
                        "tipo_candidatura": "Externa",
                        "link_vaga": "https://boards.greenhouse.io/nuvemtech/jobs/12345",
                        "localidade_modelo": "São Paulo, SP (Híbrido)",
                        "descricao": (
                            "Mapeamento de processos operacionais, controle de SLA, documentação de fluxos "
                            "de trabalho e apoio administrativo para áreas internas com rotina estruturada."
                        ),
                    },
                ],
                "discoveredCompanySites": {"Nuvem Tech": "https://nuvemtech.example.com"},
            }
            (pw_dir / "lote_1.json").write_text(json.dumps(lote1, ensure_ascii=False), encoding="utf-8")

            # Externas: duplicata cross-portal da Horizonte (no Indeed) + vaga com 4 hard-gaps para testar --min-score
            ext_payload = {
                "jobs": [
                    {
                        "job_id": "indeed_horizonte_1",
                        "fonte": "indeed",
                        "empresa": "Horizonte Group",
                        "cargo": "Analista de Operações e Processos Pleno - SP",
                        "tipo_candidatura": "Externo (Indeed)",
                        "link_vaga": "https://br.indeed.com/viewjob?jk=horizonte1",
                        "site_empresa": "https://horizonte.example.com",
                        "localidade_modelo": "São Paulo, SP (Híbrido)",
                        "descricao": "Mapeamento de processos e qualidade.",
                    },
                    {
                        "job_id": "inhire_gap_4",
                        "fonte": "external",
                        "empresa": "Alfa Sistemas Inteligentes",
                        "cargo": "Analista de Processos",
                        "tipo_candidatura": "Externo (alfa.inhire.app)",
                        "link_vaga": "https://alfa.inhire.app/vagas/55",
                        "localidade_modelo": "São Paulo, SP (Presencial)",
                        "descricao": "Obrigatório SAP, Python, Kubernetes, Docker e Inglês fluente.",
                    },
                ]
            }
            ext_path = pw_dir / "external_jobs.json"
            ext_path.write_text(json.dumps(ext_payload, ensure_ascii=False), encoding="utf-8")
            out_path = pw_dir / "triage_queue.json"

            out_buf = io.StringIO()
            try:
                with patch.object(
                    triage.tracker, "_load_optional_cv_and_feedback", return_value=(self.cv_cfg, scoring.FeedbackRules())
                ), patch("sys.stdout", out_buf):
                    cli.main([
                        "--profile-dir",
                        str(tmp),
                        "triage",
                        "--linkedin",
                        str(pw_dir / "lote_*.json"),
                        "--external",
                        str(ext_path),
                        "--out",
                        str(out_path),
                        "--min-score",
                        "70",
                    ])
            finally:
                os.environ.pop("RESUMEE_PROFILE_DIR", None)
                os.environ.pop("RESUMEE_PROFILE", None)
                common.configure_profile()

            stdout_res = json.loads(out_buf.getvalue())
            self.assertEqual(stdout_res["stats"]["skipped_seen"], 1)
            self.assertEqual(stdout_res["stats"]["deduped_cross_portal"], 1)
            self.assertEqual(stdout_res["stats"]["below_min_score"], 1)
            self.assertEqual(stdout_res["stats"]["output_count"], 2)

            queue = json.loads(out_path.read_text(encoding="utf-8"))
            jobs = queue["jobs"]
            self.assertEqual([j["job_id"] for j in jobs], ["88800022", "77700033"])
            # Easy Apply venceu a duplicata cross-portal do Indeed e herdou site_empresa
            self.assertEqual(jobs[0]["site_empresa"], "https://horizonte.example.com")
            self.assertEqual(jobs[0]["status"], "Pendente - Ação Manual")
            # Externa + Greenhouse normalizados corretamente
            self.assertEqual(jobs[1]["tipo_candidatura"], "Externo (Greenhouse)")
            self.assertEqual(jobs[1]["origem"], "Greenhouse")
            self.assertEqual(jobs[1]["status"], "Não Aplicado (Externo)")
            self.assertIn("[Score ", jobs[0]["observacoes"])


class TestCompanyAtsParityAndMetricsV2(unittest.TestCase):
    def setUp(self) -> None:
        self.perfil = json.loads(PERFIL_EXAMPLE_PATH.read_text(encoding="utf-8"))

    def test_company_normalization_python_js_parity_and_ats_recognition(self) -> None:
        companies = [
            ("Horizonte Group Ltd.", "horizonte"),
            ("Empresa Beta Corporativo S/A", "empresa beta"),
            ("Nexa Sistemas Inteligentes Ltda.", "nexa"),
            ("Seguradora Alfa Insurance Company", "seguradora alfa"),
            ("Vanguard International Corp.", "vanguard"),
            ("Bimbo do Brasil Ltda.", "bimbo"),
            ("Banco do Brasil S.A.", "banco do brasil"),
            ("Grupo Omega S.A.", "grupo omega"),
            ("GI Group", "gi group"),
        ]
        for raw, expected in companies:
            self.assertEqual(rules.normalize_company_name(raw), expected, raw)

        # Paridade estrita Python × JS para normalizeCompanyName + jobFingerprint
        js_fn_match = re.search(
            r"const GENERIC_COMPANIES = .*?const jobFingerprint = \(company, title\) => \{.*?\n  \};",
            prepare_collector.JS_TEMPLATE,
            re.S,
        )
        self.assertIsNotNone(js_fn_match)
        assert js_fn_match is not None
        cases = [(raw, "Analista de Processos Pleno - SP") for raw, _ in companies]
        script = (
            "const norm = (s) => (s || '').normalize('NFD').replace(/[\\u0300-\\u036f]/g, '').toLowerCase().trim();\n"
            + js_fn_match.group(0)
            + "\nconst payload = JSON.parse(process.argv[1]);\n"
            + "console.log(JSON.stringify({names: payload.map(([c]) => normalizeCompanyName(c)), fps: payload.map(([c, t]) => jobFingerprint(c, t))}));\n"
        )
        proc = subprocess.run(["node", "-e", script, json.dumps(cases)], capture_output=True, text=True, check=True)
        js_out = json.loads(proc.stdout)
        self.assertEqual(js_out["names"], [rules.normalize_company_name(c) for c, _ in cases])
        self.assertEqual(js_out["fps"], [rules.job_fingerprint(c, t) for c, t in cases])

        # Reconhecimento de ATS comuns + normalização Externa -> Externo
        ats_cases = [
            ("https://boards.greenhouse.io/empresa/jobs/1", "Greenhouse"),
            ("https://jobs.lever.co/empresa/abc", "Lever"),
            ("https://app.quickin.io/empresa/jobs/10", "Quickin"),
            ("https://empresa.inhire.app/vagas/99", "InHire"),
            ("https://empresa.avature.net/careers/JobDetail/1", "Avature"),
            ("https://empresa.wd5.myworkdayjobs.com/pt-BR/Carreiras/job/1", "Workday"),
            ("https://empresa.rhgestor.com.br/vagas/1", "RHGestor"),
            ("https://empresa.empregare.com/pt-br/vaga-1", "Empregare"),
            ("https://www.jobbol.com.br/vaga/1", "Jobbol"),
        ]
        for url, ats_name in ats_cases:
            self.assertEqual(tracker.infer_origem("Externo", url), ats_name)
            self.assertEqual(rules.normalize_tipo_candidatura("Externa", url), f"Externo ({ats_name})")

        self.assertEqual(rules.normalize_tipo_candidatura("Externa"), "Externo")
        self.assertEqual(tracker.infer_origem("Externo (carreiras.exemplo.com.br)", "https://carreiras.exemplo.com.br/v1"), "carreiras.exemplo.com.br")

    def test_metrics_v2_weekly_series_connectors_health_and_dynamic_chart_layout(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            db_path = tmp / "vagas.db"
            perfil_tmp = json.loads(json.dumps(self.perfil))
            perfil_tmp.setdefault("arquivos", {})["db_sqlite"] = str(db_path)

            # Simula 2 execuções do coletor no SQLite para popular connectors_health
            rid = storage.start_run("collect_external", db_path)
            storage.finish_run(
                rid,
                "ok",
                {
                    "connectors": {
                        "gupy_portal": {"status": "ok", "raw": 14, "duration_ms": 1200},
                        "indeed": {"status": "partial", "raw": 22, "duration_ms": 4800},
                    }
                },
                db_path,
            )

            # 10 origens + 10 motivos de rejeição + 4 semanas diferentes para forçar redimensionamento dinâmico
            origins = ["LinkedIn", "Gupy", "Pandapé", "Sólides", "Indeed", "Glassdoor", "Greenhouse", "InHire", "Lever", "Catho"]
            vagas: dict[str, dict] = {}
            base_dates = ["2026-11-02", "2026-11-09", "2026-11-16", "2026-11-23"]
            for i in range(10):
                d_str = base_dates[i % len(base_dates)]
                vagas[f"v_{i}"] = {
                    "Data": d_str,
                    "Status": "Rejeitado" if i < 10 else "Aplicado",
                    "Origem": origins[i],
                    "Frente": "Sistemas" if i % 2 == 0 else "Operações",
                    "Compatibilidade (%)": "80",
                    "Motivo da Rejeição": f"Motivo específico {i}",
                }
            vagas["v_app"] = {
                "Data": "2026-11-24",
                "Status": "Aplicado",
                "Origem": "LinkedIn",
                "Frente": "Sistemas",
                "Compatibilidade (%)": "92",
            }
            data = {"vagas": vagas}
            runs = storage.get_latest_runs(db_path, limit=10)
            metrics = tracker.compute_metrics(data, runs=runs)
            self.assertEqual([w["inicio"] for w in metrics["por_semana"]], base_dates)
            self.assertIn("gupy_portal", metrics["connectors_health"])

            sheet_info = {
                "properties": {"sheetId": 77, "title": gsheets_sync.TAB_METRICAS, "gridProperties": {"rowCount": 80, "columnCount": 16}},
                "charts": [{"chartId": 901}],
            }
            reqs = gsheets_sync._build_metrics_dashboard_requests(77, sheet_info, data, perfil_tmp)
            charts = [r["addChart"]["chart"] for r in reqs if "addChart" in r]
            self.assertEqual(len(charts), 5)
            titles = [c["spec"]["title"] for c in charts]
            self.assertEqual(
                titles,
                ["Distribuição de Status", "Distribuição por Frente", "Funil por Origem", "Top Motivos de Rejeição", "Evolução Semanal"],
            )

            # Verifica não sobreposição vertical por coluna dos gráficos ancorados dinamicamente
            by_col: dict[int, list[tuple[int, int]]] = {}
            max_chart_bottom = 0
            for ch in charts:
                ov = ch["position"]["overlayPosition"]
                r0 = ov["anchorCell"]["rowIndex"]
                col = ov["anchorCell"]["columnIndex"]
                h_rows = math.ceil(ov["heightPixels"] / 24)
                max_chart_bottom = max(max_chart_bottom, r0 + h_rows)
                by_col.setdefault(col, []).append((r0, r0 + h_rows))
            for spans in by_col.values():
                spans.sort()
                for prev, nxt in zip(spans, spans[1:], strict=False):
                    self.assertLess(prev[1], nxt[0])

            # Tabela Evolução Semanal + Saúde dos Conectores presentes nas células geradas
            upd = [r["updateCells"] for r in reqs if "updateCells" in r and "rows" in r["updateCells"]][0]["rows"]
            flat_texts = [
                c.get("userEnteredValue", {}).get("stringValue", "")
                for row in upd
                for c in row.get("values", [])
            ]
            self.assertIn("Evolução Semanal", flat_texts)
            self.assertIn("Saúde dos Conectores", flat_texts)
            self.assertIn("gupy_portal", flat_texts)

            props = next(r["updateSheetProperties"]["properties"]["gridProperties"] for r in reqs if "updateSheetProperties" in r)
            self.assertGreaterEqual(props["rowCount"], max_chart_bottom + 2)
            self.assertTrue(props["hideGridlines"])


class TestCriticalAuditGapsBatch2(unittest.TestCase):
    def setUp(self) -> None:
        self.perfil = json.loads(PERFIL_EXAMPLE_PATH.read_text(encoding="utf-8"))

    def test_collect_external_jobs_resume_sqlite_checkpoint(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            db_path = tmp / "vagas.db"
            out_path = tmp / "external.json"
            hist_path = tmp / "historico_vagas.json"

            # Salva run anterior 'partial' com gupy_portal já concluído no checkpoint
            prev_run = storage.start_run("collect_external", db_path)
            saved_job = {
                "job_id": "gupy_500",
                "fonte": "gupy_portal",
                "tipo_candidatura": "Externo (Gupy)",
                "origem": "Gupy",
                "frente": "Operações e Processos",
                "cv_pdf": "",
                "cargo": "Analista de Processos Pleno",
                "empresa": "Empresa Checkpoint",
                "site_empresa": "Não informado",
                "localidade_modelo": "São Paulo, SP (Remoto)",
                "data_coleta": dt.date.today().isoformat(),
                "data_publicacao": dt.date.today().isoformat(),
                "link_vaga": "https://empresa.gupy.io/jobs/500",
                "descricao": "Atuação com mapeamento de processos e melhoria contínua.",
            }
            cp = {
                "completed": {
                    "gupy_portal": {
                        "jobs": [saved_job],
                        "info": {"status": "ok", "raw": 1, "errors": []},
                    }
                }
            }
            storage.finish_run(prev_run, "partial", {"total_raw": 1}, db_path, checkpoint=cp)

            p_test = json.loads(json.dumps(self.perfil))
            p_test.setdefault("arquivos", {})["db_sqlite"] = str(db_path)
            p_test["arquivos"]["historico_json"] = str(hist_path)

            with patch.object(cej.project_common, "load_perfil", return_value=p_test), patch.object(
                cej.tracker, "load_historico", return_value={"vagas": {}}
            ), patch.object(
                cej.tracker, "_effective_db_path", return_value=db_path
            ), patch.object(
                cej, "_load_feedback", return_value={}
            ), patch.object(
                cej, "collect_gupy_portal", side_effect=AssertionError("não deveria reexecutar gupy_portal resumido")
            ), patch.object(
                cej, "collect_adzuna", side_effect=RuntimeError("boom externo")
            ), patch("sys.argv", ["collect_external_jobs.py", "--sources", "gupy_portal,adzuna", "--resume", "--out", str(out_path)]), patch(
                "sys.stdout", io.StringIO()
            ):
                cej.main()

            res = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertTrue(res["stats"]["connectors"]["gupy_portal"]["resumed"])
            self.assertEqual(res["stats"]["connectors"]["adzuna"]["status"], "error")
            self.assertEqual(len(res["jobs"]), 1)
            self.assertEqual(res["jobs"][0]["job_id"], "gupy_500")

    def test_collect_jobspy_site_nan_fallback_and_timeout(self) -> None:
        class FakeDf:
            def __init__(self, rows: list[dict]) -> None:
                self._rows = rows

            def __len__(self) -> int:
                return len(self._rows)

            def to_dict(self, orient: str = "records") -> list[dict]:
                return self._rows

        p_js = {
            "candidato": {"cidade": "São Paulo – SP"},
            "filtros_linkedin": {"localidades": [{"location": "São Paulo, São Paulo, Brasil", "modelos": ["Presencial"]}]},
            "fontes_externas": {
                "jobspy": {
                    "habilitado": True,
                    "sites": ["indeed"],
                    "max_consecutive_timeouts": 2,
                    "queries": [
                        {"termo": "Processos", "frente": "Operações"},
                        {"termo": "Qualidade", "frente": "Operações"},
                    ],
                }
            },
        }
        calls = 0

        def fake_scrape(**_kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                return FakeDf([
                    {
                        "title": "Analista de Processos Pleno",
                        "company": float("nan"),
                        "job_url_direct": float("nan"),
                        "job_url": "https://br.indeed.com/viewjob?jk=abc987",
                        "location": "São Paulo, SP",
                        "is_remote": float("nan"),
                        "work_from_home_type": float("nan"),
                        "description": float("nan"),
                        "date_posted": float("nan"),
                        "company_url_direct": float("nan"),
                        "company_url": float("nan"),
                    }
                ])
            raise TimeoutError("timed out after 15000ms")

        fake_mod = SimpleNamespace(scrape_jobs=fake_scrape)
        stats: dict = {"connectors": {}}
        with patch.dict(sys.modules, {"jobspy": fake_mod}), patch.object(jobspy_sites.time, "sleep"):
            items = jobspy_sites.collect_jobspy_site("indeed", p_js, 48, stats)

        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["empresa"], "Não informado")
        self.assertEqual(items[0]["link_vaga"], "https://br.indeed.com/viewjob?jk=abc987")
        self.assertEqual(items[0]["site_empresa"], "Não informado")
        self.assertEqual(stats["connectors"]["indeed"]["status"], "partial")

    def test_liveness_pandape_com_br_and_http_403_antibot(self) -> None:
        with patch.object(liveness, "_fetch_capped", return_value="<html><body><h1>Analista Pleno</h1></body></html>"):
            self.assertEqual(
                liveness.check_job_liveness("https://construtora.pandape.com.br/Detail/321"),
                ("active", "pandape_ok"),
            )
        with patch.object(liveness, "_fetch_capped", return_value="<html><body><p>Vaga encerrada</p></body></html>"):
            self.assertEqual(
                liveness.check_job_liveness("https://construtora.pandape.com.br/Detail/322"),
                ("closed", "pandape_closed"),
            )
        with patch.object(
            liveness,
            "_fetch_capped",
            side_effect=urllib.error.HTTPError("https://x", 403, "Forbidden", {}, None),  # type: ignore[arg-type]
        ):
            self.assertEqual(
                liveness.check_job_liveness("https://www.glassdoor.com.br/job-listing/j?jl=1"),
                ("unverified", "http_403"),
            )

    def test_gsheets_push_all_read_error_and_pull_duplicate_tabs(self) -> None:
        # push_all falha explicitamente se read-all falhar 2x com full_rebuild=False
        with patch.object(
            gsheets_sync,
            "_ensure_tabs",
            return_value=({gsheets_sync.TAB_PENDENTES: {"sheetId": 1, "gridProperties": {"rowCount": 20, "columnCount": 19}}}, {}),
        ), patch.object(
            gsheets_sync.tracker, "load_historico", return_value={"vagas": {}}
        ), patch.object(gsheets_sync, "_run_gsheets", side_effect=RuntimeError("503 Unavailable")) as mock_run:
            with self.assertRaises(RuntimeError):
                gsheets_sync.push_all("sheet123", "", self.perfil, full_rebuild=False)
            self.assertEqual(mock_run.call_count, 2)

        # pull_updates resolve job_id duplicado em 2 abas e preserva Observações manuais
        raw_sheets = {
            gsheets_sync.TAB_PENDENTES: [
                gsheets_sync.SHEET_COLUMNS,
                [
                    "FALSE", "FALSE", "02-12-2026", "Sistemas", "Empresa A", "Analista", "SP", "88",
                    "Easy Apply", "Pendente - Ação Manual", "cv.pdf", "cv.pdf", "desc",
                    "https://www.linkedin.com/jobs/view/100/", "", "Obs antiga", "", "LinkedIn", "100",
                ],
            ],
            gsheets_sync.TAB_REJEITADAS: [
                gsheets_sync.SHEET_COLUMNS,
                [
                    "FALSE", "TRUE", "02-12-2026", "Sistemas", "Empresa A", "Analista", "SP", "88",
                    "Easy Apply", "Rejeitado", "cv.pdf", "cv.pdf", "desc",
                    "https://www.linkedin.com/jobs/view/100/", "", "Nota manual preservada", "Salário baixo", "LinkedIn", "100",
                ],
            ],
        }
        hist_data = {
            "vagas": {
                "100": {
                    "job_id": "100",
                    "Status": "Pendente - Ação Manual",
                    "Concluído": False,
                    "Rejeitado": False,
                    "Observações": "Obs antiga",
                    "Motivo da Rejeição": "",
                    "Link da Vaga": "https://www.linkedin.com/jobs/view/100/",
                }
            }
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            fb_path = Path(tmpdir) / "feedback.json"
            with patch.object(gsheets_sync, "_run_gsheets", return_value=raw_sheets), patch.object(
                gsheets_sync.tracker, "load_historico", return_value=hist_data
            ), patch.object(gsheets_sync.tracker, "save_historico"), patch.object(
                gsheets_sync.tracker, "export_tables"
            ), patch.object(gsheets_sync.common, "FEEDBACK_PATH", fb_path):
                res = gsheets_sync.pull_updates("sheet123", "", no_export=True)
            self.assertEqual(res["pulled_rejected"], 1)
            self.assertEqual(hist_data["vagas"]["100"]["Status"], "Rejeitado")
            self.assertIn("Nota manual preservada", hist_data["vagas"]["100"]["Observações"])
            self.assertEqual(hist_data["vagas"]["100"]["Motivo da Rejeição"], "Salário baixo")

    def test_send_report_main_draft_fallback_and_disabled_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            pw_dir = tmp / ".playwright-mcp"
            pw_dir.mkdir(parents=True, exist_ok=True)
            db_path = tmp / "vagas.db"
            hist_path = tmp / "historico_vagas.json"
            storage.save_all_jobs(
                {
                    "vagas": {
                        "1": {
                            "Data": "2026-12-02",
                            "Status": "Aplicado",
                            "Tipo de Candidatura": "Easy Apply",
                            "Origem": "LinkedIn",
                            "Nome da Empresa": "Empresa A",
                            "Cargo": "Analista",
                        }
                    }
                },
                db_path,
            )

            # 1) Fallback send (rc=1) -> create-draft (rc=0)
            p_en = json.loads(json.dumps(self.perfil))
            p_en["candidato"]["email"] = "candidato@exemplo.com"
            p_en["notificacao_email"] = {
                "habilitado": True,
                "remetente": "candidato@exemplo.com",
                "destinatario": "candidato@exemplo.com",
                "assunto_padrao": "Resumo #{date}",
            }
            calls: list[list[str]] = []

            def fake_subproc(cmd, **_kwargs):
                calls.append(cmd)
                if "send" in cmd:
                    return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="send blocked")
                return subprocess.CompletedProcess(cmd, 0, stdout='{"id":"draft_1"}', stderr="")

            buf1 = io.StringIO()
            with patch.object(send_report.common, "load_perfil", return_value=p_en), patch.object(
                send_report.common, "is_placeholder", return_value=False
            ), patch.object(
                send_report.common, "PLAYWRIGHT_DIR", pw_dir
            ), patch.object(
                send_report.common, "HISTORICO_PATH", hist_path
            ), patch.object(
                send_report.tracker, "_effective_db_path", return_value=db_path
            ), patch.object(
                send_report.subprocess, "run", side_effect=fake_subproc
            ), patch("sys.argv", ["send_report.py", "--date", "2026-12-02"]), patch("sys.stdout", buf1):
                send_report.main()

            out1 = json.loads(buf1.getvalue())
            self.assertEqual(out1["status"], "draft_created")
            self.assertEqual(len(calls), 2)

            # 2) habilitado: false -> status=disabled sem chamar gmail CLI
            p_dis = json.loads(json.dumps(p_en))
            p_dis["notificacao_email"]["habilitado"] = False
            buf2 = io.StringIO()
            with patch.object(send_report.common, "load_perfil", return_value=p_dis), patch.object(
                send_report.common, "PLAYWRIGHT_DIR", pw_dir
            ), patch.object(
                send_report.common, "HISTORICO_PATH", hist_path
            ), patch.object(
                send_report.tracker, "_effective_db_path", return_value=db_path
            ), patch.object(
                send_report.subprocess, "run", side_effect=AssertionError("não deveria chamar gmail")
            ), patch("sys.argv", ["send_report.py", "--date", "2026-12-02"]), patch("sys.stdout", buf2):
                send_report.main()
            self.assertEqual(json.loads(buf2.getvalue())["status"], "disabled")

    def test_verify_pdf_with_newline_inside_required_term(self) -> None:
        fake_page = SimpleNamespace(extract_text=lambda: "Currículo ATS\nExperiencia com Van\nNexxera e ERP")
        fake_reader = SimpleNamespace(pages=[fake_page])
        cfg = {
            "candidato": {"nome_completo": "Pessoa Teste"},
            "verificacao_pdf": {"termos_obrigatorios": ["Van Nexxera"]},
        }
        with patch.object(generate_cvs, "PdfReader", return_value=fake_reader):
            self.assertTrue(generate_cvs.verify_pdf(Path("/tmp/fake.pdf"), cfg))

    def test_check_pii_passes_on_new_batch2_files(self) -> None:
        findings = check_pii.scan_files(
            [Path("scripts/triage.py"), Path("tests/test_structural_batch2.py")],
            root=REPO_ROOT,
        )
        self.assertEqual(findings, [])


if __name__ == "__main__":
    unittest.main()
