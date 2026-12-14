"""
Job scanner: fetch postings, filter them, score the new ones, show the best.

Most people will use the dashboard (dashboard.py). This file holds the scan
logic that the dashboard calls, and it also works on its own:

    python job_scanner.py             scan, score new postings, print top matches
    python job_scanner.py --top 20    show the 20 best jobs already stored
"""

import argparse
import json
import os
import re
import time
from collections import Counter

import ai
import config
import resume
import storage
from fetchers import fetch_all
from keyword_scorer import score_job_keywords
from scorer import score_job


def filter_reason(job: dict) -> str | None:
    """Why a posting got dropped, or None if it passes. Cheap checks only,
    so we never pay to score jobs that were never going to fit."""
    title = job["title"].lower()
    if not any(re.search(p, title) for p in config.TITLE_INCLUDE):
        return "title doesn't match"
    if any(re.search(p, title) for p in config.TITLE_EXCLUDE):
        return "senior or management title"
    loc = job["location"].lower()
    # A posting with no location listed is kept rather than guessed at
    if loc:
        if config.LOCATION_KEYWORDS and not any(k in loc for k in config.LOCATION_KEYWORDS):
            return "location"
        if any(re.search(rf"\b{re.escape(k)}\b", loc) for k in config.LOCATION_EXCLUDE):
            return "outside the US"
    return None


def passes_filters(job: dict) -> bool:
    return filter_reason(job) is None


def pick_scorer():
    """Claude is more accurate, keywords are free. Returns (use_claude, client, profile)."""
    has_key = bool(os.getenv("ANTHROPIC_API_KEY"))
    mode = config.SCORER_MODE
    use_claude = mode == "claude" or (mode == "auto" and has_key)
    if mode == "claude" and not has_key:
        raise RuntimeError("SCORER_MODE is 'claude' but ANTHROPIC_API_KEY isn't set.")
    if not use_claude:
        return False, None, ""

    # What the scorer knows about you: profile.txt (if you made one) plus your saved resume
    profile = ""
    if os.path.exists(config.PROFILE_PATH):
        with open(config.PROFILE_PATH, encoding="utf-8") as f:
            profile = f.read()
    resume_text = resume.master_text()
    if resume_text:
        profile += "\n\nRESUME:\n" + resume_text
    if not profile.strip():
        raise RuntimeError("Add your resume in the dashboard (Resume button) or create profile.txt first.")
    return True, ai.get_client(), profile


def run_scan(log=print) -> dict:
    """Run one full scan. `log` receives progress messages, so the command line
    can print them and the dashboard can show them. Returns a stats dict."""
    conn = storage.init_db()
    use_claude, client, profile = pick_scorer()
    scorer_name = "Claude" if use_claude else "free keyword scorer"
    log(f"Scorer: {scorer_name}")

    log("Fetching postings...")
    all_jobs = fetch_all()

    rejected = Counter()
    matched = []
    for job in all_jobs:
        reason = filter_reason(job)
        if reason:
            rejected[reason] += 1
        else:
            matched.append(job)
    new = [j for j in matched if not storage.is_known(conn, j["id"])]
    log(f"{len(all_jobs)} fetched, {len(matched)} passed filters, {len(new)} new")

    scored_ids = []
    for i, job in enumerate(new, 1):
        log(f"Scoring {i}/{len(new)}: {job['title']} @ {job['company']}")
        try:
            result = (score_job(client, profile, job) if use_claude
                      else score_job_keywords(job))
        except Exception as e:
            # Not saving it means it gets retried on the next run
            log(f"  scoring failed, will retry next run: {e}")
            continue
        storage.save(conn, job, result)
        scored_ids.append(job["id"])
        if use_claude:
            time.sleep(0.5)  # small pause to stay well under rate limits

    conn.close()
    return {
        "scorer": scorer_name,
        "fetched": len(all_jobs),
        "passed": len(matched),
        "new": len(new),
        "scored": len(scored_ids),
        "rejected": dict(rejected),
        "scored_ids": scored_ids,
    }


def print_rows(rows: list[tuple]) -> None:
    if not rows:
        print("  (nothing to show)")
        return
    for company, title, location, url, score, summary, flags in rows:
        flags = json.loads(flags) if flags else []
        print(f"\n[{score:>3}] {title}  |  {company}  |  {location}")
        print(f"      {summary}")
        if flags:
            print(f"      flags: {'; '.join(flags)}")
        print(f"      {url}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--top", type=int, help="show the top N stored jobs and exit")
    args = ap.parse_args()

    conn = storage.init_db()
    if args.top:
        print_rows(storage.top_jobs(conn, args.top))
        return

    try:
        stats = run_scan()
    except RuntimeError as e:
        raise SystemExit(str(e))

    if stats["rejected"]:
        removed = ", ".join(f"{n} {why}" for why, n in stats["rejected"].items())
        print(f"Filtered out: {removed}")
    print(f"\nNew matches scoring {config.MIN_SCORE_TO_SHOW}+:")
    if stats["scored_ids"]:
        print_rows(storage.jobs_by_ids(conn, stats["scored_ids"], config.MIN_SCORE_TO_SHOW))
    else:
        print("  (no new postings this run)")


if __name__ == "__main__":
    main()
