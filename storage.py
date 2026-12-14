"""
SQLite storage.

The database does three jobs: it remembers which postings we've already
scored (so we never pay to score the same job twice), it keeps the scores,
and it tracks what you've done with each job (new, saved, applied, hidden).
"""

import json
import sqlite3
from datetime import date, datetime, timedelta, timezone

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
            status TEXT DEFAULT 'new',
            posted TEXT DEFAULT '',
            job_summary TEXT DEFAULT '',
            scored_by TEXT DEFAULT '',
            breakdown TEXT DEFAULT '',
            notes TEXT DEFAULT '',
            applied_on TEXT DEFAULT '',
            follow_up TEXT DEFAULT ''
        )"""
    )
    # Databases made by older versions lack newer columns, so add whatever is missing
    cols = [row[1] for row in conn.execute("PRAGMA table_info(jobs)")]
    for name, definition in (("status", "TEXT DEFAULT 'new'"),
                             ("posted", "TEXT DEFAULT ''"),
                             ("job_summary", "TEXT DEFAULT ''"),
                             ("scored_by", "TEXT DEFAULT ''"),
                             ("breakdown", "TEXT DEFAULT ''"),
                             ("notes", "TEXT DEFAULT ''"),
                             ("applied_on", "TEXT DEFAULT ''"),
                             ("follow_up", "TEXT DEFAULT ''")):
        if name not in cols:
            conn.execute(f"ALTER TABLE jobs ADD COLUMN {name} {definition}")
    conn.commit()
    return conn


def known_state(conn: sqlite3.Connection, job_id: str) -> tuple[str, bool] | None:
    """None if we've never seen this job. Otherwise (who scored it, whether it has a breakdown)."""
    row = conn.execute("SELECT COALESCE(scored_by, ''), COALESCE(breakdown, '') FROM jobs WHERE id=?",
                       (job_id,)).fetchone()
    return None if row is None else (row[0], row[1] not in ("", "[]"))


def fill_posted(conn: sqlite3.Connection, job_id: str, posted: str) -> None:
    """Older rows saved before dates existed get their date filled in."""
    if posted:
        conn.execute("UPDATE jobs SET posted=? WHERE id=? AND COALESCE(posted,'')=''", (posted, job_id))
        conn.commit()


def update_scores(conn: sqlite3.Connection, job_id: str, result: dict) -> None:
    """Re-score an existing job without touching its status (saved, applied, hidden)."""
    conn.execute(
        "UPDATE jobs SET score=?, summary=?, red_flags=?, job_summary=?, scored_by=?, breakdown=? WHERE id=?",
        (result["score"], result["summary"], json.dumps(result["red_flags"]),
         result.get("job_summary", "") or "", result.get("scored_by", ""),
         json.dumps(result.get("breakdown", [])), job_id))
    conn.commit()


def save(conn: sqlite3.Connection, job: dict, result: dict) -> None:
    conn.execute(
        """INSERT OR REPLACE INTO jobs
           (id, company, title, location, url, description,
            score, summary, red_flags, first_seen, posted, job_summary, scored_by, breakdown)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            job["id"], job["company"], job["title"], job["location"], job["url"],
            job["description"], result["score"], result["summary"],
            json.dumps(result["red_flags"]),  # list -> string for storage
            datetime.now(timezone.utc).isoformat(),
            job.get("posted", "") or "", result.get("job_summary", "") or "",
            result.get("scored_by", ""), json.dumps(result.get("breakdown", [])),
        ),
    )
    conn.commit()


def set_status(conn: sqlite3.Connection, job_id: str, status: str) -> None:
    if status not in STATUSES:
        raise ValueError(f"bad status: {status}")
    conn.execute("UPDATE jobs SET status=? WHERE id=?", (status, job_id))
    if status == "applied":
        # Stamp today's date and a follow-up reminder, but never overwrite dates you set yourself
        today = date.today()
        conn.execute("UPDATE jobs SET applied_on=? WHERE id=? AND COALESCE(applied_on,'')=''",
                     (today.isoformat(), job_id))
        if config.FOLLOW_UP_DAYS > 0:
            conn.execute("UPDATE jobs SET follow_up=? WHERE id=? AND COALESCE(follow_up,'')=''",
                         ((today + timedelta(days=config.FOLLOW_UP_DAYS)).isoformat(), job_id))
    conn.commit()


def _valid_day(value: str) -> str:
    """Dates from the page must look like YYYY-MM-DD (or be empty)."""
    value = (value or "").strip()
    if value:
        date.fromisoformat(value)  # raises ValueError on anything else
    return value


def update_tracking(conn: sqlite3.Connection, job_id: str, notes: str, applied_on: str, follow_up: str) -> None:
    """Your own notes and dates for a job."""
    conn.execute("UPDATE jobs SET notes=?, applied_on=?, follow_up=? WHERE id=?",
                 (notes.strip()[:5000], _valid_day(applied_on), _valid_day(follow_up), job_id))
    conn.commit()


def set_description(conn: sqlite3.Connection, job_id: str, text: str) -> None:
    """Replace a job's posting text with the full text you pasted in. Scans never overwrite it."""
    conn.execute("UPDATE jobs SET description=? WHERE id=?", (text.strip()[:30000], job_id))
    conn.commit()


def follow_ups_due(conn: sqlite3.Connection) -> int:
    """How many applied jobs have a follow-up date of today or earlier."""
    return conn.execute("SELECT COUNT(*) FROM jobs WHERE status='applied' AND COALESCE(follow_up,'')<>'' "
                        "AND follow_up <= ?", (date.today().isoformat(),)).fetchone()[0]


# --- queries used by the dashboard ---------------------------------------------

_JOB_SELECT = ("SELECT id, company, title, location, url, description, score, summary, "
               "red_flags, first_seen, COALESCE(status, 'new'), COALESCE(posted, ''), "
               "COALESCE(job_summary, ''), COALESCE(scored_by, ''), COALESCE(breakdown, ''), "
               "COALESCE(notes, ''), COALESCE(applied_on, ''), COALESCE(follow_up, '') FROM jobs")
_JOB_KEYS = ["id", "company", "title", "location", "url", "description", "score", "summary",
             "red_flags", "first_seen", "status", "posted", "job_summary", "scored_by", "breakdown",
              "notes", "applied_on", "follow_up"]


def _row_to_job(row) -> dict:
    job = dict(zip(_JOB_KEYS, row))
    job["red_flags"] = json.loads(job["red_flags"]) if job["red_flags"] else []
    job["breakdown"] = json.loads(job["breakdown"]) if job["breakdown"] else []
    return job


def get_job(conn, job_id: str) -> dict | None:
    row = conn.execute(_JOB_SELECT + " WHERE id = ?", (job_id,)).fetchone()
    return _row_to_job(row) if row else None


def list_jobs(conn, status: str = "new", min_score: int = 0, query: str = "", limit: int = 500) -> list[dict]:
    sql = _JOB_SELECT + " WHERE score >= ?"
    args: list = [min_score]
    if status != "all":
        sql += " AND COALESCE(status, 'new') = ?"
        args.append(status)
    if query:
        sql += " AND (title LIKE ? OR company LIKE ? OR location LIKE ?)"
        args += [f"%{query}%"] * 3
    sql += " ORDER BY score DESC, first_seen DESC LIMIT ?"
    args.append(limit)
    return [_row_to_job(row) for row in conn.execute(sql, args)]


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
