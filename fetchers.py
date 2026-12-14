"""
Pulls job postings from company boards.

Greenhouse and Lever both publish public JSON for their job boards, so we
can read them with plain HTTP requests. No scraping and no login needed,
which is also why this is safer than scraping LinkedIn or Indeed.

Each fetcher returns a list of dicts with the same keys, so the rest of
the program doesn't care which board a job came from.
"""

import html
import os
import re
from datetime import datetime, timezone

import requests

import config

HEADERS = {"User-Agent": "personal-job-scanner/0.1"}


def strip_html(text: str) -> str:
    """Descriptions come back as escaped HTML. Turn them into plain text."""
    text = html.unescape(text or "")
    text = re.sub(r"<[^>]+>", " ", text)       # drop tags
    return re.sub(r"\s+", " ", text).strip()   # collapse whitespace


def to_date(value) -> str:
    """Turn an ISO timestamp or epoch-milliseconds into 'YYYY-MM-DD' (or '' if unknown)."""
    if not value:
        return ""
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000, timezone.utc).strftime("%Y-%m-%d")
    m = re.match(r"(\d{4}-\d{2}-\d{2})", str(value))
    return m.group(1) if m else ""


def fetch_greenhouse(slug: str) -> list[dict]:
    # content=true makes the API include the full job description
    url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"
    r = requests.get(url, headers=HEADERS, timeout=30)
    r.raise_for_status()

    jobs = []
    for j in r.json().get("jobs", []):
        jobs.append({
            # Prefix the id with the source so ids from different boards can't collide
            "id": f"gh:{slug}:{j['id']}",
            "company": slug,
            "title": j.get("title", ""),
            "location": (j.get("location") or {}).get("name", ""),
            "url": j.get("absolute_url", ""),
            "posted": to_date(j.get("first_published") or j.get("updated_at")),
            "description": strip_html(j.get("content", "")),
        })
    return jobs


def fetch_lever(slug: str) -> list[dict]:
    url = f"https://api.lever.co/v0/postings/{slug}?mode=json"
    r = requests.get(url, headers=HEADERS, timeout=30)
    r.raise_for_status()

    jobs = []
    for j in r.json():
        # Lever splits requirements/responsibilities into separate "lists",
        # so stitch them onto the main description.
        extra = " ".join(
            f"{section.get('text', '')} {strip_html(section.get('content', ''))}"
            for section in j.get("lists", [])
        )
        jobs.append({
            "id": f"lv:{slug}:{j['id']}",
            "company": slug,
            "title": j.get("text", ""),
            "location": (j.get("categories") or {}).get("location", "") or "",
            "url": j.get("hostedUrl", ""),
            "posted": to_date(j.get("createdAt")),
            "description": f"{j.get('descriptionPlain', '')} {extra}".strip(),
        })
    return jobs


def fetch_ashby(name: str) -> list[dict]:
    """Ashby's public job-board API. Same idea as Greenhouse and Lever."""
    url = f"https://api.ashbyhq.com/posting-api/job-board/{name}"
    r = requests.get(url, headers=HEADERS, timeout=30)
    r.raise_for_status()

    jobs = []
    for j in r.json().get("jobs", []):
        if j.get("isListed") is False:
            continue
        location = j.get("location") or ""
        if j.get("isRemote") and "remote" not in location.lower():
            location = f"{location} (Remote)".strip()
        link = j.get("jobUrl") or j.get("applyUrl") or ""
        jobs.append({
            "id": f"ab:{name}:{j.get('id') or link}",
            "company": name,
            "title": j.get("title", ""),
            "location": location,
            "url": link,
            "posted": to_date(j.get("publishedAt")),
            "description": j.get("descriptionPlain") or strip_html(j.get("descriptionHtml", "")),
        })
    return jobs


def _as_text(value) -> str:
    """USAJOBS returns some fields as a string and others as a list of strings."""
    if isinstance(value, list):
        value = " ".join(str(v) for v in value)
    return strip_html(str(value or ""))


def fetch_usajobs() -> list[dict]:
    """
    USAJOBS has an official API (free key from developer.usajobs.gov).
    The key and your email are read from environment variables so they
    never end up in the repo.
    """
    key = os.getenv("USAJOBS_API_KEY")
    email = os.getenv("USAJOBS_EMAIL")
    if not key or not email:
        print("  skipped usajobs: set USAJOBS_API_KEY and USAJOBS_EMAIL")
        return []

    # USAJOBS wants your email as the User-Agent so they can contact you if needed
    headers = {"User-Agent": email, "Authorization-Key": key}
    found = {}  # keyed by id so a job matching two keywords is only kept once

    for keyword in config.USAJOBS_KEYWORDS:
        params = {
            "Keyword": keyword,
            "DatePosted": config.USAJOBS_DAYS_POSTED,
            "ResultsPerPage": 100,
            "Fields": "Full",  # "Full" includes duties and qualifications
        }
        r = requests.get("https://data.usajobs.gov/api/search",
                         headers=headers, params=params, timeout=30)
        r.raise_for_status()

        items = r.json().get("SearchResult", {}).get("SearchResultItems", [])
        for item in items:
            d = item.get("MatchedObjectDescriptor", {})
            details = (d.get("UserArea") or {}).get("Details") or {}

            # Pay grade and salary help the scorer judge whether a job is entry level
            grade = ""
            if d.get("JobGrade"):
                grade = d["JobGrade"][0].get("Code", "")
            pay = ""
            if d.get("PositionRemuneration"):
                p = d["PositionRemuneration"][0]
                pay = f"{p.get('MinimumRange', '')} to {p.get('MaximumRange', '')}"

            description = " ".join([
                f"Agency: {d.get('OrganizationName', '')}.",
                f"Pay grade: {grade}. Pay: {pay}.",
                _as_text(details.get("JobSummary")),
                _as_text(details.get("MajorDuties")),
                _as_text(d.get("QualificationSummary")),
            ])

            job_id = f"usa:{item.get('MatchedObjectId')}"
            found[job_id] = {
                "id": job_id,
                "company": d.get("OrganizationName", "USAJOBS"),
                "title": d.get("PositionTitle", ""),
                "location": d.get("PositionLocationDisplay", ""),
                "url": d.get("PositionURI", ""),
                "posted": to_date(d.get("PublicationStartDate")),
                "description": description,
            }
    return list(found.values())


def fetch_all(log=print) -> list[dict]:
    """Fetch every configured board. One broken board shouldn't stop the rest."""
    jobs, missing = [], []
    boards = ([("gh", s, fetch_greenhouse) for s in config.GREENHOUSE]
              + [("lv", s, fetch_lever) for s in config.LEVER]
              + [("ab", s, fetch_ashby) for s in getattr(config, "ASHBY", [])])
    for tag, slug, fetch in boards:
        try:
            jobs += fetch(slug)
        except Exception:
            missing.append(f"{tag}/{slug}")
    if missing:
        log(f"Boards that didn't respond (wrong name, or none): {', '.join(missing)}")
    try:
        jobs += fetch_usajobs()
    except Exception as e:
        log(f"  skipped usajobs: {e}")
    try:
        import email_alerts  # imported here so the rest works without it
        jobs += email_alerts.fetch_email_jobs()
    except Exception as e:
        log(f"  skipped email alerts: {e}")
    return jobs
