"""
Pipeline checkpoints (final project, Part 5.1): each stage's output, stored durably by (run_id, stage),
so `python encore.py online --resume <run_id>` restarts at the first unfinished stage and never replays
a finished one.

    checkpoints.new_run(run_id, user_id, request)
    checkpoints.save(run_id, "curator", message_json, steps_used)
    checkpoints.completed(run_id)        -> {stage: message_json}
    checkpoints.forget_user(user_id)     -> rows deleted (the --forget path)

One SQLite file in checkpoints/ (gitignored: it holds the user's requests). Imports nothing from Encore.
"""

import sqlite3
import time
from pathlib import Path

DB_PATH = Path(__file__).parent / "checkpoints" / "runs.db"

_conn = None


def _connection() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        _conn = sqlite3.connect(DB_PATH)
        _conn.execute("""CREATE TABLE IF NOT EXISTS runs (
                             run_id TEXT PRIMARY KEY, user_id TEXT NOT NULL, request TEXT NOT NULL,
                             status TEXT NOT NULL DEFAULT 'running', created_at REAL NOT NULL)""")
        _conn.execute("""CREATE TABLE IF NOT EXISTS checkpoints (
                             run_id TEXT NOT NULL, stage TEXT NOT NULL, message TEXT NOT NULL,
                             steps_used INTEGER NOT NULL, saved_at REAL NOT NULL,
                             PRIMARY KEY (run_id, stage))""")
        _conn.commit()
    return _conn


def close() -> None:
    global _conn
    if _conn is not None:
        _conn.close()
        _conn = None


def new_run(run_id: str, user_id: str, request: str) -> None:
    conn = _connection()
    conn.execute("INSERT INTO runs (run_id, user_id, request, created_at) VALUES (?, ?, ?, ?)",
                 (run_id, user_id, request, time.time()))
    conn.commit()


def get_run(run_id: str) -> dict | None:
    row = _connection().execute("SELECT user_id, request, status FROM runs WHERE run_id = ?", (run_id,)).fetchone()
    if row is None:
        return None
    return {"user_id": row[0], "request": row[1], "status": row[2]}


def finish_run(run_id: str, status: str) -> None:
    conn = _connection()
    conn.execute("UPDATE runs SET status = ? WHERE run_id = ?", (status, run_id))
    conn.commit()


def save(run_id: str, stage: str, message: str, steps_used: int) -> None:
    """Store one finished stage. Written once the stage's output message has been validated."""
    conn = _connection()
    conn.execute("INSERT OR REPLACE INTO checkpoints (run_id, stage, message, steps_used, saved_at) "
                 "VALUES (?, ?, ?, ?, ?)", (run_id, stage, message, steps_used, time.time()))
    conn.commit()


def completed(run_id: str) -> dict[str, dict]:
    """Every finished stage of a run: {stage: {"message": json, "steps_used": n}}."""
    rows = _connection().execute("SELECT stage, message, steps_used FROM checkpoints WHERE run_id = ?",
                                 (run_id,)).fetchall()
    stages = {}
    for stage, message, steps_used in rows:
        stages[stage] = {"message": message, "steps_used": steps_used}
    return stages


def forget_user(user_id: str) -> int:
    """Delete every run and checkpoint for this user. Returns how many rows were deleted."""
    conn = _connection()
    run_ids = [row[0] for row in conn.execute("SELECT run_id FROM runs WHERE user_id = ?", (user_id,))]
    deleted = 0
    for run_id in run_ids:
        deleted += conn.execute("DELETE FROM checkpoints WHERE run_id = ?", (run_id,)).rowcount
    deleted += conn.execute("DELETE FROM runs WHERE user_id = ?", (user_id,)).rowcount
    conn.commit()
    return deleted
