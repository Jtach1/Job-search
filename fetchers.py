"""
Pulls job postings from company boards.

Greenhouse and Lever both publish public JSON for their job boards, so we
can read them with plain HTTP requests. No scraping and no login needed,
which is also why this is safer than scraping LinkedIn or Indeed.

Each fetcher returns a list of dicts with the same keys, so the rest of
the program doesn't care which board a job came from.
"""

import html
import re

import requests

import config

HEADERS = {"User-Agent": "personal-job-scanner/0.1"}


def strip_html(text: str) -> str:
    """Descriptions come back as escaped HTML. Turn them into plain text."""
    text = html.unescape(text or "")
    text = re.sub(r"<[^>]+>", " ", text)       # drop tags
    return re.sub(r"\s+", " ", text).strip()   # collapse whitespace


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
            "description": f"{j.get('descriptionPlain', '')} {extra}".strip(),
        })
    return jobs


def fetch_all() -> list[dict]:
    """Fetch every configured board. One broken board shouldn't stop the rest."""
    jobs = []
    for slug in config.GREENHOUSE:
        try:
            jobs += fetch_greenhouse(slug)
        except Exception as e:
            print(f"  skipped greenhouse/{slug}: {e}")
    for slug in config.LEVER:
        try:
            jobs += fetch_lever(slug)
        except Exception as e:
            print(f"  skipped lever/{slug}: {e}")
    return jobs
