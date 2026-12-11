"""
Job scanner: fetch postings, filter them, score the new ones, show the best.

Usage:
    python job_scanner.py             scan, score new postings, print top matches
    python job_scanner.py --top 20    just show the 20 best jobs already stored
"""

import argparse
import json
import os
import re
import time

import anthropic

import config
import storage
from fetchers import fetch_all
from scorer import score_job


def passes_filters(job: dict) -> bool:
    """Cheap checks first, so we only pay to score jobs worth scoring."""
    title = job["title"].lower()
    if not any(re.search(p, title) for p in config.TITLE_INCLUDE):
        return False
    if any(re.search(p, title) for p in config.TITLE_EXCLUDE):
        return False
    if config.LOCATION_KEYWORDS:
        loc = job["location"].lower()
        # A posting with no location listed is kept rather than guessed at
        if loc and not any(k in loc for k in config.LOCATION_KEYWORDS):
            return False
    return True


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

    # Viewing stored results doesn't need an API key, so handle it first
    if args.top:
        print_rows(storage.top_jobs(conn, args.top))
        return

    if not os.getenv("ANTHROPIC_API_KEY"):
        raise SystemExit("Set ANTHROPIC_API_KEY first.")
    with open(config.PROFILE_PATH, encoding="utf-8") as f:
        profile = f.read()
    client = anthropic.Anthropic()

    print("Fetching postings...")
    all_jobs = fetch_all()
    matched = [j for j in all_jobs if passes_filters(j)]
    new = [j for j in matched if not storage.is_known(conn, j["id"])]
    print(f"  {len(all_jobs)} fetched, {len(matched)} passed filters, {len(new)} new")

    scored_ids = []
    for i, job in enumerate(new, 1):
        print(f"  scoring {i}/{len(new)}: {job['title']} @ {job['company']}")
        try:
            result = score_job(client, profile, job)
        except Exception as e:
            # Not saving it means it gets retried on the next run
            print(f"    scoring failed, will retry next run: {e}")
            continue
        storage.save(conn, job, result)
        scored_ids.append(job["id"])
        time.sleep(0.5)  # small pause to stay well under rate limits

    print(f"\nNew matches scoring {config.MIN_SCORE_TO_SHOW}+:")
    if scored_ids:
        print_rows(storage.jobs_by_ids(conn, scored_ids, config.MIN_SCORE_TO_SHOW))
    else:
        print("  (no new postings this run)")


if __name__ == "__main__":
    main()
