#!/usr/bin/env python3
"""Camada de persistência SQLite em modo WAL para vagas, execuções e caches."""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import shutil
import sqlite3
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import common

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS jobs (
    job_id      TEXT PRIMARY KEY,
    data_json   TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT '',
    data_coleta TEXT NOT NULL DEFAULT '',
    origem      TEXT NOT NULL DEFAULT '',
    frente      TEXT NOT NULL DEFAULT '',
    empresa     TEXT NOT NULL DEFAULT '',
    cargo       TEXT NOT NULL DEFAULT '',
    estagio     TEXT NOT NULL DEFAULT '',
    updated_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_jobs_data   ON jobs(data_coleta);
CREATE INDEX IF NOT EXISTS idx_jobs_origem ON jobs(origem);

CREATE TABLE IF NOT EXISTS runs (
    run_id          TEXT PRIMARY KEY,
    started_at      TEXT NOT NULL,
    finished_at     TEXT,
    stage           TEXT NOT NULL,
    status          TEXT NOT NULL,
    checkpoint_json TEXT NOT NULL DEFAULT '{}',
    metrics_json    TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_runs_stage_started ON runs(stage, started_at DESC);

CREATE TABLE IF NOT EXISTS company_cache (
    company_key TEXT PRIMARY KEY,
    site_url    TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    ttl_seconds INTEGER NOT NULL DEFAULT 2592000
);

CREATE TABLE IF NOT EXISTS liveness_cache (
    url         TEXT PRIMARY KEY,
    status      TEXT NOT NULL,
    reason      TEXT NOT NULL DEFAULT '',
    checked_at  TEXT NOT NULL,
    ttl_seconds INTEGER NOT NULL DEFAULT 43200
);
"""


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def resolve_db_path(historico_path: Path | None = None, perfil: dict | None = None) -> Path:
    """Resolve o caminho do banco SQLite respeitando overrides de teste e perfis."""
    if historico_path is not None and historico_path != common.HISTORICO_PATH:
        return historico_path.with_name("vagas.db")
    if perfil is not None:
        return common.resolve_profile_file(perfil, "db_sqlite", common.DB_PATH)
    return common.DB_PATH


@contextlib.contextmanager
def open_connection(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Abre conexão SQLite em modo WAL e garante fechamento explícito."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.closing(sqlite3.connect(str(db_path), timeout=5.0)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        conn.execute("PRAGMA busy_timeout = 5000;")
        conn.execute("PRAGMA foreign_keys = ON;")
        yield conn


def init_db(db_path: Path) -> None:
    """Inicializa as tabelas e índices SQLite e garante migração retrocompatível de colunas."""
    with open_connection(db_path) as conn:
        with conn:
            conn.executescript(SCHEMA_SQL)
            cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(jobs);").fetchall()}
            if "estagio" not in cols:
                conn.execute("ALTER TABLE jobs ADD COLUMN estagio TEXT NOT NULL DEFAULT '';")


def _job_columns_from_row(job_id: str, row: dict[str, Any], updated_at: str) -> tuple[str, ...]:
    row_copy = dict(row)
    row_copy["job_id"] = job_id
    estagio_val = str(row_copy.get("Estágio") or row_copy.get("estagio") or "").strip()
    if estagio_val or "Estágio" in row_copy:
        row_copy["Estágio"] = estagio_val
    return (
        job_id,
        json.dumps(row_copy, ensure_ascii=False),
        str(row_copy.get("Status") or ""),
        str(row_copy.get("Data") or ""),
        str(row_copy.get("Origem") or ""),
        str(row_copy.get("Frente") or ""),
        str(row_copy.get("Nome da Empresa") or ""),
        str(row_copy.get("Cargo") or ""),
        estagio_val,
        updated_at,
    )


def migrate_from_json_if_needed(db_path: Path, json_path: Path | None) -> bool:
    """Migra automaticamente historico_vagas.json legado para SQLite WAL se jobs estiver vazia."""
    if json_path is None or not json_path.exists():
        init_db(db_path)
        return False

    init_db(db_path)
    with open_connection(db_path) as conn:
        cur = conn.execute("SELECT COUNT(*) AS cnt FROM jobs;")
        count = int(cur.fetchone()["cnt"])
        if count > 0:
            return False

        try:
            payload = json.loads(json_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return False

        vagas = payload.get("vagas") if isinstance(payload, dict) else None
        if not isinstance(vagas, dict) or not vagas:
            return False

        updated_at = str(payload.get("updated_at") or _now_iso())
        records = [
            _job_columns_from_row(str(jid), row, updated_at)
            for jid, row in vagas.items()
            if isinstance(row, dict)
        ]
        if records:
            with conn:
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO jobs
                    (job_id, data_json, status, data_coleta, origem, frente, empresa, cargo, estagio, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    records,
                )
        bak_path = Path(f"{json_path}.bak")
        if not bak_path.exists():
            shutil.copy2(json_path, bak_path)
        return True


def load_all_jobs(db_path: Path, legacy_json_path: Path | None = None) -> dict[str, Any]:
    """Carrega todas as vagas do SQLite no formato legado {'updated_at', 'vagas'}."""
    migrate_from_json_if_needed(db_path, legacy_json_path)
    with open_connection(db_path) as conn:
        rows = conn.execute("SELECT job_id, data_json, estagio, updated_at FROM jobs;").fetchall()
        vagas: dict[str, dict[str, Any]] = {}
        latest_ts = ""
        for rec in rows:
            jid = str(rec["job_id"])
            try:
                parsed = json.loads(rec["data_json"])
            except json.JSONDecodeError:
                parsed = {}
            if isinstance(parsed, dict):
                parsed["job_id"] = jid
                est_col = str(rec["estagio"] or "").strip()
                if not str(parsed.get("Estágio") or "").strip():
                    parsed["Estágio"] = est_col
                vagas[jid] = parsed
            ts = str(rec["updated_at"] or "")
            if ts > latest_ts:
                latest_ts = ts
    return {"updated_at": latest_ts or None, "vagas": vagas}


def save_all_jobs(data: dict[str, Any], db_path: Path) -> None:
    """Persiste o dicionário completo de vagas em uma transação SQLite atômica."""
    init_db(db_path)
    now = _now_iso()
    data["updated_at"] = now
    vagas = data.get("vagas") or {}
    records = [
        _job_columns_from_row(str(jid), row, now)
        for jid, row in vagas.items()
        if isinstance(row, dict)
    ]
    with open_connection(db_path) as conn:
        with conn:
            conn.execute("DELETE FROM jobs;")
            if records:
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO jobs
                    (job_id, data_json, status, data_coleta, origem, frente, empresa, cargo, estagio, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    records,
                )


def upsert_jobs(rows: dict[str, dict[str, Any]], db_path: Path) -> None:
    """Insere ou atualiza um subconjunto de vagas sem reescrever a tabela inteira."""
    if not rows:
        return
    init_db(db_path)
    now = _now_iso()
    records = [_job_columns_from_row(str(jid), row, now) for jid, row in rows.items()]
    with open_connection(db_path) as conn:
        with conn:
            conn.executemany(
                """
                INSERT OR REPLACE INTO jobs
                (job_id, data_json, status, data_coleta, origem, frente, empresa, cargo, estagio, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                records,
            )


def _is_not_expired(ts_iso: str, ttl_seconds: int) -> bool:
    if ttl_seconds <= 0:
        return True
    try:
        parsed = dt.datetime.fromisoformat(ts_iso)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        age = (dt.datetime.now(dt.timezone.utc) - parsed).total_seconds()
        return age <= ttl_seconds
    except ValueError:
        return False


def get_company_cache(db_path: Path) -> dict[str, str]:
    """Retorna mapa {company_key: site_url} das entradas válidas em cache."""
    init_db(db_path)
    out: dict[str, str] = {}
    with open_connection(db_path) as conn:
        rows = conn.execute("SELECT company_key, site_url, updated_at, ttl_seconds FROM company_cache;").fetchall()
        for r in rows:
            if _is_not_expired(str(r["updated_at"]), int(r["ttl_seconds"] or 0)):
                out[str(r["company_key"])] = str(r["site_url"])
    return out


def put_company_cache(
    entries: dict[str, str],
    db_path: Path,
    ttl_seconds: int = 2592000,
) -> int:
    """Persiste entradas válidas {company_key: site_url} no company_cache."""
    cleaned: list[tuple[str, str, str, int]] = []
    now = _now_iso()
    for key, url in entries.items():
        k = str(key or "").strip().lower()
        u = str(url or "").strip()
        if not k or not u or u.lower() in ("nao informado", "não informado"):
            continue
        if not u.startswith(("http://", "https://")):
            continue
        cleaned.append((k, u, now, int(ttl_seconds)))
    if not cleaned:
        return 0
    init_db(db_path)
    with open_connection(db_path) as conn:
        with conn:
            conn.executemany(
                """
                INSERT OR REPLACE INTO company_cache (company_key, site_url, updated_at, ttl_seconds)
                VALUES (?, ?, ?, ?)
                """,
                cleaned,
            )
    return len(cleaned)


def get_liveness_cached(url: str, db_path: Path) -> tuple[str, str] | None:
    """Retorna (status, reason) se a URL possuir cache ainda válido."""
    u = str(url or "").strip()
    if not u:
        return None
    init_db(db_path)
    with open_connection(db_path) as conn:
        row = conn.execute(
            "SELECT status, reason, checked_at, ttl_seconds FROM liveness_cache WHERE url = ?;",
            (u,),
        ).fetchone()
    if not row:
        return None
    if not _is_not_expired(str(row["checked_at"]), int(row["ttl_seconds"] or 0)):
        return None
    return str(row["status"]), str(row["reason"] or "")


def put_liveness_cached(
    url: str,
    status: str,
    reason: str,
    db_path: Path,
    ttl_seconds: int = 43200,
) -> None:
    """Grava resultado de liveness no cache com TTL configurável."""
    u = str(url or "").strip()
    if not u:
        return
    init_db(db_path)
    with open_connection(db_path) as conn:
        with conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO liveness_cache (url, status, reason, checked_at, ttl_seconds)
                VALUES (?, ?, ?, ?, ?)
                """,
                (u, str(status), common.redact_secrets(str(reason)), _now_iso(), int(ttl_seconds)),
            )


def _sanitize_for_storage(obj: Any) -> Any:
    """Aplica redação de segredos recursivamente em dicts/listas antes de persistir telemetria."""
    if isinstance(obj, str):
        return common.redact_secrets(obj)
    if isinstance(obj, list):
        return [_sanitize_for_storage(item) for item in obj]
    if isinstance(obj, dict):
        return {str(k): _sanitize_for_storage(v) for k, v in obj.items()}
    return obj


def start_run(stage: str, db_path: Path, checkpoint: dict[str, Any] | None = None) -> str:
    """Registra início de execução de etapa para checkpointing e telemetria."""
    init_db(db_path)
    run_id = f"{stage}_{dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%SZ')}_{uuid.uuid4().hex[:8]}"
    safe_cp = _sanitize_for_storage(checkpoint or {})
    with open_connection(db_path) as conn:
        with conn:
            conn.execute(
                """
                INSERT INTO runs (run_id, started_at, finished_at, stage, status, checkpoint_json, metrics_json)
                VALUES (?, ?, NULL, ?, 'running', ?, '{}')
                """,
                (run_id, _now_iso(), stage, json.dumps(safe_cp, ensure_ascii=False)),
            )
    return run_id


def get_resumable_run(stage: str, db_path: Path) -> dict[str, Any] | None:
    """Retorna a execução mais recente em estado 'running' ou 'partial' para --resume."""
    init_db(db_path)
    with open_connection(db_path) as conn:
        row = conn.execute(
            """
            SELECT run_id, started_at, finished_at, stage, status, checkpoint_json, metrics_json
            FROM runs
            WHERE stage = ? AND status IN ('running', 'partial')
            ORDER BY started_at DESC
            LIMIT 1;
            """,
            (stage,),
        ).fetchone()
    if not row:
        return None
    return {
        "run_id": str(row["run_id"]),
        "started_at": str(row["started_at"]),
        "finished_at": row["finished_at"],
        "stage": str(row["stage"]),
        "status": str(row["status"]),
        "checkpoint": json.loads(row["checkpoint_json"] or "{}"),
        "metrics": json.loads(row["metrics_json"] or "{}"),
    }


def update_run_checkpoint(run_id: str, checkpoint: dict[str, Any], db_path: Path) -> None:
    """Atualiza checkpoint incremental da execução em andamento."""
    init_db(db_path)
    safe_cp = _sanitize_for_storage(checkpoint)
    with open_connection(db_path) as conn:
        with conn:
            conn.execute(
                "UPDATE runs SET checkpoint_json = ? WHERE run_id = ?;",
                (json.dumps(safe_cp, ensure_ascii=False), run_id),
            )


def finish_run(
    run_id: str,
    status: str,
    metrics: dict[str, Any],
    db_path: Path,
    checkpoint: dict[str, Any] | None = None,
    export_jsonl: Path | None = None,
) -> None:
    """Finaliza execução com métricas sanitizadas e log opcional JSONL."""
    init_db(db_path)
    finished_at = _now_iso()
    safe_metrics = _sanitize_for_storage(metrics)
    metrics_str = json.dumps(safe_metrics, ensure_ascii=False)
    with open_connection(db_path) as conn:
        with conn:
            if checkpoint is not None:
                safe_cp = _sanitize_for_storage(checkpoint)
                conn.execute(
                    """
                    UPDATE runs
                    SET finished_at = ?, status = ?, checkpoint_json = ?, metrics_json = ?
                    WHERE run_id = ?;
                    """,
                    (finished_at, status, json.dumps(safe_cp, ensure_ascii=False), metrics_str, run_id),
                )
            else:
                conn.execute(
                    "UPDATE runs SET finished_at = ?, status = ?, metrics_json = ? WHERE run_id = ?;",
                    (finished_at, status, metrics_str, run_id),
                )
        row = conn.execute(
            "SELECT run_id, started_at, finished_at, stage, status, metrics_json FROM runs WHERE run_id = ?;",
            (run_id,),
        ).fetchone()
    if export_jsonl is not None and row is not None:
        export_jsonl.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "run_id": str(row["run_id"]),
            "started_at": str(row["started_at"]),
            "finished_at": str(row["finished_at"] or ""),
            "stage": str(row["stage"]),
            "status": str(row["status"]),
            "metrics": json.loads(row["metrics_json"] or "{}"),
        }
        with export_jsonl.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def get_latest_runs(db_path: Path, stage: str | None = None, limit: int = 10) -> list[dict[str, Any]]:
    """Lista execuções recentes para observabilidade e métricas."""
    if not db_path.exists():
        return []
    init_db(db_path)
    with open_connection(db_path) as conn:
        if stage:
            rows = conn.execute(
                """
                SELECT run_id, started_at, finished_at, stage, status, checkpoint_json, metrics_json
                FROM runs WHERE stage = ? ORDER BY started_at DESC LIMIT ?;
                """,
                (stage, int(limit)),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT run_id, started_at, finished_at, stage, status, checkpoint_json, metrics_json
                FROM runs ORDER BY started_at DESC LIMIT ?;
                """,
                (int(limit),),
            ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        out.append({
            "run_id": str(row["run_id"]),
            "started_at": str(row["started_at"]),
            "finished_at": row["finished_at"],
            "stage": str(row["stage"]),
            "status": str(row["status"]),
            "checkpoint": json.loads(row["checkpoint_json"] or "{}"),
            "metrics": json.loads(row["metrics_json"] or "{}"),
        })
    return out
