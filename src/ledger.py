import json
import os
import sqlite3
import time
from pathlib import Path

from util import PROJECT_ROOT, STATE_ROOT, host_worker_id, stable_hash, utc_now

SCHEMA_VERSION = 1


def connect(root: Path = PROJECT_ROOT) -> sqlite3.Connection:
    db = root / "state" / "ledger.sqlite3"
    db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db), timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    migrate(conn)
    return conn


def migrate(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS meta (
          key TEXT PRIMARY KEY,
          value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS jobs (
          job_key TEXT PRIMARY KEY,
          job_type TEXT NOT NULL,
          status TEXT NOT NULL CHECK(status IN ('queued','leased','running','complete','failed','blocked','cancelled')),
          priority INTEGER NOT NULL DEFAULT 100,
          depends_on TEXT NOT NULL DEFAULT '[]',
          config_json TEXT NOT NULL,
          input_hash TEXT NOT NULL,
          output_hash TEXT,
          counts_json TEXT NOT NULL DEFAULT '{}',
          quality_json TEXT NOT NULL DEFAULT '{}',
          attempt INTEGER NOT NULL DEFAULT 0,
          max_attempts INTEGER NOT NULL DEFAULT 3,
          worker TEXT,
          lease_until REAL,
          heartbeat_at REAL,
          error TEXT,
          created_at TEXT NOT NULL,
          updated_at TEXT NOT NULL,
          completed_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_jobs_status_priority ON jobs(status, priority, created_at);
        CREATE TABLE IF NOT EXISTS events (
          event_id INTEGER PRIMARY KEY AUTOINCREMENT,
          ts TEXT NOT NULL,
          job_key TEXT,
          level TEXT NOT NULL,
          event_type TEXT NOT NULL,
          payload_json TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS decisions_index (
          decision_id TEXT PRIMARY KEY,
          episode_id TEXT NOT NULL,
          split TEXT,
          grade TEXT,
          family TEXT,
          primary_origin TEXT,
          dedup_hash TEXT NOT NULL,
          frame_hash TEXT,
          target_hash TEXT,
          goal_hash TEXT,
          leakage_group TEXT,
          task_seed INTEGER,
          path TEXT NOT NULL,
          export_eligible INTEGER NOT NULL DEFAULT 0,
          op TEXT,
          template_key TEXT,
          app_family TEXT,
          skill TEXT,
          difficulty INTEGER,
          target_size_bucket TEXT,
          modality TEXT,
          history_bucket TEXT,
          loading_behavior TEXT,
          correction_type TEXT,
          language TEXT,
          created_at TEXT NOT NULL
        );
        CREATE UNIQUE INDEX IF NOT EXISTS idx_decisions_dedup ON decisions_index(dedup_hash);
        CREATE INDEX IF NOT EXISTS idx_decisions_split ON decisions_index(split);
        CREATE TABLE IF NOT EXISTS coordinator (
          name TEXT PRIMARY KEY,
          owner TEXT NOT NULL,
          lease_until REAL NOT NULL,
          heartbeat_at REAL NOT NULL,
          state TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS episode_scan_state (
          episode_path TEXT PRIMARY KEY,
          episode_mtime REAL NOT NULL,
          decisions_mtime REAL NOT NULL,
          decisions_size INTEGER NOT NULL,
          scanned_at TEXT NOT NULL,
          record_count INTEGER NOT NULL,
          valid_count INTEGER NOT NULL,
          invalid_count INTEGER NOT NULL,
          status TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS exported_decisions (
          decision_id TEXT PRIMARY KEY,
          split TEXT NOT NULL,
          shard_file TEXT NOT NULL,
          exported_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_exported_split ON exported_decisions(split);
        CREATE TABLE IF NOT EXISTS export_media (
          image TEXT PRIMARY KEY,
          file TEXT NOT NULL,
          sha256 TEXT NOT NULL,
          exported_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS export_builder (
          split TEXT PRIMARY KEY,
          current_shard TEXT NOT NULL,
          row_count INTEGER NOT NULL,
          shard_index INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS export_shards (
          shard_file TEXT PRIMARY KEY,
          split TEXT NOT NULL,
          rows INTEGER NOT NULL,
          sha256 TEXT NOT NULL,
          parquet_file TEXT,
          parquet_sha256 TEXT,
          created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS split_overrides (
          leakage_group TEXT PRIMARY KEY,
          chosen_split TEXT NOT NULL,
          reason TEXT NOT NULL,
          created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_export_shards_split ON export_shards(split);
        """
    )
    try:
        conn.execute("ALTER TABLE decisions_index ADD COLUMN goal_hash TEXT")
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute("ALTER TABLE decisions_index ADD COLUMN leakage_group TEXT")
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute("ALTER TABLE decisions_index ADD COLUMN task_seed INTEGER")
    except sqlite3.OperationalError:
        pass
    existing = {r["name"] for r in conn.execute("PRAGMA table_info(decisions_index)")}
    for name, typ in {
        "op": "TEXT", "template_key": "TEXT", "app_family": "TEXT", "skill": "TEXT", "difficulty": "INTEGER",
        "target_size_bucket": "TEXT", "modality": "TEXT", "history_bucket": "TEXT", "loading_behavior": "TEXT",
        "correction_type": "TEXT", "language": "TEXT",
    }.items():
        if name not in existing:
            try:
                conn.execute(f"ALTER TABLE decisions_index ADD COLUMN {name} {typ}")
            except sqlite3.OperationalError:
                pass
    conn.execute("CREATE INDEX IF NOT EXISTS idx_decisions_template ON decisions_index(template_key)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_decisions_skill ON decisions_index(skill)")
    conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('schema_version',?)", (str(SCHEMA_VERSION),))


def log_event(conn, event_type: str, payload=None, job_key=None, level="info") -> None:
    conn.execute(
        "INSERT INTO events(ts,job_key,level,event_type,payload_json) VALUES(?,?,?,?,?)",
        (utc_now(), job_key, level, event_type, json.dumps(payload or {}, sort_keys=True)),
    )


def enqueue(conn, job_type: str, config: dict, priority=100, depends_on=None, max_attempts=3) -> str:
    material = {"job_type": job_type, "config": config, "depends_on": depends_on or [], "version": SCHEMA_VERSION}
    key = stable_hash(material)[:32]
    now = utc_now()
    conn.execute("BEGIN IMMEDIATE")
    try:
        existing = conn.execute("SELECT job_key,status FROM jobs WHERE job_key=?", (key,)).fetchone()
        if existing:
            conn.execute("COMMIT")
            return key
        conn.execute(
            """INSERT INTO jobs(job_key,job_type,status,priority,depends_on,config_json,input_hash,max_attempts,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (key, job_type, "queued", priority, json.dumps(depends_on or []), json.dumps(config, sort_keys=True), stable_hash(material), max_attempts, now, now),
        )
        log_event(conn, "job_enqueued", {"job_type": job_type, "config": config}, key)
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return key


def dependencies_complete(conn, depends_on) -> bool:
    for dep in depends_on or []:
        row = conn.execute("SELECT status FROM jobs WHERE job_key=?", (dep,)).fetchone()
        if not row or row["status"] != "complete":
            return False
    return True


def reclaim_expired(conn) -> int:
    now = time.time()
    rows = conn.execute("SELECT job_key,attempt,max_attempts FROM jobs WHERE status IN ('leased','running') AND lease_until < ?", (now,)).fetchall()
    count = 0
    for row in rows:
        status = "queued" if row["attempt"] < row["max_attempts"] else "failed"
        conn.execute(
            "UPDATE jobs SET status=?, worker=NULL, lease_until=NULL, updated_at=? WHERE job_key=?",
            (status, utc_now(), row["job_key"]),
        )
        log_event(conn, "job_reclaimed", {"status": status}, row["job_key"], "warning")
        count += 1
    return count


def lease_next(conn, worker=None, lease_seconds=120):
    worker = worker or host_worker_id()
    reclaim_expired(conn)
    conn.execute("BEGIN IMMEDIATE")
    try:
        rows = conn.execute(
            "SELECT * FROM jobs WHERE status='queued' ORDER BY priority ASC, created_at ASC LIMIT 20"
        ).fetchall()
        selected = None
        for row in rows:
            if dependencies_complete(conn, json.loads(row["depends_on"])):
                selected = row
                break
        if not selected:
            conn.execute("COMMIT")
            return None
        now = time.time()
        conn.execute(
            """UPDATE jobs SET status='leased', worker=?, lease_until=?, heartbeat_at=?, attempt=attempt+1, updated_at=?, error=NULL
               WHERE job_key=? AND status='queued'""",
            (worker, now + lease_seconds, now, utc_now(), selected["job_key"]),
        )
        log_event(conn, "job_leased", {"worker": worker, "attempt": selected["attempt"] + 1}, selected["job_key"])
        conn.execute("COMMIT")
        return conn.execute("SELECT * FROM jobs WHERE job_key=?", (selected["job_key"],)).fetchone()
    except Exception:
        conn.execute("ROLLBACK")
        raise


def runnable_jobs(conn, limit=500):
    reclaim_expired(conn)
    rows = conn.execute(
        "SELECT * FROM jobs WHERE status='queued' ORDER BY priority ASC, created_at ASC LIMIT ?",
        (limit,),
    ).fetchall()
    return [row for row in rows if dependencies_complete(conn, json.loads(row["depends_on"]))]


def lease_job(conn, job_key, worker=None, lease_seconds=120):
    worker = worker or host_worker_id()
    now = time.time()
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute("SELECT * FROM jobs WHERE job_key=? AND status='queued'", (job_key,)).fetchone()
        if not row or not dependencies_complete(conn, json.loads(row["depends_on"])):
            conn.execute("COMMIT")
            return None
        conn.execute(
            """UPDATE jobs SET status='leased', worker=?, lease_until=?, heartbeat_at=?, attempt=attempt+1, updated_at=?, error=NULL
               WHERE job_key=? AND status='queued'""",
            (worker, now + lease_seconds, now, utc_now(), job_key),
        )
        log_event(conn, "job_leased", {"worker": worker, "attempt": row["attempt"] + 1}, job_key)
        conn.execute("COMMIT")
        return conn.execute("SELECT * FROM jobs WHERE job_key=?", (job_key,)).fetchone()
    except Exception:
        conn.execute("ROLLBACK")
        raise


def heartbeat(conn, job_key: str, worker: str, lease_seconds=120) -> None:
    now = time.time()
    conn.execute(
        "UPDATE jobs SET heartbeat_at=?, lease_until=?, updated_at=? WHERE job_key=? AND worker=?",
        (now, now + lease_seconds, utc_now(), job_key, worker),
    )


def complete_job(conn, job_key: str, output_hash=None, counts=None, quality=None) -> None:
    conn.execute(
        """UPDATE jobs SET status='complete', output_hash=?, counts_json=?, quality_json=?, completed_at=?, updated_at=?, worker=NULL, lease_until=NULL
           WHERE job_key=?""",
        (output_hash, json.dumps(counts or {}, sort_keys=True), json.dumps(quality or {}, sort_keys=True), utc_now(), utc_now(), job_key),
    )
    log_event(conn, "job_complete", {"output_hash": output_hash, "counts": counts or {}, "quality": quality or {}}, job_key)


def fail_job(conn, job_key: str, error: str, retry: bool = False) -> None:
    row = conn.execute("SELECT attempt,max_attempts FROM jobs WHERE job_key=?", (job_key,)).fetchone()
    status = "queued" if retry and row and row["attempt"] < row["max_attempts"] else "failed"
    conn.execute(
        "UPDATE jobs SET status=?, error=?, updated_at=?, worker=NULL, lease_until=NULL WHERE job_key=?",
        (status, error[-4000:], utc_now(), job_key),
    )
    log_event(conn, "job_failed", {"error": error[-4000:], "retry": status == "queued"}, job_key, "error")


def job_status_counts(conn) -> dict:
    rows = conn.execute("SELECT status,COUNT(*) AS n FROM jobs GROUP BY status").fetchall()
    return {r["status"]: r["n"] for r in rows}


def acquire_coordinator(conn, name="slipstream-main", lease_seconds=90, state="RUNNING") -> bool:
    owner = host_worker_id()
    now = time.time()
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute("SELECT * FROM coordinator WHERE name=?", (name,)).fetchone()
        if row and row["lease_until"] > now and row["owner"] != owner:
            conn.execute("COMMIT")
            return False
        conn.execute(
            "INSERT OR REPLACE INTO coordinator(name,owner,lease_until,heartbeat_at,state) VALUES(?,?,?,?,?)",
            (name, owner, now + lease_seconds, now, state),
        )
        log_event(conn, "coordinator_acquired", {"owner": owner, "name": name})
        conn.execute("COMMIT")
        return True
    except Exception:
        conn.execute("ROLLBACK")
        raise


def renew_coordinator(conn, name="slipstream-main", lease_seconds=90, state="RUNNING") -> None:
    owner = host_worker_id()
    now = time.time()
    conn.execute(
        "UPDATE coordinator SET lease_until=?, heartbeat_at=?, state=? WHERE name=? AND owner=?",
        (now + lease_seconds, now, state, name, owner),
    )


def release_coordinator(conn, name="slipstream-main") -> None:
    owner = host_worker_id()
    conn.execute("DELETE FROM coordinator WHERE name=? AND owner=?", (name, owner))
    log_event(conn, "coordinator_released", {"owner": owner, "name": name})
