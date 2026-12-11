"""
SQLite storage.

The database does two jobs: it remembers which postings we've already
scored (so we never pay to score the same job twice), and it keeps the
scores so we can look at the best matches later.
"""

import json
import sqlite3
from datetime import datetime, timezone

import config


def init_db() -> sqlite3.Connection:
    conn = sqlite3.connect(config.DB_PATH)
    conn.execute(
        """CREATE TABLE IF NOT EXISTS jobs (
            id TEXT PRIMARY KEY,
            company TEXT, title TEXT, location TEXT, url TEXT,
            description TEXT,
            score INTEGER, summary TEXT, red_flags TEXT,
            first_seen TEXT
        )"""
    )
    return conn


def is_known(conn: sqlite3.Connection, job_id: str) -> bool:
    return conn.execute("SELECT 1 FROM jobs WHERE id=?", (job_id,)).fetchone() is not None


def save(conn: sqlite3.Connection, job: dict, result: dict) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?)",
        (
            job["id"], job["company"], job["title"], job["location"], job["url"],
            job["description"], result["score"], result["summary"],
            json.dumps(result["red_flags"]),  # list -> string for storage
            datetime.now(timezone.utc).isoformat(),
        ),
    )
    conn.commit()


# Column order here matches what print_rows() in job_scanner.py expects
_COLUMNS = "company, title, location, url, score, summary, red_flags"


def top_jobs(conn: sqlite3.Connection, n: int) -> list[tuple]:
    return conn.execute(
        f"SELECT {_COLUMNS} FROM jobs ORDER BY score DESC, first_seen DESC LIMIT ?",
        (n,),
    ).fetchall()


def jobs_by_ids(conn: sqlite3.Connection, ids: list[str], min_score: int) -> list[tuple]:
    placeholders = ",".join("?" * len(ids))
    return conn.execute(
        f"SELECT {_COLUMNS} FROM jobs WHERE id IN ({placeholders}) "
        "AND score >= ? ORDER BY score DESC",
        (*ids, min_score),
    ).fetchall()
