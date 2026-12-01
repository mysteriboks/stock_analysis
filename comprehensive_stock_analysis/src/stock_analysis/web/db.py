"""SQLite persistence for the local single-user app.

One database file (``data/app.db``, WAL mode) holds every bit of app *state*
that must outlive a process: the watchlist, the job queue/history, per-run
recommendation snapshots, the alert log, user-defined alert rules, and a small
key/value settings store. Report *content* stays on the filesystem — this DB
only holds index/state.

Connections are opened per call (never shared across threads) so the worker
thread and the asyncio event loop can both touch the DB safely; WAL mode keeps
their reads/writes from blocking each other.
"""

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..config.settings import settings

_initialized: bool = False


def _db_path() -> Path:
    return Path(settings.data_output_dir) / "app.db"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class _ClosingConnection(sqlite3.Connection):
    """sqlite3.Connection whose ``with`` block also closes the connection.

    A plain ``with conn:`` only commits/rolls back — it leaves the connection
    open until GC, which leaked one connection per DB call (the source of the
    ResourceWarning flood in the test suite). Closing here is safe for every
    caller because every call site already wraps the connection in ``with``.
    """

    def __exit__(self, exc_type, exc, tb):
        try:
            return super().__exit__(exc_type, exc, tb)
        finally:
            self.close()


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(_db_path(), timeout=10, factory=_ClosingConnection)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
    except Exception:
        conn.close()
        raise
    return conn


_SCHEMA = """
CREATE TABLE IF NOT EXISTS watchlist (
    symbol   TEXT PRIMARY KEY,
    added_at TEXT NOT NULL,
    notes    TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS jobs (
    id            TEXT PRIMARY KEY,
    symbol        TEXT NOT NULL,
    depth         TEXT NOT NULL,
    asset_type    TEXT NOT NULL,
    use_cache     INTEGER NOT NULL DEFAULT 1,
    resume        INTEGER NOT NULL DEFAULT 0,
    origin        TEXT NOT NULL DEFAULT 'manual',
    state         TEXT NOT NULL DEFAULT 'queued',
    stage         TEXT,
    error         TEXT,
    company_name  TEXT,
    progress      REAL DEFAULT 0.0,
    llm_calls     INTEGER DEFAULT 0,
    total_tokens  INTEGER DEFAULT 0,
    created_at    TEXT NOT NULL,
    started_at    TEXT,
    finished_at   TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_state   ON jobs(state);
CREATE INDEX IF NOT EXISTS idx_jobs_created ON jobs(created_at);
CREATE TABLE IF NOT EXISTS rec_history (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol         TEXT NOT NULL,
    recorded_at    TEXT NOT NULL,
    recommendation TEXT,
    target_price   REAL,
    stop_loss      REAL,
    confidence     REAL,
    price_at_rec   REAL,
    UNIQUE(symbol, recorded_at)
);
CREATE INDEX IF NOT EXISTS idx_rec_symbol ON rec_history(symbol);
CREATE TABLE IF NOT EXISTS alerts_log (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol             TEXT NOT NULL,
    fired_at           TEXT NOT NULL,
    reason             TEXT NOT NULL,
    old_recommendation TEXT,
    new_recommendation TEXT,
    old_confidence     REAL,
    new_confidence     REAL
);
CREATE INDEX IF NOT EXISTS idx_alerts_fired ON alerts_log(fired_at);
CREATE TABLE IF NOT EXISTS settings_kv (
    key   TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS schedules (
    id            TEXT PRIMARY KEY,
    target        TEXT NOT NULL,               -- 'watchlist' or a specific symbol
    cron_expr     TEXT NOT NULL,                -- 5-field cron, e.g. "0 18 * * 1-5"
    depth         TEXT NOT NULL DEFAULT 'standard',
    use_cache     INTEGER NOT NULL DEFAULT 0,
    monitor_only  INTEGER NOT NULL DEFAULT 0,   -- data-only refresh;
                                                  -- skips the LLM pipeline
    enabled       INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL,
    last_run_at   TEXT,
    last_result   TEXT
);
CREATE TABLE IF NOT EXISTS rules (
    id            TEXT PRIMARY KEY,
    symbol        TEXT NOT NULL,
    rule_type     TEXT NOT NULL,   -- price_above|price_below|pct_move_day
                                    -- |target_price_hit|stop_loss_hit
                                    -- |recommendation_changed|confidence_dropped
                                    -- |earnings_within_days
    threshold     REAL,
    cooldown_min  INTEGER NOT NULL DEFAULT 60,
    enabled       INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL,
    last_fired_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_rules_symbol ON rules(symbol);
CREATE TABLE IF NOT EXISTS transactions (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol     TEXT NOT NULL,
    side       TEXT NOT NULL,      -- 'buy' or 'sell'
    qty        REAL NOT NULL,
    price      REAL NOT NULL,
    fees       REAL NOT NULL DEFAULT 0,
    date       TEXT NOT NULL,      -- transaction date (ISO), not created_at
    note       TEXT DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_transactions_symbol ON transactions(symbol);
CREATE TABLE IF NOT EXISTS scoring_models (
    id             TEXT PRIMARY KEY,
    name           TEXT NOT NULL UNIQUE,
    description    TEXT DEFAULT '',
    method         TEXT NOT NULL,
    sector_neutral INTEGER NOT NULL DEFAULT 0,
    missing_policy TEXT NOT NULL DEFAULT 'renormalize',
    factors_json   TEXT NOT NULL,
    filters_json   TEXT NOT NULL DEFAULT '[]',
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL
);
"""


def init_db() -> None:
    """Create all tables if they do not exist (idempotent)."""
    global _initialized
    if _initialized:
        return
    _db_path().parent.mkdir(parents=True, exist_ok=True)
    with _connect() as conn:
        conn.executescript(_SCHEMA)
        # Existing installations predate the resume flag. SQLite has no
        # ADD COLUMN IF NOT EXISTS on supported versions, so inspect first.
        job_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(jobs)").fetchall()
        }
        if "resume" not in job_columns:
            conn.execute(
                "ALTER TABLE jobs ADD COLUMN resume INTEGER NOT NULL DEFAULT 0"
            )
        conn.commit()
    _import_legacy_watchlist()
    _initialized = True


def _import_legacy_watchlist() -> None:
    """One-time migration of a pre-consolidation ``watchlist.db`` into app.db.

    Best-effort: if the legacy file exists and the new watchlist table is
    empty, copy its rows across so a user's saved symbols survive the switch.
    """
    legacy = _db_path().parent / "watchlist.db"
    if not legacy.exists() or legacy == _db_path():
        return
    try:
        with _connect() as conn:
            if conn.execute("SELECT 1 FROM watchlist LIMIT 1").fetchone():
                return  # already populated — don't clobber
            src = sqlite3.connect(legacy, timeout=10)
            try:
                src.row_factory = sqlite3.Row
                rows = src.execute(
                    "SELECT symbol, added_at, notes FROM watchlist"
                ).fetchall()
            finally:
                src.close()
            for r in rows:
                conn.execute(
                    "INSERT OR IGNORE INTO watchlist "
                    "(symbol, added_at, notes) VALUES (?, ?, ?)",
                    (r["symbol"], r["added_at"], r["notes"]),
                )
            conn.commit()
    except sqlite3.Error:
        pass  # legacy import is best-effort; never block startup


def _ensure() -> None:
    if not _initialized:
        init_db()


# ── Watchlist ────────────────────────────────────────────────────────────────
def add_symbol(symbol: str, notes: str = "") -> bool:
    """Insert *symbol*. Returns True if newly inserted, False if it existed."""
    _ensure()
    with _connect() as conn:
        cursor = conn.execute(
            "INSERT OR IGNORE INTO watchlist "
            "(symbol, added_at, notes) VALUES (?, ?, ?)",
            (symbol, _now_iso(), notes),
        )
        conn.commit()
        return cursor.rowcount == 1


def remove_symbol(symbol: str) -> bool:
    """Delete *symbol*. Returns True if it was present."""
    _ensure()
    with _connect() as conn:
        cursor = conn.execute("DELETE FROM watchlist WHERE symbol = ?", (symbol,))
        conn.commit()
        return cursor.rowcount == 1


def list_symbols() -> List[Dict[str, str]]:
    """Return all watchlist entries, newest first."""
    _ensure()
    with _connect() as conn:
        rows = conn.execute(
            "SELECT symbol, added_at, notes FROM watchlist ORDER BY added_at DESC"
        ).fetchall()
    return [dict(row) for row in rows]


def symbol_exists(symbol: str) -> bool:
    _ensure()
    with _connect() as conn:
        row = conn.execute(
            "SELECT 1 FROM watchlist WHERE symbol = ?", (symbol,)
        ).fetchone()
    return row is not None


# ── Jobs ─────────────────────────────────────────────────────────────────────
def upsert_job(job: Dict[str, Any]) -> None:
    """Insert or update a job row from a plain dict (best-effort persistence)."""
    _ensure()
    cols = (
        "id",
        "symbol",
        "depth",
        "asset_type",
        "use_cache",
        "resume",
        "origin",
        "state",
        "stage",
        "error",
        "company_name",
        "progress",
        "llm_calls",
        "total_tokens",
        "created_at",
        "started_at",
        "finished_at",
    )
    values = [job.get(c, 0) if c == "resume" else job.get(c) for c in cols]
    placeholders = ", ".join("?" for _ in cols)
    updates = ", ".join(f"{c}=excluded.{c}" for c in cols if c != "id")
    with _connect() as conn:
        conn.execute(
            f"INSERT INTO jobs ({', '.join(cols)}) VALUES ({placeholders}) "
            f"ON CONFLICT(id) DO UPDATE SET {updates}",
            values,
        )
        conn.commit()


def list_jobs(limit: int = 50) -> List[Dict[str, Any]]:
    _ensure()
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


def queued_jobs() -> List[Dict[str, Any]]:
    """Jobs still queued at startup — candidates to resume, oldest first."""
    _ensure()
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM jobs WHERE state = 'queued' ORDER BY created_at ASC"
        ).fetchall()
    return [dict(r) for r in rows]


def scheduled_llm_calls_today() -> int:
    """Total llm_calls spent by scheduled-origin jobs today (UTC) — the input
    to the daily_llm_call_cap governor (manual runs are exempt by design)."""
    _ensure()
    today_prefix = _now_iso()[:10]
    with _connect() as conn:
        row = conn.execute(
            "SELECT COALESCE(SUM(llm_calls), 0) AS total FROM jobs "
            "WHERE origin = 'scheduled' AND created_at LIKE ?",
            (today_prefix + "%",),
        ).fetchone()
    return int(row["total"]) if row else 0


def mark_orphaned_running() -> int:
    """A row left in 'running' means the process died mid-run: mark interrupted."""
    _ensure()
    with _connect() as conn:
        cursor = conn.execute(
            "UPDATE jobs SET state = 'interrupted', finished_at = ? "
            "WHERE state = 'running'",
            (_now_iso(),),
        )
        conn.commit()
        return cursor.rowcount


# ── Recommendation history ───────────────────────────────────────────────────
def record_recommendation(
    symbol: str,
    recorded_at: str,
    recommendation: Optional[str],
    target_price: Optional[float],
    stop_loss: Optional[float],
    confidence: Optional[float],
    price_at_rec: Optional[float],
) -> None:
    """Append a recommendation snapshot (idempotent on symbol+timestamp)."""
    _ensure()
    with _connect() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO rec_history "
            "(symbol, recorded_at, recommendation, target_price, stop_loss, "
            " confidence, price_at_rec) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                symbol,
                recorded_at,
                recommendation,
                target_price,
                stop_loss,
                confidence,
                price_at_rec,
            ),
        )
        conn.commit()


def list_rec_history(symbol: str) -> List[Dict[str, Any]]:
    _ensure()
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM rec_history WHERE symbol = ? ORDER BY recorded_at ASC",
            (symbol,),
        ).fetchall()
    return [dict(r) for r in rows]


def list_all_rec_history() -> List[Dict[str, Any]]:
    """Every recorded recommendation across symbols (scorecard input)."""
    _ensure()
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM rec_history ORDER BY symbol, recorded_at ASC"
        ).fetchall()
    return [dict(r) for r in rows]


# ── Alert log ────────────────────────────────────────────────────────────────
def append_alert(entry: Dict[str, Any]) -> None:
    _ensure()
    with _connect() as conn:
        conn.execute(
            "INSERT INTO alerts_log "
            "(symbol, fired_at, reason, old_recommendation, new_recommendation, "
            " old_confidence, new_confidence) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                entry.get("symbol", ""),
                entry.get("fired_at", _now_iso()),
                entry.get("reason", ""),
                entry.get("old_recommendation"),
                entry.get("new_recommendation"),
                entry.get("old_confidence"),
                entry.get("new_confidence"),
            ),
        )
        conn.commit()


def list_alerts(limit: int = 200) -> List[Dict[str, Any]]:
    _ensure()
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM alerts_log ORDER BY fired_at DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


# ── Settings key/value ───────────────────────────────────────────────────────
def get_setting(key: str) -> Optional[str]:
    _ensure()
    with _connect() as conn:
        row = conn.execute(
            "SELECT value FROM settings_kv WHERE key = ?", (key,)
        ).fetchone()
    return row["value"] if row else None


def set_setting(key: str, value: Optional[str]) -> None:
    _ensure()
    with _connect() as conn:
        conn.execute(
            "INSERT INTO settings_kv (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        conn.commit()


def all_settings() -> Dict[str, str]:
    _ensure()
    with _connect() as conn:
        rows = conn.execute("SELECT key, value FROM settings_kv").fetchall()
    return {r["key"]: r["value"] for r in rows}


# ── Schedules ────────────────────────────────────────────────────────────────
def add_schedule(schedule: Dict[str, Any]) -> None:
    _ensure()
    with _connect() as conn:
        conn.execute(
            "INSERT INTO schedules "
            "(id, target, cron_expr, depth, use_cache, monitor_only, "
            "enabled, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                schedule["id"],
                schedule["target"],
                schedule["cron_expr"],
                schedule.get("depth", "standard"),
                int(schedule.get("use_cache", 0)),
                int(schedule.get("monitor_only", 0)),
                int(schedule.get("enabled", 1)),
                schedule.get("created_at") or _now_iso(),
            ),
        )
        conn.commit()


def list_schedules() -> List[Dict[str, Any]]:
    _ensure()
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM schedules ORDER BY created_at ASC"
        ).fetchall()
    return [dict(r) for r in rows]


def get_schedule(schedule_id: str) -> Optional[Dict[str, Any]]:
    _ensure()
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM schedules WHERE id = ?", (schedule_id,)
        ).fetchone()
    return dict(row) if row else None


def set_schedule_enabled(schedule_id: str, enabled: bool) -> bool:
    _ensure()
    with _connect() as conn:
        cursor = conn.execute(
            "UPDATE schedules SET enabled = ? WHERE id = ?", (int(enabled), schedule_id)
        )
        conn.commit()
        return cursor.rowcount == 1


def delete_schedule(schedule_id: str) -> bool:
    _ensure()
    with _connect() as conn:
        cursor = conn.execute("DELETE FROM schedules WHERE id = ?", (schedule_id,))
        conn.commit()
        return cursor.rowcount == 1


def record_schedule_run(schedule_id: str, result: str) -> None:
    _ensure()
    with _connect() as conn:
        conn.execute(
            "UPDATE schedules SET last_run_at = ?, last_result = ? WHERE id = ?",
            (_now_iso(), result, schedule_id),
        )
        conn.commit()


# ── Alert rules ──────────────────────────────────────────────────────────────
def add_rule(rule: Dict[str, Any]) -> None:
    _ensure()
    with _connect() as conn:
        conn.execute(
            "INSERT INTO rules (id, symbol, rule_type, threshold, "
            "cooldown_min, enabled, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                rule["id"],
                rule["symbol"],
                rule["rule_type"],
                rule.get("threshold"),
                int(rule.get("cooldown_min", 60)),
                int(rule.get("enabled", 1)),
                rule.get("created_at") or _now_iso(),
            ),
        )
        conn.commit()


def list_rules(symbol: Optional[str] = None) -> List[Dict[str, Any]]:
    _ensure()
    with _connect() as conn:
        if symbol:
            rows = conn.execute(
                "SELECT * FROM rules WHERE symbol = ? ORDER BY created_at ASC",
                (symbol,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM rules ORDER BY created_at ASC"
            ).fetchall()
    return [dict(r) for r in rows]


def get_rule(rule_id: str) -> Optional[Dict[str, Any]]:
    _ensure()
    with _connect() as conn:
        row = conn.execute("SELECT * FROM rules WHERE id = ?", (rule_id,)).fetchone()
    return dict(row) if row else None


def set_rule_enabled(rule_id: str, enabled: bool) -> bool:
    _ensure()
    with _connect() as conn:
        cursor = conn.execute(
            "UPDATE rules SET enabled = ? WHERE id = ?", (int(enabled), rule_id)
        )
        conn.commit()
        return cursor.rowcount == 1


def delete_rule(rule_id: str) -> bool:
    _ensure()
    with _connect() as conn:
        cursor = conn.execute("DELETE FROM rules WHERE id = ?", (rule_id,))
        conn.commit()
        return cursor.rowcount == 1


def record_rule_fired(rule_id: str) -> None:
    _ensure()
    with _connect() as conn:
        conn.execute(
            "UPDATE rules SET last_fired_at = ? WHERE id = ?", (_now_iso(), rule_id)
        )
        conn.commit()


# ── Transactions (portfolio holdings ledger) ──────────────────────────────────
def add_transaction(tx: Dict[str, Any]) -> int:
    _ensure()
    with _connect() as conn:
        cursor = conn.execute(
            "INSERT INTO transactions (symbol, side, qty, price, fees, "
            "date, note, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                tx["symbol"],
                tx["side"],
                float(tx["qty"]),
                float(tx["price"]),
                float(tx.get("fees") or 0),
                tx["date"],
                tx.get("note", ""),
                tx.get("created_at") or _now_iso(),
            ),
        )
        conn.commit()
        return cursor.lastrowid


def add_transactions(txs: List[Dict[str, Any]]) -> int:
    """Bulk insert (CSV import). Returns the number of rows inserted.

    One connection + one commit: a mid-import failure rolls the whole batch
    back instead of leaving a partially-imported ledger.
    """
    _ensure()
    with _connect() as conn:
        conn.executemany(
            "INSERT INTO transactions (symbol, side, qty, price, fees, "
            "date, note, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                (
                    tx["symbol"],
                    tx["side"],
                    float(tx["qty"]),
                    float(tx["price"]),
                    float(tx.get("fees") or 0),
                    tx["date"],
                    tx.get("note", ""),
                    tx.get("created_at") or _now_iso(),
                )
                for tx in txs
            ),
        )
        conn.commit()
    return len(txs)


def list_transactions(symbol: Optional[str] = None) -> List[Dict[str, Any]]:
    _ensure()
    with _connect() as conn:
        if symbol:
            rows = conn.execute(
                "SELECT * FROM transactions WHERE symbol = ? ORDER BY date ASC, id ASC",
                (symbol,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM transactions ORDER BY date ASC, id ASC"
            ).fetchall()
    return [dict(r) for r in rows]


def delete_transaction(tx_id: int) -> bool:
    _ensure()
    with _connect() as conn:
        cursor = conn.execute("DELETE FROM transactions WHERE id = ?", (tx_id,))
        conn.commit()
        return cursor.rowcount == 1


# ── Custom scoring models (Phase B) ──────────────────────────────────────────
def list_scoring_models() -> List[Dict[str, Any]]:
    _ensure()
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM scoring_models ORDER BY updated_at DESC, name ASC"
        ).fetchall()
    return [dict(r) for r in rows]


def get_scoring_model(model_id: str) -> Optional[Dict[str, Any]]:
    _ensure()
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM scoring_models WHERE id = ?", (model_id,)
        ).fetchone()
    return dict(row) if row else None


def create_scoring_model(row: Dict[str, Any]) -> Dict[str, Any]:
    _ensure()
    now = _now_iso()
    record = {
        "id": row["id"],
        "name": row["name"],
        "description": row.get("description", ""),
        "method": row["method"],
        "sector_neutral": int(bool(row.get("sector_neutral", False))),
        "missing_policy": row.get("missing_policy", "renormalize"),
        "factors_json": row["factors_json"],
        "filters_json": row.get("filters_json", "[]"),
        "created_at": now,
        "updated_at": now,
    }
    with _connect() as conn:
        conn.execute(
            "INSERT INTO scoring_models "
            "(id, name, description, method, sector_neutral, missing_policy, "
            " factors_json, filters_json, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                record["id"],
                record["name"],
                record["description"],
                record["method"],
                record["sector_neutral"],
                record["missing_policy"],
                record["factors_json"],
                record["filters_json"],
                record["created_at"],
                record["updated_at"],
            ),
        )
        conn.commit()
    return record


def update_scoring_model(
    model_id: str, updates: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    _ensure()
    existing = get_scoring_model(model_id)
    if existing is None:
        return None
    merged = {
        "name": updates.get("name", existing["name"]),
        "description": updates.get("description", existing["description"]),
        "method": updates.get("method", existing["method"]),
        "sector_neutral": int(
            bool(updates.get("sector_neutral", existing["sector_neutral"]))
        ),
        "missing_policy": updates.get("missing_policy", existing["missing_policy"]),
        "factors_json": updates.get("factors_json", existing["factors_json"]),
        "filters_json": updates.get("filters_json", existing["filters_json"]),
        "updated_at": _now_iso(),
    }
    with _connect() as conn:
        conn.execute(
            "UPDATE scoring_models SET name = ?, description = ?, method = ?, "
            "sector_neutral = ?, missing_policy = ?, factors_json = ?, "
            "filters_json = ?, updated_at = ? WHERE id = ?",
            (
                merged["name"],
                merged["description"],
                merged["method"],
                merged["sector_neutral"],
                merged["missing_policy"],
                merged["factors_json"],
                merged["filters_json"],
                merged["updated_at"],
                model_id,
            ),
        )
        conn.commit()
    return get_scoring_model(model_id)


def delete_scoring_model(model_id: str) -> bool:
    _ensure()
    with _connect() as conn:
        cursor = conn.execute("DELETE FROM scoring_models WHERE id = ?", (model_id,))
        conn.commit()
        return cursor.rowcount == 1


try:
    init_db()
except Exception:
    pass
