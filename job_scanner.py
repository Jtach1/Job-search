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
from concurrent.futures import ThreadPoolExecutor, as_completed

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
    all_jobs = fetch_all(log)

    rejected = Counter()
    matched = []
    for job in all_jobs:
        reason = filter_reason(job)
        if reason:
            rejected[reason] += 1
        else:
            matched.append(job)
    # Work out what needs scoring: brand-new jobs, plus older jobs that only got the free
    # keyword score (so they can pick up an AI summary now that Claude is available).
    to_score = []  # (job, is_new)
    for job in matched:
        state = storage.known_state(conn, job["id"])
        if state is None:
            to_score.append((job, True))
            continue
        storage.fill_posted(conn, job["id"], job.get("posted", ""))
        scored_by, has_breakdown = state
        if use_claude and (scored_by != "claude" or not has_breakdown):
            to_score.append((job, False))  # upgrade to an AI score and summary
        elif not use_claude and not has_breakdown and scored_by != "claude":
            to_score.append((job, False))  # free re-score so it gets a breakdown
    new_count = sum(1 for _, is_new in to_score if is_new)
    log(f"{len(all_jobs)} fetched, {len(matched)} passed filters, {new_count} new")

    # Decide up front who gets the AI (limited per scan) and who gets the free scorer.
    ai_left = config.AI_SCORES_PER_SCAN if use_claude else 0
    work = []  # (job, is_new, with_ai)
    for job, is_new in to_score:
        with_ai = use_claude and ai_left > 0
        if use_claude and not with_ai and not is_new:
            continue  # out of AI budget: leave older jobs for the next scan
        if with_ai:
            ai_left -= 1
        if not is_new:
            # Keep any full posting text you pasted in, instead of the thinner copy from this fetch
            stored = storage.get_job(conn, job["id"])
            if stored and len(stored["description"]) > len(job.get("description", "")):
                job = {**job, "description": stored["description"]}
        work.append((job, is_new, with_ai))

    scored_ids, ai_count, new_hits = [], 0, []

    def finish(job, is_new, with_ai, result):
        """Save one result. Runs on this thread only, so the database never sees two writers."""
        nonlocal ai_count
        result["scored_by"] = "claude" if with_ai else "keywords"
        if is_new:
            storage.save(conn, job, result)
        else:
            storage.update_scores(conn, job["id"], result)
        scored_ids.append(job["id"])
        if is_new and result["score"] >= config.NOTIFY_MIN_SCORE:
            new_hits.append({"title": job["title"], "company": job["company"], "score": result["score"]})
        if with_ai:
            ai_count += 1
        log(f"Scored {len(scored_ids)}/{len(work)}: {job['title']} @ {job['company']}")

    # The free scorer is instant. Do those first so results show up right away.
    for job, is_new, with_ai in work:
        if not with_ai:
            finish(job, is_new, False, score_job_keywords(job))

    # Claude calls spend most of their time waiting on the network, so a few run at once.
    ai_work = [w for w in work if w[2]]
    if ai_work:
        with ThreadPoolExecutor(max_workers=max(1, config.AI_WORKERS)) as pool:
            futures = {pool.submit(score_job, client, profile, job): (job, is_new)
                       for job, is_new, _ in ai_work}
            for fut in as_completed(futures):
                job, is_new = futures[fut]
                try:
                    result = fut.result()
                except Exception as e:
                    # Not saving it means it gets retried on the next run
                    log(f"  scoring failed, will retry next run: {job['title']}: {e}")
                    continue
                finish(job, is_new, True, result)

    conn.close()
    return {
        "scorer": scorer_name,
        "fetched": len(all_jobs),
        "passed": len(matched),
        "new": new_count,
        "scored": len(scored_ids),
        "ai_scored": ai_count,
        "waiting_for_ai": max(0, sum(1 for _ in to_score) - len(scored_ids)) if use_claude else 0,
        "rejected": dict(rejected),
        "scored_ids": scored_ids,
        "new_hits": sorted(new_hits, key=lambda h: -h["score"]),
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
