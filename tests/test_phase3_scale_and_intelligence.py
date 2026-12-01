#!/usr/bin/env python3
"""Suíte consolidada da Fase 3: SQLite WAL, HTTP resiliente, Playwright/PDF async, Sheets incremental, hospedagem e scoring."""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import cli  # noqa: E402
import collect_external_jobs as cej  # noqa: E402
import collectors.common as cej_common  # noqa: E402
from collectors.base import resolve_connector_status  # noqa: E402
from collectors.http_client import ResilientHttpClient  # noqa: E402
import common  # noqa: E402
import gsheets_sync  # noqa: E402
import prepare_collector  # noqa: E402
import schemas  # noqa: E402
import scoring  # noqa: E402
import send_report  # noqa: E402
import storage  # noqa: E402
import tailor_cvs  # noqa: E402
import tracker  # noqa: E402
import upload_pdfs_release  # noqa: E402

PERFIL_EXAMPLE_PATH = REPO_ROOT / "config" / "perfil_busca.example.json"
CV_EXAMPLE_PATH = REPO_ROOT / "config" / "curriculo_base.example.json"


class TestSqliteAndTrackerAnalytics(unittest.TestCase):
    def test_sqlite_wal_migration_no_export_company_cache_and_runs_redaction(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            hist_path = tmp / "historico_vagas.json"
            db_path = tmp / "vagas.db"
            csv_path = tmp / "vagas_linkedin.csv"
            xlsx_path = tmp / "vagas_linkedin.xlsx"

            legacy = {
                "updated_at": "2026-11-30T10:00:00",
                "vagas": {
                    "leg_1": {
                        "job_id": "leg_1",
                        "Data": "2026-11-30",
                        "Frente": "Dados",
                        "Nome da Empresa": "Legacy Corp",
                        "Cargo": "Analista de BI",
                        "Status": "Rejeitado",
                        "Motivo da Rejeição": "Salário baixo",
                        "Origem": "LinkedIn",
                    }
                },
            }
            hist_path.write_text(json.dumps(legacy), encoding="utf-8")

            with patch.object(tracker, "PLANILHAS_DIR", tmp), patch.object(
                tracker, "HISTORICO_PATH", hist_path
            ), patch.object(tracker, "CSV_PATH", csv_path), patch.object(
                tracker, "XLSX_PATH", xlsx_path
            ):
                loaded = tracker.load_historico()
                self.assertIn("leg_1", loaded["vagas"])
                self.assertTrue(db_path.exists())
                self.assertTrue(Path(f"{hist_path}.bak").exists())

                with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
                    mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
                    self.assertEqual(str(mode).lower(), "wal")

                payload = {
                    "jobs": [
                        {
                            "Nome da Empresa": "NovaTech Ltda.",
                            "Cargo": "Analista de Dados Pleno",
                            "Data": dt.date.today().isoformat(),
                            "Frente": "Análise e Dados",
                            "Status": "Não Aplicado (Externo)",
                            "Compatibilidade (%)": 88,
                            "Link da Vaga": "https://novatech.gupy.io/jobs/555",
                            "Link do Site da Empresa": "https://novatech.example.com",
                        }
                    ],
                    "discoveredCompanySites": {
                        "Beta Sistemas S/A": "https://betasistemas.example.com",
                        "SemSite": "Não informado",
                    },
                }
                buf = io.StringIO()
                with patch("sys.stdout", buf):
                    tracker.cmd_upsert(json.dumps(payload), no_export=True)
                summary = json.loads(buf.getvalue())
                self.assertFalse(summary["exported"])
                self.assertFalse(csv_path.exists())
                self.assertFalse(xlsx_path.exists())
                self.assertEqual(summary["cached_companies"], 2)

                cached = storage.get_company_cache(db_path)
                self.assertEqual(cached.get("novatech"), "https://novatech.example.com")
                self.assertEqual(cached.get("beta sistemas"), "https://betasistemas.example.com")
                self.assertNotIn("semsite", cached)

                # Subcomando import-company-cache também grava no banco
                buf_cache = io.StringIO()
                with patch("sys.stdout", buf_cache):
                    tracker.cmd_import_company_cache(json.dumps({"Gamma Labs Ltda": "https://gamma.example.com"}))
                self.assertEqual(json.loads(buf_cache.getvalue())["cached"], 1)
                self.assertEqual(storage.get_company_cache(db_path).get("gamma labs"), "https://gamma.example.com")

            # Runs & redação de segredos
            with patch.dict(os.environ, {"SERPAPI_API_KEY": "super_secret_token_999"}):
                rid = storage.start_run("collect_external", db_path, checkpoint={"completed": {}})
                storage.finish_run(
                    rid,
                    "partial",
                    {"connectors": {"serpapi": {"status": "error", "raw": 0, "errors": ["key=super_secret_token_999"]}}},
                    db_path,
                    export_jsonl=tmp / "runs.jsonl",
                )
            runs = storage.get_latest_runs(db_path, stage="collect_external")
            self.assertEqual(len(runs), 1)
            self.assertNotIn("super_secret_token_999", json.dumps(runs))
            self.assertIn("[REDACTED]", json.dumps(runs))
            self.assertTrue((tmp / "runs.jsonl").exists())

            # Métricas CLI JSON
            m_data = tracker.load_historico(db_path=db_path)
            metrics = tracker.compute_metrics(m_data, runs=runs)
            self.assertEqual(metrics["summary"]["total"], 2)
            self.assertEqual(metrics["summary"]["rejeitadas"], 1)
            self.assertEqual(metrics["top_rejection_reasons"][0]["motivo"], "Salário baixo")
            self.assertIn("serpapi", metrics["connectors_health"])

    def test_compute_metrics_normalizes_rejection_reasons_case_insensitively(self) -> None:
        sample = {
            "vagas": {
                "r1": {"Status": "Rejeitado", "Motivo da Rejeição": "Barueri presencial", "Origem": "LinkedIn"},
                "r2": {"Status": "Rejeitado", "Motivo da Rejeição": "Barueri Presencial", "Origem": "LinkedIn"},
                "r3": {"Status": "Rejeitado", "Motivo da Rejeição": "  BARUERI   presencial ", "Origem": "LinkedIn"},
                "r4": {"Status": "Rejeitado", "Motivo da Rejeição": "temporario", "Origem": "Gupy"},
                "r5": {"Status": "Rejeitado", "Motivo da Rejeição": "Temporário", "Origem": "Gupy"},
            }
        }
        metrics = tracker.compute_metrics(sample)
        reasons = {r["motivo"].casefold(): r for r in metrics["top_rejection_reasons"]}
        self.assertEqual(len(metrics["top_rejection_reasons"]), 2)
        self.assertEqual(reasons["barueri presencial"]["count"], 3)
        self.assertEqual(metrics["top_rejection_reasons"][1]["motivo"], "Temporário")
        self.assertEqual(metrics["top_rejection_reasons"][1]["count"], 2)


class TestResilientHttpAndCollectors(unittest.TestCase):
    def setUp(self) -> None:
        self.perfil = json.loads(PERFIL_EXAMPLE_PATH.read_text(encoding="utf-8"))

    def test_http_client_retry_after_backoff_and_streaming_cap(self) -> None:
        sleeps: list[float] = []
        calls = 0

        class FakeResp:
            def __init__(self, status: int, hdrs: dict[str, str], content: bytes) -> None:
                self.status_code = status
                self.headers = hdrs
                self.content = content

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def iter_bytes(self, chunk_size: int = 16384):
                for i in range(0, len(self.content), chunk_size):
                    yield self.content[i : i + chunk_size]

            def read(self) -> bytes:
                return self.content

        class FakeHttpx:
            def get(self, _url: str, **_kwargs):
                nonlocal calls
                calls += 1
                if calls == 1:
                    return FakeResp(429, {"Retry-After": "2"}, b"rate limited")
                if calls == 2:
                    return FakeResp(503, {}, b"unavailable")
                return FakeResp(200, {}, b"ok_payload")

            def stream(self, _method: str, _url: str, **_kwargs):
                return FakeResp(200, {}, b"A" * 1024)

        client = ResilientHttpClient(
            per_domain_limit=2,
            max_retries=3,
            backoff_base=0.5,
            sleep_fn=sleeps.append,
            client=FakeHttpx(),
        )
        txt = client.fetch_text("https://api.example.com/jobs")
        self.assertEqual(txt, "ok_payload")
        self.assertEqual(calls, 3)
        self.assertEqual(sleeps[0], 2.0)
        self.assertGreaterEqual(sleeps[1], 1.0)

        capped = client.fetch_text("https://api.example.com/big", max_bytes=128)
        self.assertEqual(len(capped), 128)

    def test_pagination_partial_status_liveness_cache_and_clean_dicts(self) -> None:
        today_iso = dt.date.today().isoformat()
        p_gupy = json.loads(json.dumps(self.perfil))
        p_gupy["fontes_externas"]["gupy_portal"] = {
            "habilitado": True,
            "estados": ["São Paulo"],
            "incluir_remoto": False,
            "max_pages": 2,
            "termos": [{"termo": "Dados", "frente": "Análise e Dados"}],
        }
        p1_jobs = [
            {
                "id": 100 + i,
                "name": "Analista de Dados",
                "careerPageName": f"Empresa {i}",
                "city": "São Paulo",
                "state": "SP",
                "workplaceType": "hybrid",
                "publishedDate": today_iso,
                "jobUrl": f"https://emp{i}.gupy.io/jobs/{100 + i}",
                "description": "Power BI e SQL.",
            }
            for i in range(10)
        ]
        p1_html = f'<script id="__NEXT_DATA__" type="application/json">{json.dumps({"props": {"pageProps": {"initialJobList": {"data": p1_jobs}}}})}</script>'
        p2_json = json.dumps({
            "data": [
                {
                    "id": 201,
                    "name": "Analista de BI",
                    "careerPageName": "Empresa Extra",
                    "city": "São Paulo",
                    "state": "SP",
                    "workplaceType": "remote",
                    "publishedDate": today_iso,
                    "jobUrl": "https://extra.gupy.io/jobs/201",
                    "description": "Dashboards e indicadores.",
                }
            ]
        })

        def fake_fetch(url: str, **_kwargs) -> str:
            if "employability-portal.gupy.io" in url:
                return p2_json
            return p1_html

        stats: dict = {"connectors": {}, "skipped_seen": 0, "deduped_cross_source": 0, "skipped_excluded": 0, "skipped_seniority": 0, "skipped_off_domain": 0, "skipped_location": 0, "skipped_pcd": 0, "skipped_temporary": 0, "skipped_salary": 0, "skipped_pj": 0, "skipped_contract": 0, "skipped_weekend": 0, "skipped_closed_link": 0}
        with patch.object(cej_common, "_fetch_text", side_effect=fake_fetch):
            raw = cej.collect_gupy_portal(p_gupy, 48, stats)

        self.assertEqual(len(raw), 11)
        self.assertEqual(stats["connectors"]["gupy_portal"]["pages_fetched"], 2)
        for cand in raw:
            self.assertFalse(any(k.startswith("_loc_") or k == "_job_type" for k in cand.keys()))

        self.assertEqual(resolve_connector_status(3, ["timeout"]), "partial")
        self.assertEqual(resolve_connector_status(0, ["timeout"]), "error")

        # Liveness cache hit evita segunda requisição HTTP
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "vagas.db"
            fetch_calls = 0

            def fake_live(_url: str, **_kwargs) -> str:
                nonlocal fetch_calls
                fetch_calls += 1
                return "<html><body><h1>Vaga Aberta</h1></body></html>"

            jobs_in = [{"job_id": "j1", "fonte": "indeed", "link_vaga": "https://br.indeed.com/viewjob?jk=j1"}]
            with patch.object(cej_common, "_fetch_text", side_effect=fake_live):
                s1 = cej.verify_jobs_liveness(jobs_in, dict(stats), db_path=db_path, ttl_hours=12)
                st_hit: dict = {"skipped_closed_link": 0}
                s2 = cej.verify_jobs_liveness(jobs_in, st_hit, db_path=db_path, ttl_hours=12)
            self.assertEqual(len(s1), 1)
            self.assertEqual(len(s2), 1)
            self.assertEqual(fetch_calls, 1)
            self.assertEqual(st_hit["liveness_cache_hits"], 1)


class TestPlaywrightAndAsyncPdf(unittest.TestCase):
    def setUp(self) -> None:
        self.cv_cfg = json.loads(CV_EXAMPLE_PATH.read_text(encoding="utf-8"))

    def test_collector_js_route_blocking_company_cache_and_rejected_feedback(self) -> None:
        input_payload = {
            "seenIds": [],
            "seenFingerprints": [],
            "excludedTerms": [],
            "excludedSeniorities": [],
            "excludeTemporary": True,
            "excludeExclusivePcd": False,
            "offDomainTerms": [],
            "profileRelevanceTerms": [],
            "allowedCities": ["São Paulo"],
            "allowedNeighborhoods": [],
            "avoidedNeighborhoods": [],
            "conditionalExclusions": [],
            "restrictedCities": [],
            "outsideGeo": {"outside_state_names": [], "outside_cities": [], "outside_uf_codes": []},
            "excludedContractTypes": ["PJ"],
            "minSalary": 0,
            "excludeWeekends": True,
            "maxParallelTabs": 1,
            "companySitesCache": {"alfa": "https://alfa-cached.example.com"},
            "rejectedFeedback": {"companies": ["alfa"], "penaltyTerms": ["comercial"], "penaltyThemes": []},
            "searches": [],
            "directCandidates": [
                {"job_id": "9001", "frente": "Dados", "cv_pdf": "cv.pdf", "title_hint": "Analista Comercial", "card_text": "São Paulo, SP", "localidade_busca": "SP"},
                {"job_id": "9002", "frente": "Dados", "cv_pdf": "cv.pdf", "title_hint": "Analista de Dados", "card_text": "São Paulo, SP", "localidade_busca": "SP"},
            ],
        }
        js_code = prepare_collector.JS_TEMPLATE.replace("__INPUT_JSON__", json.dumps(input_payload))
        harness = f"""
const fn = {js_code};
const routeDecisions = [];
let unrouted = false;
let aboutFetches = 0;
function makeTab() {{
  let curUrl = 'https://www.linkedin.com/jobs/';
  return {{
    url: () => curUrl,
    goto: async (u) => {{ curUrl = u; }},
    waitForSelector: async () => {{}},
    waitForTimeout: async () => {{}},
    close: async () => {{}},
    evaluate: async (fnEval, arg) => {{
      const src = fnEval.toString();
      if (src.includes('aboutUrl')) {{
        aboutFetches++;
        return 'https://beta-discovered.example.com';
      }}
      if (src.includes('alreadyApplied')) {{
        if (curUrl.includes('9001')) {{
          return {{ h1: 'Analista Comercial', company: 'Alfa Ltda.', companyUrl: 'https://www.linkedin.com/company/alfa/', isEasyApply: true, alreadyApplied: false, closed: false, desc: 'SQL e BI', topText: 'São Paulo, SP' }};
        }}
        return {{ h1: 'Analista de Dados', company: 'Beta Tech', companyUrl: 'https://www.linkedin.com/company/beta/', isEasyApply: true, alreadyApplied: false, closed: false, desc: 'Power BI e SQL', topText: 'São Paulo, SP' }};
      }}
      return [];
    }},
  }};
}}
const page = {{
  context: () => ({{
    route: async (_pat, handler) => {{
      for (const rtype of ['image', 'font', 'media', 'script', 'xhr']) {{
        await handler({{
          request: () => ({{ resourceType: () => rtype }}),
          abort: async () => routeDecisions.push([rtype, 'abort']),
          continue: async () => routeDecisions.push([rtype, 'continue']),
        }});
      }}
    }},
    unroute: async () => {{ unrouted = true; }},
    newPage: async () => makeTab(),
  }}),
}};
fn(page).then((out) => console.log(JSON.stringify({{ out, routeDecisions, unrouted, aboutFetches }})));
"""
        proc = subprocess.run(["node", "-e", harness], capture_output=True, text=True, check=True)
        res = json.loads(proc.stdout)
        self.assertTrue(res["unrouted"])
        self.assertEqual(res["aboutFetches"], 1)  # Alfa veio do companySitesCache!
        decisions = dict(res["routeDecisions"])
        self.assertEqual(decisions["image"], "abort")
        self.assertEqual(decisions["font"], "abort")
        self.assertEqual(decisions["media"], "abort")
        self.assertEqual(decisions["script"], "continue")
        self.assertEqual(decisions["xhr"], "continue")

        by_id = {j["job_id"]: j for j in res["out"]["jobs"]}
        self.assertEqual(by_id["9001"]["site_empresa"], "https://alfa-cached.example.com")
        self.assertTrue(by_id["9001"]["empresa_rejeitada"])
        self.assertIn("Empresa já rejeitada anteriormente", by_id["9001"]["alerta_triagem"])
        self.assertIn("Padrão recorrente em rejeições anteriores", by_id["9001"]["alerta_triagem"])
        self.assertEqual(res["out"]["discoveredCompanySites"].get("beta tech"), "https://beta-discovered.example.com")

    def test_async_batch_pdf_generation_isolation_and_checkpoint_lock(self) -> None:
        active = 0
        max_seen = 0

        class FakeAsyncPage:
            async def close(self) -> None:
                pass

        class FakeAsyncBrowser:
            async def new_page(self):
                return FakeAsyncPage()

            async def close(self) -> None:
                pass

        class FakeChromium:
            async def launch(self, **_kwargs):
                return FakeAsyncBrowser()

        class FakePW:
            def __init__(self) -> None:
                self.chromium = FakeChromium()

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

        async def fake_render_async(_cfg, _sub, _sum, _sk, _exp, pdf_path: Path, *, page=None) -> None:
            nonlocal active, max_seen
            active += 1
            max_seen = max(max_seen, active)
            await asyncio.sleep(0.02)
            active -= 1
            if "fail_2" in pdf_path.name:
                raise AssertionError("excedeu 1 página")
            pdf_path.write_bytes(b"%PDF-1.4 ok")

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            db_path = tmp / "vagas.db"
            run_id = storage.start_run("tailor_cvs", db_path, checkpoint={"completed": {}})
            targets = [
                ("ok_1", {"Cargo": "Analista A", "Nome da Empresa": "Emp 1", "Frente": "Operações e Processos"}),
                ("fail_2", {"Cargo": "Analista B", "Nome da Empresa": "Emp 2", "Frente": "Operações e Processos"}),
                ("ok_3", {"Cargo": "Analista C", "Nome da Empresa": "Emp 3", "Frente": "Operações e Processos"}),
            ]
            fake_mod = SimpleNamespace(async_playwright=lambda: FakePW())
            cp_state: dict = {"completed": {}}
            with patch.dict(sys.modules, {"playwright.async_api": fake_mod}), patch.object(
                tailor_cvs.generate_cvs, "render_one_page_pdf_async", side_effect=fake_render_async
            ):
                results, failed = asyncio.run(
                    tailor_cvs._generate_batch_async(
                        targets,
                        self.cv_cfg,
                        tmp,
                        workers=2,
                        run_id=run_id,
                        db_path=db_path,
                        checkpoint=cp_state,
                    )
                )
            self.assertEqual(set(results.keys()), {"ok_1", "ok_3"})
            self.assertEqual(list(failed.keys()), ["fail_2"])
            self.assertLessEqual(max_seen, 2)
            runs = storage.get_latest_runs(db_path, stage="tailor_cvs")
            self.assertEqual(set(runs[0]["checkpoint"]["completed"].keys()), {"ok_1", "ok_3"})


class TestIncrementalGoogleSheetsSync(unittest.TestCase):
    def setUp(self) -> None:
        self.perfil = json.loads(PERFIL_EXAMPLE_PATH.read_text(encoding="utf-8"))

    def test_incremental_tab_requests_strict_order_col_s_hidden_and_mobile_dropdown(self) -> None:
        # Simula 4 linhas existentes: idx 1 (delete), idx 2 (keep/update), idx 3 (delete), idx 4 (keep unchanged)
        # + 1 nova linha para inserir ('job_5')
        r_keep_upd = {
            "job_id": "job_2",
            "Data": "2026-12-01",
            "Frente": "Dados",
            "Nome da Empresa": "Emp 2",
            "Cargo": "Analista",
            "Status": "Pendente - Ação Manual",
            "Observações": "Atualizada",
            "Link da Vaga": "https://www.linkedin.com/jobs/view/2/",
            "Origem": "LinkedIn",
        }
        r_keep_same = {
            "job_id": "job_4",
            "Data": "2026-12-01",
            "Frente": "Dados",
            "Nome da Empresa": "Emp 4",
            "Cargo": "Analista",
            "Status": "Não Aplicado (Externo)",
            "Observações": "",
            "Link da Vaga": "https://emp4.gupy.io/jobs/4",
            "Origem": "Gupy",
        }
        r_new = {
            "job_id": "job_5",
            "Data": "2026-12-01",
            "Frente": "Dados",
            "Nome da Empresa": "Emp 5",
            "Cargo": "Engenheiro",
            "Status": "Não Aplicado (Externo)",
            "Link da Vaga": "https://emp5.gupy.io/jobs/5",
            "Origem": "Gupy",
        }

        row2_existing = list(gsheets_sync._desired_display_tuple({**r_keep_upd, "Observações": "Antiga"}, self.perfil))
        row4_existing = list(gsheets_sync._desired_display_tuple(r_keep_same, self.perfil))
        row_del_1 = list(gsheets_sync._desired_display_tuple({**r_keep_same, "job_id": "job_1"}, self.perfil))
        row_del_3 = list(gsheets_sync._desired_display_tuple({**r_keep_same, "job_id": "job_3"}, self.perfil))

        existing_rows = [
            list(gsheets_sync.SHEET_COLUMNS),
            row_del_1,     # idx 1 -> delete
            row2_existing, # idx 2 -> update
            row_del_3,     # idx 3 -> delete
            row4_existing, # idx 4 -> unchanged
        ]
        desired_rows = [r_keep_upd, r_keep_same, r_new]

        reqs, stats = gsheets_sync._build_incremental_tab_requests(42, existing_rows, desired_rows, self.perfil)
        self.assertEqual(stats, {"updated": 1, "deleted": 2, "inserted": 1})

        ops = [next(iter(r.keys())) for r in reqs if next(iter(r.keys())) in ("updateCells", "deleteDimension", "appendCells")]
        self.assertEqual(ops, ["updateCells", "deleteDimension", "deleteDimension", "appendCells"])
        self.assertEqual(reqs[0]["updateCells"]["start"]["rowIndex"], 2)
        del_indices = [r["deleteDimension"]["range"]["startIndex"] for r in reqs if "deleteDimension" in r]
        self.assertEqual(del_indices, [3, 1])  # Estritamente decrescente!

        hidden_reqs = [r["updateDimensionProperties"] for r in reqs if "updateDimensionProperties" in r]
        self.assertEqual(hidden_reqs[0]["range"]["startIndex"], 18)
        self.assertTrue(hidden_reqs[0]["properties"]["hiddenByUser"])

        dv_reqs = [r["setDataValidation"] for r in reqs if "setDataValidation" in r]
        col_q = next(d for d in dv_reqs if d["range"]["startColumnIndex"] == 16)
        self.assertEqual(col_q["rule"]["condition"]["type"], "ONE_OF_LIST")
        self.assertFalse(col_q["rule"]["strict"])

    def test_pull_updates_reversion_and_observacoes_preservation(self) -> None:
        headers_19 = list(gsheets_sync.SHEET_COLUMNS)
        # Vaga j1 estava Aplicado localmente, mas voltou para Pendentes desmarcada + usuário editou Observações
        row_pend = ["FALSE", "FALSE", "01-12-2026", "Dados", "Emp Undo", "Analista", "Remoto", "85", "Externo (Gupy)", "Não Aplicado (Externo)", "", "", "", "https://emp.gupy.io/jobs/10", "", "Nota manual do usuário", "", "Gupy", "gupy_10"]
        raw_blocks = "--- Pendentes e Novas ---\n" + json.dumps([headers_19, row_pend])

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            fb_path = tmp / "rejeicoes_feedback.json"
            hist_data = {
                "vagas": {
                    "gupy_10": {
                        "job_id": "gupy_10",
                        "Nome da Empresa": "Emp Undo (Nome Alterado)",
                        "Cargo": "Analista",
                        "Tipo de Candidatura": "Externo (Gupy)",
                        "Link da Vaga": "https://emp.gupy.io/jobs/10",
                        "Status": "Aplicado",
                        "Concluído": True,
                        "Rejeitado": False,
                        "Observações": "Texto antigo",
                        "Motivo da Rejeição": "",
                    }
                }
            }
            with patch.object(gsheets_sync, "_run_gsheets", return_value=raw_blocks), patch.object(
                gsheets_sync.tracker, "load_historico", return_value=hist_data
            ), patch.object(gsheets_sync.tracker, "save_historico"), patch.object(
                gsheets_sync.tracker, "export_tables"
            ) as mock_exp, patch.object(gsheets_sync.common, "FEEDBACK_PATH", fb_path):
                res = gsheets_sync.pull_updates("sheet123", "", no_export=True)
            mock_exp.assert_not_called()
            self.assertEqual(res["reverted_status"], 1)
            self.assertEqual(res["updated_observations"], 1)
            self.assertEqual(hist_data["vagas"]["gupy_10"]["Status"], "Não Aplicado (Externo)")
            self.assertEqual(hist_data["vagas"]["gupy_10"]["Observações"], "Nota manual do usuário")

    def test_metrics_dashboard_cards_tables_idempotent_charts_and_empty_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            perfil_tmp = json.loads(json.dumps(self.perfil))
            perfil_tmp.setdefault("arquivos", {})["db_sqlite"] = str(tmp / "vagas.db")

            data = {
                "vagas": {
                    "j1": {"Status": "Aplicado", "Frente": "Sistemas", "Origem": "LinkedIn", "Compatibilidade (%)": "88"},
                    "j2": {"Status": "Rejeitado", "Frente": "Suprimentos", "Origem": "Gupy", "Compatibilidade (%)": "72", "Motivo da Rejeição": "Barueri presencial"},
                    "j3": {"Status": "Rejeitado", "Frente": "Suprimentos", "Origem": "LinkedIn", "Compatibilidade (%)": "76", "Motivo da Rejeição": "Barueri Presencial"},
                    "j4": {"Status": "Não Aplicado (Externo)", "Frente": "Sistemas", "Origem": "Indeed", "Compatibilidade (%)": "84"},
                }
            }
            sheet_info = {
                "properties": {"sheetId": 77, "title": gsheets_sync.TAB_METRICAS, "gridProperties": {"rowCount": 50, "columnCount": 16}},
                "charts": [{"chartId": 1001}, {"chartId": 1002}],
            }
            reqs = gsheets_sync._build_metrics_dashboard_requests(77, sheet_info, data, perfil_tmp)

            # Idempotência: deleta gráficos existentes e desmescla antes de atualizar células
            del_ids = [r["deleteEmbeddedObject"]["objectId"] for r in reqs if "deleteEmbeddedObject" in r]
            self.assertEqual(del_ids, [1001, 1002])
            ops = [next(iter(r.keys())) for r in reqs]
            self.assertLess(ops.index("deleteEmbeddedObject"), ops.index("unmergeCells"))
            self.assertLess(ops.index("unmergeCells"), ops.index("updateSheetProperties"))

            props_req = next(r["updateSheetProperties"]["properties"]["gridProperties"] for r in reqs if "updateSheetProperties" in r)
            self.assertTrue(props_req["hideGridlines"])

            upd_cells = [r["updateCells"] for r in reqs if "updateCells" in r and "rows" in r["updateCells"]][0]["rows"]
            # KPI row 3 (0-indexed) tem numberValue real para Total (=4) e Compatibilidade Média (=0.8)
            kpi_vals = [c.get("userEnteredValue", {}) for c in upd_cells[3]["values"] if "numberValue" in c.get("userEnteredValue", {})]
            self.assertEqual(kpi_vals[0]["numberValue"], 4)
            self.assertAlmostEqual(kpi_vals[4]["numberValue"], 0.8)

            charts = [r["addChart"]["chart"] for r in reqs if "addChart" in r]
            self.assertEqual(len(charts), 4)
            self.assertEqual(charts[0]["spec"]["pieChart"]["pieHole"], 0.55)
            self.assertEqual(charts[1]["spec"]["basicChart"]["chartType"], "COLUMN")
            self.assertEqual(charts[1]["spec"]["basicChart"]["stackedType"], "STACKED")
            self.assertEqual(charts[2]["spec"]["basicChart"]["chartType"], "BAR")
            self.assertEqual(charts[2]["spec"]["basicChart"]["stackedType"], "STACKED")
            self.assertEqual(charts[3]["spec"]["basicChart"]["chartType"], "BAR")
            self.assertEqual(charts[3]["spec"]["basicChart"]["stackedType"], "NOT_STACKED")

            # Segurança com tabela vazia (0 rejeições e 0 vagas -> nenhum addChart)
            empty_reqs = gsheets_sync._build_metrics_dashboard_requests(
                77,
                {"properties": {"sheetId": 77, "gridProperties": {"rowCount": 40, "columnCount": 15}}, "charts": []},
                {"vagas": {}},
                perfil_tmp,
            )
            self.assertEqual([r for r in empty_reqs if "addChart" in r], [])


class TestPdfHostingScalabilityAndPrivacy(unittest.TestCase):
    def setUp(self) -> None:
        self.perfil = json.loads(PERFIL_EXAMPLE_PATH.read_text(encoding="utf-8"))

    def test_release_strategy_chunks_historical_links_and_gdrive(self) -> None:
        # Legacy sem release_estrategia -> 'unica'; exemplo -> 'mensal'
        p_legacy = json.loads(json.dumps(self.perfil))
        p_legacy["github"].pop("release_estrategia", None)
        self.assertEqual(common.resolve_release_tag(p_legacy), "curriculos")
        self.assertEqual(
            common.resolve_release_tag(self.perfil, ref_date=dt.date(2026, 12, 1)),
            "curriculos-2026-12",
        )

        # Link histórico preserva tag antiga mesmo quando estamos em mês posterior
        p_real = json.loads(json.dumps(self.perfil))
        p_real["github"]["usuario"] = "demo_owner"
        p_real["github"]["repo"] = "demo_owner/vagas_privadas"
        _lbl, url_hist = common.build_pdf_download_url(
            "curriculos/personalizados/CV_A.pdf",
            p_real,
            job={"pdf_release_tag": "curriculos-2026-11"},
        )
        self.assertIn("/download/curriculos-2026-11/CV_A.pdf", str(url_hist))

        # Chunking de 45 arquivos em lotes de 20 -> 3 chamadas (20, 20, 5) com retry no chunk 2
        files = [f"/tmp/f_{i}.pdf" for i in range(45)]
        gh_calls: list[tuple[list[str], int]] = []
        chunk2_attempts = 0

        def fake_run_gh(cmd: list[str], timeout: int = 30):
            nonlocal chunk2_attempts
            gh_calls.append((cmd, timeout))
            if "/tmp/f_20.pdf" in cmd and chunk2_attempts == 0:
                chunk2_attempts += 1
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="502 Bad Gateway")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with patch.object(upload_pdfs_release, "_run_gh", side_effect=fake_run_gh):
            uploaded = upload_pdfs_release._upload_github_chunks(
                "demo_owner/vagas",
                "curriculos-2026-12",
                files,
                chunk_size=20,
                sleep_fn=lambda _s: None,
            )
        self.assertEqual(len(uploaded), 45)
        self.assertEqual(len(gh_calls), 4)
        self.assertEqual(gh_calls[0][1], 120)

        # Provedor gdrive privado
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            pdf_a = tmp / "CV_Teste_Emp_1.pdf"
            pdf_a.write_bytes(b"%PDF-1.4")
            p_gd = json.loads(json.dumps(self.perfil))
            p_gd["hospedagem_pdf"] = {"provedor": "gdrive", "gdrive_folder_id": "folder_abc123", "gdrive_cli": "gdrive"}
            fake_hist = {"vagas": {"1": {"Currículo Personalizado (PDF)": str(pdf_a)}}}
            with patch.object(upload_pdfs_release.shutil, "which", return_value="/usr/local/bin/gdrive"), patch.object(
                upload_pdfs_release.subprocess,
                "run",
                return_value=subprocess.CompletedProcess(["gdrive"], 0, stdout='{"id": "driveFileId987654321"}', stderr=""),
            ), patch.object(upload_pdfs_release.tracker, "load_historico", return_value=fake_hist), patch.object(
                upload_pdfs_release.tracker, "save_historico"
            ):
                res_gd = upload_pdfs_release._upload_gdrive([pdf_a], p_gd)
            self.assertEqual(res_gd["uploaded"], 1)
            self.assertEqual(
                fake_hist["vagas"]["1"]["pdf_download_url"],
                "https://drive.google.com/file/d/driveFileId987654321/view",
            )

        # Schema do example atualizado continua 100% válido
        self.assertEqual(schemas.validate_schema(self.perfil, "perfil_busca.schema.json"), [])


class TestExplainableScoringAndReport(unittest.TestCase):
    def setUp(self) -> None:
        self.perfil = json.loads(PERFIL_EXAMPLE_PATH.read_text(encoding="utf-8"))
        self.cv_cfg = json.loads(CV_EXAMPLE_PATH.read_text(encoding="utf-8"))

    def test_scoring_explainable_idempotent_obs_and_enriched_report(self) -> None:
        feedback = {
            "rejeicoes": [
                {"empresa": "Alfa Corp", "cargo": "Analista B2B", "motivo_rejeicao": "Inglês fluente exigido"},
                {"empresa": "Beta Corp", "cargo": "Analista Comercial", "motivo_rejeicao": "Inglês fluente"},
            ]
        }
        fb_rules = scoring.extract_feedback_rules(feedback)
        vaga = {
            "Nome da Empresa": "Alfa Corp S/A",
            "Cargo": "Analista de Dados",
            "Localidade / Modelo": "São Paulo, SP (Híbrido)",
            "Descrição Resumida": "Atuação com Power BI, SQL, SAP e Inglês fluente obrigatório.",
        }
        bd = scoring.score_job(vaga, self.perfil, cv_cfg=self.cv_cfg, feedback_rules=fb_rules)
        self.assertIn("SAP", bd.missing_skills)
        self.assertIn("Inglês avançado/fluente", bd.missing_skills)
        self.assertIn("empresa_rejeitada(-15)", bd.penalties)
        self.assertTrue(bd.obs_fragment.startswith("[Score "))

        merged1 = scoring.merge_score_observation("Nota existente.", bd.obs_fragment)
        merged2 = scoring.merge_score_observation(merged1, "[Score 91% | Match: SQL]")
        self.assertEqual(merged2.count("[Score "), 1)
        self.assertIn("Nota existente.", merged2)

        # Relatório diário enriquecido com Top Vagas Externas + Saúde dos Conectores + Fila Pendente
        md = send_report.build_markdown(
            [
                {"Status": "Não Aplicado (Externo)", "Compatibilidade (%)": 62, "Origem": "Sólides", "Nome da Empresa": "Emp Low", "Cargo": "C1", "Link da Vaga": "https://solides.com/1"},
                {"Status": "Não Aplicado (Externo)", "Compatibilidade (%)": 94, "Origem": "Gupy", "Nome da Empresa": "Emp Top", "Cargo": "C2", "Link da Vaga": "https://emp.gupy.io/2"},
            ],
            "01/12/2026",
            "Maria",
            latest_run={"metrics": {"connectors": {"gupy_portal": {"status": "ok", "raw": 12, "duration_ms": 420}}}},
            total_pending_queue=7,
        )
        self.assertIn("Fila Pendente Acumulada:** 7", md)
        self.assertIn("Top Vagas Externas", md)
        self.assertIn("Emp Top", md)
        self.assertIn("Saúde dos Conectores", md)
        self.assertIn("gupy_portal", md)

        # Subcomando metrics via CLI
        out_cli = io.StringIO()
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            with patch.object(common, "PROFILE_DIR", tmp), patch.object(
                common, "PLANILHAS_DIR", tmp
            ), patch.object(common, "DB_PATH", tmp / "vagas.db"), patch.object(
                tracker, "HISTORICO_PATH", tmp / "historico_vagas.json"
            ), patch.object(tracker, "DB_PATH", tmp / "vagas.db"), patch("sys.stdout", out_cli):
                cli.main(["metrics", "--json"])
        cli_metrics = json.loads(out_cli.getvalue())
        self.assertIn("summary", cli_metrics)


if __name__ == "__main__":
    unittest.main()
