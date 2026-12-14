"""
Merges the same job when it arrives from more than one place.

A company's Greenhouse board, an Indeed alert, and a LinkedIn alert often list the very same opening.
Jobs are grouped when the company and title match and the locations don't contradict each other.
Nothing is deleted. Every copy stays in the database, and the dashboard shows one row with all
its sources. When two jobs aren't clearly the same, they stay separate.
"""

import re

_COMPANY_SUFFIX = {"inc", "llc", "corp", "corporation", "co", "company", "ltd", "limited", "the", "plc"}


def company_key(name: str) -> str:
    words = [w for w in re.findall(r"[a-z0-9]+", (name or "").lower()) if w not in _COMPANY_SUFFIX]
    return "".join(words)  # "Arctic Wolf, Inc." and the board name "arcticwolf" both become "arcticwolf"


def title_key(title: str) -> str:
    t = re.sub(r"\([^)]*\)", " ", (title or "").lower())  # drop "(Remote)" and similar
    return " ".join(re.findall(r"[a-z0-9]+", t))


def _city(loc: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (loc or "").lower().split(",")[0])


def _remote(loc: str) -> bool:
    return "remote" in (loc or "").lower()


def _locations_agree(a: str, b: str) -> bool:
    if not a.strip() or not b.strip():
        return True  # nothing to contradict
    if _remote(a) and _remote(b):
        return True
    if _remote(a) != _remote(b):
        return False
    return _city(a) == _city(b)


def group(jobs: list[dict]) -> list[list[dict]]:
    """Split jobs into groups of the same posting. Order within and between groups follows the input."""
    buckets: dict[tuple, list[list[dict]]] = {}
    out: list[list[dict]] = []
    for job in jobs:
        key = (company_key(job.get("company", "")), title_key(job.get("title", "")))
        if not key[0] or not key[1]:
            out.append([job])  # not enough to match on
            continue
        for g in buckets.setdefault(key, []):
            if _locations_agree(g[0].get("location", ""), job.get("location", "")):
                g.append(job)
                break
        else:
            g = [job]
            buckets[key].append(g)
            out.append(g)
    return out
