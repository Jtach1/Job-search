"""
SQLite storage.

The database does three jobs: it remembers which postings we've already
scored (so we never pay to score the same job twice), it keeps the scores,
and it tracks what you've done with each job (new, saved, applied, hidden).
"""

import json
import sqlite3
from datetime import datetime, timezone

import config

STATUSES = ("new", "saved", "applied", "hidden")


def init_db() -> sqlite3.Connection:
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = None
    conn.execute(
        """CREATE TABLE IF NOT EXISTS jobs (
            id TEXT PRIMARY KEY,
            company TEXT, title TEXT, location TEXT, url TEXT,
            description TEXT,
            score INTEGER, summary TEXT, red_flags TEXT,
            first_seen TEXT,
            status TEXT DEFAULT 'new'
        )"""
    )
    # Databases made by the first version have no status column, so add it
    cols = [row[1] for row in conn.execute("PRAGMA table_info(jobs)")]
    if "status" not in cols:
        conn.execute("ALTER TABLE jobs ADD COLUMN status TEXT DEFAULT 'new'")
        conn.commit()
    return conn


def is_known(conn: sqlite3.Connection, job_id: str) -> bool:
    return conn.execute("SELECT 1 FROM jobs WHERE id=?", (job_id,)).fetchone() is not None


def save(conn: sqlite3.Connection, job: dict, result: dict) -> None:
    conn.execute(
        """INSERT OR REPLACE INTO jobs
           (id, company, title, location, url, description,
            score, summary, red_flags, first_seen)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (
            job["id"], job["company"], job["title"], job["location"], job["url"],
            job["description"], result["score"], result["summary"],
            json.dumps(result["red_flags"]),  # list -> string for storage
            datetime.now(timezone.utc).isoformat(),
        ),
    )
    conn.commit()


def set_status(conn: sqlite3.Connection, job_id: str, status: str) -> None:
    if status not in STATUSES:
        raise ValueError(f"bad status: {status}")
    conn.execute("UPDATE jobs SET status=? WHERE id=?", (status, job_id))
    conn.commit()


# --- queries used by the dashboard ---------------------------------------------

def list_jobs(conn, status: str = "new", min_score: int = 0, query: str = "") -> list[dict]:
    sql = ("SELECT id, company, title, location, url, description, score, summary, "
           "red_flags, first_seen, COALESCE(status, 'new') FROM jobs WHERE score >= ?")
    args: list = [min_score]
    if status != "all":
        sql += " AND COALESCE(status, 'new') = ?"
        args.append(status)
    if query:
        sql += " AND (title LIKE ? OR company LIKE ? OR location LIKE ?)"
        args += [f"%{query}%"] * 3
    sql += " ORDER BY score DESC, first_seen DESC LIMIT 500"

    keys = ["id", "company", "title", "location", "url", "description",
            "score", "summary", "red_flags", "first_seen", "status"]
    jobs = []
    for row in conn.execute(sql, args):
        job = dict(zip(keys, row))
        job["red_flags"] = json.loads(job["red_flags"]) if job["red_flags"] else []
        jobs.append(job)
    return jobs


def status_counts(conn) -> dict:
    counts = {s: 0 for s in STATUSES}
    for status, n in conn.execute("SELECT COALESCE(status,'new'), COUNT(*) FROM jobs GROUP BY 1"):
        counts[status] = n
    counts["all"] = sum(counts.values())
    return counts


# --- queries used by the command-line view ---------------------------------------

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
