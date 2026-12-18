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

import json
import sqlite3
import statistics
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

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
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol       TEXT NOT NULL,
    side         TEXT NOT NULL,      -- 'buy' or 'sell'
    qty          REAL NOT NULL,
    price        REAL NOT NULL,
    fees         REAL NOT NULL DEFAULT 0,
    date         TEXT NOT NULL,      -- transaction date (ISO), not created_at
    note         TEXT DEFAULT '',
    account      TEXT NOT NULL DEFAULT 'Taxable',
    account_type TEXT NOT NULL DEFAULT 'taxable',
    created_at   TEXT NOT NULL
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
CREATE TABLE IF NOT EXISTS insider_trades (
    id               TEXT PRIMARY KEY,
    accession_no     TEXT NOT NULL,
    line_no          INTEGER NOT NULL,
    symbol           TEXT NOT NULL,
    issuer_cik       TEXT NOT NULL,
    insider_name     TEXT NOT NULL,
    role_bucket      TEXT NOT NULL,
    officer_title    TEXT DEFAULT '',
    is_director      INTEGER NOT NULL DEFAULT 0,
    is_ten_pct_owner INTEGER NOT NULL DEFAULT 0,
    tx_code          TEXT NOT NULL,
    is_open_market   INTEGER NOT NULL DEFAULT 0,
    acq_disp         TEXT DEFAULT '',
    shares           REAL NOT NULL,
    price            REAL,
    usd_value        REAL,
    tx_date          TEXT NOT NULL,
    filed_date       TEXT NOT NULL,
    edgar_url        TEXT DEFAULT '',
    created_at       TEXT NOT NULL,
    UNIQUE(accession_no, line_no)
);
CREATE INDEX IF NOT EXISTS idx_insider_sym_date ON insider_trades(symbol, tx_date);
CREATE INDEX IF NOT EXISTS idx_insider_filed ON insider_trades(filed_date);
CREATE TABLE IF NOT EXISTS cusip_ticker_cache (
    cusip       TEXT PRIMARY KEY,
    ticker      TEXT,
    issuer_name TEXT DEFAULT '',
    source      TEXT NOT NULL,
    resolved_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS super_investor_holdings (
    id                   TEXT PRIMARY KEY,
    manager_cik          TEXT NOT NULL,
    manager_name         TEXT NOT NULL,
    report_date          TEXT NOT NULL,
    filed_date           TEXT NOT NULL,
    cusip                TEXT NOT NULL,
    symbol               TEXT,
    issuer_name          TEXT DEFAULT '',
    shares               REAL NOT NULL,
    value_usd            REAL NOT NULL,
    weight_pct           REAL NOT NULL,
    action               TEXT NOT NULL,
    qoq_share_change_pct REAL,
    edgar_url            TEXT DEFAULT '',
    UNIQUE(manager_cik, report_date, cusip)
);
CREATE INDEX IF NOT EXISTS idx_13f_sym_date
    ON super_investor_holdings(symbol, report_date);
CREATE INDEX IF NOT EXISTS idx_13f_mgr_date
    ON super_investor_holdings(manager_cik, report_date);
CREATE TABLE IF NOT EXISTS congress_trades (
    id              TEXT PRIMARY KEY,
    source          TEXT NOT NULL,
    disclosure_id   TEXT NOT NULL,
    symbol          TEXT NOT NULL,
    member          TEXT NOT NULL,
    chamber         TEXT NOT NULL,
    party           TEXT DEFAULT '',
    owner           TEXT DEFAULT '',
    tx_type         TEXT NOT NULL,
    amount_range    TEXT DEFAULT '',
    amount_low      REAL,
    amount_high     REAL,
    tx_date         TEXT NOT NULL,
    disclosure_date TEXT NOT NULL,
    lag_days        INTEGER,
    UNIQUE(source, disclosure_id)
);
CREATE INDEX IF NOT EXISTS idx_congress_sym_date ON congress_trades(symbol, tx_date);
CREATE TABLE IF NOT EXISTS convergence_signals (
    id                  TEXT PRIMARY KEY,
    as_of_date          TEXT NOT NULL,
    symbol              TEXT NOT NULL,
    score               INTEGER NOT NULL,
    insider_flag        INTEGER NOT NULL DEFAULT 0,
    super_investor_flag INTEGER NOT NULL DEFAULT 0,
    congress_flag       INTEGER NOT NULL DEFAULT 0,
    quant_flag          INTEGER NOT NULL DEFAULT 0,
    families_json       TEXT NOT NULL DEFAULT '{}',
    evidence_json       TEXT NOT NULL DEFAULT '{}',
    UNIQUE(as_of_date, symbol)
);
CREATE INDEX IF NOT EXISTS idx_conv_date_score
    ON convergence_signals(as_of_date, score);
CREATE TABLE IF NOT EXISTS backtest_runs (
    id            TEXT PRIMARY KEY,
    model_name    TEXT NOT NULL,
    config_json   TEXT NOT NULL,
    status        TEXT NOT NULL,
    progress      REAL NOT NULL DEFAULT 0.0,
    error         TEXT,
    artifact_path TEXT,
    summary_json  TEXT,
    created_at    TEXT NOT NULL,
    started_at    TEXT,
    finished_at   TEXT
);
CREATE INDEX IF NOT EXISTS idx_bt_created ON backtest_runs(created_at DESC);
CREATE TABLE IF NOT EXISTS custom_formulas (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,
    expression  TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    direction   TEXT NOT NULL DEFAULT 'higher',
    unit        TEXT NOT NULL DEFAULT 'number',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS nl_search_log (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    query        TEXT NOT NULL,
    path         TEXT NOT NULL,
    status       TEXT NOT NULL,
    ast_json     TEXT,
    error        TEXT,
    result_count INTEGER,
    latency_ms   INTEGER,
    created_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_nl_log_created
    ON nl_search_log(created_at DESC);
CREATE TABLE IF NOT EXISTS xray_snapshots (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    model_id             TEXT NOT NULL,
    model_name           TEXT NOT NULL,
    portfolio_score      REAL,
    category_scores_json TEXT NOT NULL,
    holdings_count       INTEGER NOT NULL,
    created_at           TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_xray_model_created
    ON xray_snapshots(model_id, created_at DESC);
CREATE TABLE IF NOT EXISTS dossier_qa_log (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol         TEXT NOT NULL,
    question       TEXT NOT NULL,
    answer         TEXT NOT NULL,
    model          TEXT NOT NULL,
    citations_json TEXT NOT NULL DEFAULT '[]',
    created_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_dossier_qa_symbol
    ON dossier_qa_log(symbol, created_at DESC);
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
        rule_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(rules)").fetchall()
        }
        if "params" not in rule_columns:
            conn.execute(
                "ALTER TABLE rules ADD COLUMN params TEXT NOT NULL DEFAULT '{}'"
            )
        tx_columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(transactions)").fetchall()
        }
        if "account" not in tx_columns:
            conn.execute(
                "ALTER TABLE transactions ADD COLUMN account "
                "TEXT NOT NULL DEFAULT 'Taxable'"
            )
        if "account_type" not in tx_columns:
            conn.execute(
                "ALTER TABLE transactions ADD COLUMN account_type "
                "TEXT NOT NULL DEFAULT 'taxable'"
            )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_transactions_account "
            "ON transactions(account)"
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


def median_job_duration_seconds(
    depth: str, resume: bool = False, limit: int = 20
) -> Optional[float]:
    """Median runtime in seconds of recent completed jobs with the same depth/resume."""
    _ensure()
    with _connect() as conn:
        rows = conn.execute(
            "SELECT started_at, finished_at FROM jobs "
            "WHERE state = 'completed' AND depth = ? AND resume = ? "
            "AND started_at IS NOT NULL AND finished_at IS NOT NULL "
            "ORDER BY finished_at DESC LIMIT ?",
            (depth, 1 if resume else 0, limit),
        ).fetchall()
    durations: List[float] = []
    for row in rows:
        try:
            start = datetime.fromisoformat(row["started_at"])
            end = datetime.fromisoformat(row["finished_at"])
            dur = (end - start).total_seconds()
            if 10.0 <= dur <= 3600.0:
                durations.append(dur)
        except (TypeError, ValueError):
            continue
    return float(statistics.median(durations)) if durations else None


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
def _decode_rule(row: sqlite3.Row) -> Dict[str, Any]:
    out = dict(row)
    raw_params = out.get("params")
    if isinstance(raw_params, str):
        try:
            parsed = json.loads(raw_params or "{}")
            out["params"] = parsed if isinstance(parsed, dict) else {}
        except Exception:
            out["params"] = {}
    elif not isinstance(raw_params, dict):
        out["params"] = {}
    return out


def add_rule(rule: Dict[str, Any]) -> None:
    _ensure()
    raw_params = rule.get("params")
    if isinstance(raw_params, str):
        params_json = raw_params or "{}"
    else:
        params_json = json.dumps(raw_params or {})
    with _connect() as conn:
        conn.execute(
            "INSERT INTO rules (id, symbol, rule_type, threshold, params, "
            "cooldown_min, enabled, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                rule["id"],
                rule["symbol"],
                rule["rule_type"],
                rule.get("threshold"),
                params_json,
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
    return [_decode_rule(r) for r in rows]


def get_rule(rule_id: str) -> Optional[Dict[str, Any]]:
    _ensure()
    with _connect() as conn:
        row = conn.execute("SELECT * FROM rules WHERE id = ?", (rule_id,)).fetchone()
    return _decode_rule(row) if row else None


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
    account = str(tx.get("account") or "Taxable").strip() or "Taxable"
    account_type = str(tx.get("account_type") or "taxable").strip().lower() or "taxable"
    with _connect() as conn:
        cursor = conn.execute(
            "INSERT INTO transactions (symbol, side, qty, price, fees, "
            "date, note, account, account_type, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                tx["symbol"],
                tx["side"],
                float(tx["qty"]),
                float(tx["price"]),
                float(tx.get("fees") or 0),
                tx["date"],
                tx.get("note", ""),
                account,
                account_type,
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
            "date, note, account, account_type, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                (
                    tx["symbol"],
                    tx["side"],
                    float(tx["qty"]),
                    float(tx["price"]),
                    float(tx.get("fees") or 0),
                    tx["date"],
                    tx.get("note", ""),
                    str(tx.get("account") or "Taxable").strip() or "Taxable",
                    str(tx.get("account_type") or "taxable").strip().lower()
                    or "taxable",
                    tx.get("created_at") or _now_iso(),
                )
                for tx in txs
            ),
        )
        conn.commit()
    return len(txs)


def list_transactions(
    symbol: Optional[str] = None,
    account: Optional[str] = None,
) -> List[Dict[str, Any]]:
    _ensure()
    clauses: List[str] = []
    params: List[Any] = []
    if symbol:
        clauses.append("symbol = ?")
        params.append(symbol)
    if account:
        clauses.append("account = ?")
        params.append(account)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"SELECT * FROM transactions{where} ORDER BY date ASC, id ASC"
    with _connect() as conn:
        rows = conn.execute(sql, tuple(params)).fetchall()
    return [dict(r) for r in rows]


def list_portfolio_accounts() -> List[Dict[str, Any]]:
    """Return distinct portfolio accounts with transaction counts."""
    _ensure()
    with _connect() as conn:
        rows = conn.execute(
            "SELECT account, account_type, COUNT(*) AS tx_count "
            "FROM transactions "
            "GROUP BY account, account_type "
            "ORDER BY CASE account WHEN 'Taxable' THEN 0 ELSE 1 END, account ASC"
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


# ── Disclosures & Convergence (Phase C) ───────────────────────────────────────
def insert_insider_trades(rows: List[Dict[str, Any]]) -> int:
    if not rows:
        return 0
    _ensure()
    now = _now_iso()
    inserted = 0
    with _connect() as conn:
        for r in rows:
            cur = conn.execute(
                "INSERT OR IGNORE INTO insider_trades "
                "(id, accession_no, line_no, symbol, issuer_cik, insider_name, "
                "role_bucket, officer_title, is_director, is_ten_pct_owner, tx_code, "
                "is_open_market, acq_disp, shares, price, usd_value, tx_date, "
                "filed_date, edgar_url, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    r["id"],
                    r["accession_no"],
                    int(r["line_no"]),
                    r["symbol"].upper(),
                    r["issuer_cik"],
                    r["insider_name"],
                    r["role_bucket"],
                    r.get("officer_title", ""),
                    int(bool(r.get("is_director"))),
                    int(bool(r.get("is_ten_pct_owner"))),
                    r["tx_code"],
                    int(bool(r.get("is_open_market"))),
                    r.get("acq_disp", ""),
                    float(r["shares"]),
                    r.get("price"),
                    r.get("usd_value"),
                    r["tx_date"],
                    r["filed_date"],
                    r.get("edgar_url", ""),
                    r.get("created_at") or now,
                ),
            )
            inserted += cur.rowcount
        conn.commit()
    return inserted


def has_insider_accession(accession_no: str) -> bool:
    _ensure()
    with _connect() as conn:
        row = conn.execute(
            "SELECT 1 FROM insider_trades WHERE accession_no = ? LIMIT 1",
            (accession_no,),
        ).fetchone()
    return row is not None


def list_insider_trades(
    *,
    symbol: Optional[str] = None,
    role_bucket: Optional[str] = None,
    tx_code: Optional[str] = None,
    open_market_only: bool = False,
    min_usd: Optional[float] = None,
    since_date: Optional[str] = None,
    limit: int = 200,
) -> List[Dict[str, Any]]:
    _ensure()
    clauses: List[str] = []
    args: List[Any] = []
    if symbol:
        clauses.append("symbol = ?")
        args.append(symbol.strip().upper())
    if role_bucket:
        clauses.append("role_bucket = ?")
        args.append(role_bucket)
    if tx_code:
        clauses.append("tx_code = ?")
        args.append(tx_code.strip().upper())
    if open_market_only:
        clauses.append("is_open_market = 1")
    if min_usd is not None:
        clauses.append("usd_value >= ?")
        args.append(float(min_usd))
    if since_date:
        clauses.append("tx_date >= ?")
        args.append(since_date)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    sql = (
        f"SELECT * FROM insider_trades {where} "
        "ORDER BY tx_date DESC, filed_date DESC, line_no ASC LIMIT ?"
    )
    args.append(int(limit))
    with _connect() as conn:
        rows = conn.execute(sql, tuple(args)).fetchall()
    out: List[Dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        d["is_director"] = bool(d.get("is_director"))
        d["is_ten_pct_owner"] = bool(d.get("is_ten_pct_owner"))
        d["is_open_market"] = bool(d.get("is_open_market"))
        out.append(d)
    return out


def get_cusip_mappings(cusips: Sequence[str]) -> Dict[str, Optional[str]]:
    clean = [str(c).strip().upper() for c in cusips if str(c).strip()]
    if not clean:
        return {}
    _ensure()
    out: Dict[str, Optional[str]] = {}
    with _connect() as conn:
        for i in range(0, len(clean), 500):
            chunk = clean[i : i + 500]
            placeholders = ",".join("?" for _ in chunk)
            rows = conn.execute(
                f"SELECT cusip, ticker FROM cusip_ticker_cache "
                f"WHERE cusip IN ({placeholders})",
                tuple(chunk),
            ).fetchall()
            for r in rows:
                out[r["cusip"]] = r["ticker"]
    return out


def upsert_cusip_mappings(rows: List[Dict[str, Any]]) -> int:
    if not rows:
        return 0
    _ensure()
    now = _now_iso()
    with _connect() as conn:
        for r in rows:
            conn.execute(
                "INSERT INTO cusip_ticker_cache "
                "(cusip, ticker, issuer_name, source, resolved_at) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(cusip) DO UPDATE SET "
                "ticker = excluded.ticker, "
                "issuer_name = excluded.issuer_name, "
                "source = excluded.source, "
                "resolved_at = excluded.resolved_at",
                (
                    str(r["cusip"]).strip().upper(),
                    r.get("ticker"),
                    r.get("issuer_name", ""),
                    r.get("source", "openfigi"),
                    r.get("resolved_at") or now,
                ),
            )
        conn.commit()
    return len(rows)


def upsert_super_investor_holdings(rows: List[Dict[str, Any]]) -> int:
    if not rows:
        return 0
    _ensure()
    with _connect() as conn:
        for r in rows:
            conn.execute(
                "INSERT INTO super_investor_holdings "
                "(id, manager_cik, manager_name, report_date, filed_date, cusip, "
                "symbol, issuer_name, shares, value_usd, weight_pct, action, "
                "qoq_share_change_pct, edgar_url) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(manager_cik, report_date, cusip) DO UPDATE SET "
                "manager_name = excluded.manager_name, "
                "filed_date = excluded.filed_date, "
                "symbol = excluded.symbol, "
                "issuer_name = excluded.issuer_name, "
                "shares = excluded.shares, "
                "value_usd = excluded.value_usd, "
                "weight_pct = excluded.weight_pct, "
                "action = excluded.action, "
                "qoq_share_change_pct = excluded.qoq_share_change_pct, "
                "edgar_url = excluded.edgar_url",
                (
                    r["id"],
                    r["manager_cik"],
                    r["manager_name"],
                    r["report_date"],
                    r["filed_date"],
                    str(r["cusip"]).strip().upper(),
                    r.get("symbol"),
                    r.get("issuer_name", ""),
                    float(r["shares"]),
                    float(r["value_usd"]),
                    float(r["weight_pct"]),
                    r["action"],
                    r.get("qoq_share_change_pct"),
                    r.get("edgar_url", ""),
                ),
            )
        conn.commit()
    return len(rows)


def list_super_investor_holdings(
    *,
    manager_cik: Optional[str] = None,
    symbol: Optional[str] = None,
    report_date: Optional[str] = None,
    actions: Optional[Sequence[str]] = None,
    since_filed_date: Optional[str] = None,
    limit: int = 500,
) -> List[Dict[str, Any]]:
    _ensure()
    clauses: List[str] = []
    args: List[Any] = []
    if manager_cik:
        clauses.append("manager_cik = ?")
        args.append(manager_cik)
    if symbol:
        clauses.append("symbol = ?")
        args.append(symbol.strip().upper())
    if report_date:
        clauses.append("report_date = ?")
        args.append(report_date)
    if actions:
        act_list = list(actions)
        placeholders = ",".join("?" for _ in act_list)
        clauses.append(f"action IN ({placeholders})")
        args.extend(act_list)
    if since_filed_date:
        clauses.append("filed_date >= ?")
        args.append(since_filed_date)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    sql = (
        f"SELECT * FROM super_investor_holdings {where} "
        "ORDER BY report_date DESC, weight_pct DESC LIMIT ?"
    )
    args.append(int(limit))
    with _connect() as conn:
        rows = conn.execute(sql, tuple(args)).fetchall()
    return [dict(r) for r in rows]


def insert_congress_trades(rows: List[Dict[str, Any]]) -> int:
    if not rows:
        return 0
    _ensure()
    inserted = 0
    with _connect() as conn:
        for r in rows:
            cur = conn.execute(
                "INSERT OR IGNORE INTO congress_trades "
                "(id, source, disclosure_id, symbol, member, chamber, party, owner, "
                "tx_type, amount_range, amount_low, amount_high, tx_date, "
                "disclosure_date, lag_days) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    r["id"],
                    r["source"],
                    r["disclosure_id"],
                    r["symbol"].upper(),
                    r["member"],
                    r["chamber"],
                    r.get("party", ""),
                    r.get("owner", ""),
                    r["tx_type"],
                    r.get("amount_range", ""),
                    r.get("amount_low"),
                    r.get("amount_high"),
                    r["tx_date"],
                    r["disclosure_date"],
                    r.get("lag_days"),
                ),
            )
            inserted += cur.rowcount
        conn.commit()
    return inserted


def list_congress_trades(
    *,
    symbol: Optional[str] = None,
    tx_type: Optional[str] = None,
    since_date: Optional[str] = None,
    limit: int = 200,
) -> List[Dict[str, Any]]:
    _ensure()
    clauses: List[str] = []
    args: List[Any] = []
    if symbol:
        clauses.append("symbol = ?")
        args.append(symbol.strip().upper())
    if tx_type:
        clauses.append("tx_type = ?")
        args.append(tx_type.strip().lower())
    if since_date:
        clauses.append("tx_date >= ?")
        args.append(since_date)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    sql = (
        f"SELECT * FROM congress_trades {where} "
        "ORDER BY disclosure_date DESC, tx_date DESC LIMIT ?"
    )
    args.append(int(limit))
    with _connect() as conn:
        rows = conn.execute(sql, tuple(args)).fetchall()
    return [dict(r) for r in rows]


def upsert_convergence_signals(rows: List[Dict[str, Any]]) -> int:
    if not rows:
        return 0
    _ensure()
    with _connect() as conn:
        for r in rows:
            fam_json = (
                r["families_json"]
                if isinstance(r.get("families_json"), str)
                else json.dumps(r.get("families") or {})
            )
            ev_json = (
                r["evidence_json"]
                if isinstance(r.get("evidence_json"), str)
                else json.dumps(r.get("evidence") or {})
            )
            conn.execute(
                "INSERT INTO convergence_signals "
                "(id, as_of_date, symbol, score, insider_flag, super_investor_flag, "
                "congress_flag, quant_flag, families_json, evidence_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(as_of_date, symbol) DO UPDATE SET "
                "score = excluded.score, "
                "insider_flag = excluded.insider_flag, "
                "super_investor_flag = excluded.super_investor_flag, "
                "congress_flag = excluded.congress_flag, "
                "quant_flag = excluded.quant_flag, "
                "families_json = excluded.families_json, "
                "evidence_json = excluded.evidence_json",
                (
                    r["id"],
                    r["as_of_date"],
                    r["symbol"].upper(),
                    int(r["score"]),
                    int(bool(r.get("insider_flag"))),
                    int(bool(r.get("super_investor_flag"))),
                    int(bool(r.get("congress_flag"))),
                    int(bool(r.get("quant_flag"))),
                    fam_json,
                    ev_json,
                ),
            )
        conn.commit()
    return len(rows)


def list_convergence_signals(
    *,
    as_of_date: Optional[str] = None,
    min_score: int = 1,
    symbol: Optional[str] = None,
    limit: int = 100,
) -> List[Dict[str, Any]]:
    _ensure()
    with _connect() as conn:
        target_date = as_of_date
        if not target_date:
            row = conn.execute(
                "SELECT MAX(as_of_date) AS d FROM convergence_signals"
            ).fetchone()
            target_date = row["d"] if row else None
        if not target_date:
            return []
        clauses = ["as_of_date = ?", "score >= ?"]
        args: List[Any] = [target_date, int(min_score)]
        if symbol:
            clauses.append("symbol = ?")
            args.append(symbol.strip().upper())
        where = " AND ".join(clauses)
        args.append(int(limit))
        rows = conn.execute(
            f"SELECT * FROM convergence_signals WHERE {where} "
            "ORDER BY score DESC, symbol ASC LIMIT ?",
            tuple(args),
        ).fetchall()
    out: List[Dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        for src_k, dst_k in (
            ("families_json", "families"),
            ("evidence_json", "evidence"),
        ):
            try:
                d[dst_k] = json.loads(d.get(src_k) or "{}")
            except Exception:
                d[dst_k] = {}
        d["insider_flag"] = bool(d.get("insider_flag"))
        d["super_investor_flag"] = bool(d.get("super_investor_flag"))
        d["congress_flag"] = bool(d.get("congress_flag"))
        d["quant_flag"] = bool(d.get("quant_flag"))
        out.append(d)
    return out


# ── Backtest runs (Phase D) ──────────────────────────────────────────────────
def _decode_backtest_row(row: sqlite3.Row) -> Dict[str, Any]:
    out = dict(row)
    for src, dst in (("config_json", "config"), ("summary_json", "summary")):
        raw = out.get(src)
        if isinstance(raw, str) and raw:
            try:
                out[dst] = json.loads(raw)
            except Exception:
                out[dst] = None
        else:
            out[dst] = None
    return out


def create_backtest_run(row: Dict[str, Any]) -> Dict[str, Any]:
    _ensure()
    cfg = (
        row["config_json"]
        if isinstance(row.get("config_json"), str)
        else json.dumps(row.get("config") or {})
    )
    now = _now_iso()
    with _connect() as conn:
        conn.execute(
            "INSERT INTO backtest_runs "
            "(id, model_name, config_json, status, progress, error, "
            "artifact_path, summary_json, created_at, started_at, finished_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                row["id"],
                row["model_name"],
                cfg,
                row.get("status", "queued"),
                float(row.get("progress", 0.0)),
                row.get("error"),
                row.get("artifact_path"),
                row.get("summary_json"),
                row.get("created_at") or now,
                row.get("started_at"),
                row.get("finished_at"),
            ),
        )
        conn.commit()
    return get_backtest_run(row["id"])  # type: ignore[return-value]


def update_backtest_run(
    run_id: str, updates: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    existing = get_backtest_run(run_id)
    if existing is None:
        return None
    fields: List[str] = []
    vals: List[Any] = []
    for col in (
        "status",
        "progress",
        "error",
        "artifact_path",
        "summary_json",
        "started_at",
        "finished_at",
    ):
        if col in updates:
            fields.append(f"{col} = ?")
            vals.append(updates[col])
    if "summary" in updates and "summary_json" not in updates:
        fields.append("summary_json = ?")
        vals.append(json.dumps(updates["summary"]))
    if not fields:
        return existing
    vals.append(run_id)
    with _connect() as conn:
        conn.execute(
            f"UPDATE backtest_runs SET {', '.join(fields)} WHERE id = ?",
            tuple(vals),
        )
        conn.commit()
    return get_backtest_run(run_id)


def get_backtest_run(run_id: str) -> Optional[Dict[str, Any]]:
    _ensure()
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM backtest_runs WHERE id = ?", (run_id,)
        ).fetchone()
    return _decode_backtest_row(row) if row else None


def list_backtest_runs(limit: int = 50) -> List[Dict[str, Any]]:
    _ensure()
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM backtest_runs ORDER BY created_at DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
    return [_decode_backtest_row(r) for r in rows]


def delete_backtest_run(run_id: str) -> bool:
    _ensure()
    with _connect() as conn:
        cur = conn.execute("DELETE FROM backtest_runs WHERE id = ?", (run_id,))
        conn.commit()
        return cur.rowcount == 1


# ── Custom formulas (Phase E) ────────────────────────────────────────────────


def list_custom_formulas() -> List[Dict[str, Any]]:
    _ensure()
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM custom_formulas ORDER BY updated_at DESC, name ASC"
        ).fetchall()
    return [dict(r) for r in rows]


def get_custom_formula(formula_id: str) -> Optional[Dict[str, Any]]:
    _ensure()
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM custom_formulas WHERE id = ?", (formula_id,)
        ).fetchone()
    return dict(row) if row else None


def create_custom_formula(row: Dict[str, Any]) -> Dict[str, Any]:
    _ensure()
    now = _now_iso()
    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO custom_formulas
                (id, name, expression, description, direction, unit,
                 created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row["id"],
                row["name"],
                row["expression"],
                row.get("description") or "",
                row.get("direction") or "higher",
                row.get("unit") or "number",
                row.get("created_at") or now,
                row.get("updated_at") or now,
            ),
        )
        conn.commit()
    return get_custom_formula(row["id"])  # type: ignore[return-value]


def update_custom_formula(
    formula_id: str, updates: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    existing = get_custom_formula(formula_id)
    if existing is None:
        return None
    fields: List[str] = []
    vals: List[Any] = []
    for col in ("name", "expression", "description", "direction", "unit"):
        if col in updates and updates[col] is not None:
            fields.append(f"{col} = ?")
            vals.append(updates[col])
    if not fields:
        return existing
    fields.append("updated_at = ?")
    vals.append(_now_iso())
    vals.append(formula_id)
    with _connect() as conn:
        conn.execute(
            f"UPDATE custom_formulas SET {', '.join(fields)} WHERE id = ?",
            tuple(vals),
        )
        conn.commit()
    return get_custom_formula(formula_id)


def delete_custom_formula(formula_id: str) -> bool:
    _ensure()
    with _connect() as conn:
        cur = conn.execute("DELETE FROM custom_formulas WHERE id = ?", (formula_id,))
        conn.commit()
        return cur.rowcount == 1


# ── NL search telemetry (Phase E) ────────────────────────────────────────────


def log_nl_search(
    *,
    query: str,
    path: str,
    status: str,
    ast: Optional[Dict[str, Any]] = None,
    error: Optional[str] = None,
    result_count: Optional[int] = None,
    latency_ms: Optional[int] = None,
) -> int:
    _ensure()
    with _connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO nl_search_log
                (query, path, status, ast_json, error, result_count,
                 latency_ms, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                query,
                path,
                status,
                json.dumps(ast) if ast is not None else None,
                error,
                result_count,
                latency_ms,
                _now_iso(),
            ),
        )
        conn.commit()
        return int(cur.lastrowid or 0)


def list_nl_search_logs(
    *, limit: int = 50, status: Optional[str] = None
) -> List[Dict[str, Any]]:
    _ensure()
    clauses: List[str] = []
    params: List[Any] = []
    if status:
        clauses.append("status = ?")
        params.append(status)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(int(limit))
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT * FROM nl_search_log {where} "
            "ORDER BY created_at DESC, id DESC LIMIT ?",
            tuple(params),
        ).fetchall()
    out: List[Dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        if d.get("ast_json"):
            try:
                d["ast"] = json.loads(d["ast_json"])
            except Exception:
                d["ast"] = None
        else:
            d["ast"] = None
        out.append(d)
    return out


# ── Portfolio X-Ray snapshots (Phase E) ──────────────────────────────────────


def save_xray_snapshot(
    *,
    model_id: str,
    model_name: str,
    portfolio_score: Optional[float],
    category_scores: Dict[str, Any],
    holdings_count: int,
) -> Dict[str, Any]:
    _ensure()
    now = _now_iso()
    with _connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO xray_snapshots
                (model_id, model_name, portfolio_score,
                 category_scores_json, holdings_count, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                model_id,
                model_name,
                portfolio_score,
                json.dumps(category_scores),
                int(holdings_count),
                now,
            ),
        )
        conn.commit()
        snap_id = int(cur.lastrowid or 0)
    return {
        "id": snap_id,
        "model_id": model_id,
        "model_name": model_name,
        "portfolio_score": portfolio_score,
        "category_scores": category_scores,
        "holdings_count": int(holdings_count),
        "created_at": now,
    }


def list_xray_snapshots(
    *, model_id: Optional[str] = None, limit: int = 20
) -> List[Dict[str, Any]]:
    _ensure()
    if model_id:
        sql = (
            "SELECT * FROM xray_snapshots WHERE model_id = ? "
            "ORDER BY created_at DESC, id DESC LIMIT ?"
        )
        params: Tuple[Any, ...] = (model_id, int(limit))
    else:
        sql = (
            "SELECT * FROM xray_snapshots " "ORDER BY created_at DESC, id DESC LIMIT ?"
        )
        params = (int(limit),)
    with _connect() as conn:
        rows = conn.execute(sql, params).fetchall()
    out: List[Dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        try:
            d["category_scores"] = json.loads(d.get("category_scores_json") or "{}")
        except Exception:
            d["category_scores"] = {}
        out.append(d)
    return out


# ── Ask the Dossier Q&A history (Phase H) ────────────────────────────────────


def append_dossier_qa(
    *,
    symbol: str,
    question: str,
    answer: str,
    model: str,
    citations: List[Dict[str, Any]],
) -> int:
    _ensure()
    with _connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO dossier_qa_log
                (symbol, question, answer, model, citations_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                symbol.upper(),
                question,
                answer,
                model,
                json.dumps(citations),
                _now_iso(),
            ),
        )
        conn.commit()
        return int(cur.lastrowid or 0)


def list_dossier_qa(symbol: str, limit: int = 20) -> List[Dict[str, Any]]:
    _ensure()
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM dossier_qa_log WHERE symbol = ? " "ORDER BY id DESC LIMIT ?",
            (symbol.upper(), int(limit)),
        ).fetchall()
    out: List[Dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        try:
            d["citations"] = json.loads(d.get("citations_json") or "[]")
        except Exception:
            d["citations"] = []
        out.append(d)
    return out


try:
    init_db()
except Exception:
    pass
