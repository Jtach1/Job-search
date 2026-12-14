"""
Free scorer: rates a posting 0-100 using keyword rules, no API needed.

It is much simpler than the Claude scorer. It can't read between the
lines, but it catches the big things: certs you hold, entry-level
wording, required years of experience, and clearance requirements.
All the numbers below are easy to tweak.
"""

import re

import config

# Spelled-out numbers show up a lot in federal postings ("one year of experience")
_NUMBER_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
                 "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}

ENTRY_SIGNALS = [r"entry[- ]level", r"\bjunior\b", r"\btier ?1\b", r"\bl1\b",
                 r"\bassociate\b", r"\bgs-?(5|7|9)\b", r"\bearly career\b", r"\bnew grad"]
VETERAN_SIGNALS = [r"\bveteran", r"\bmilitary\b", r"\b8570\b", r"\b8140\b"]


def _required_years(text: str) -> int | None:
    """Smallest 'N years ... experience' figure in the posting, or None."""
    found = []
    pattern = r"(\d+|" + "|".join(_NUMBER_WORDS) + r")\+?\s*(?:or more\s*)?years?[^.]{0,80}?experience"
    for m in re.finditer(pattern, text):
        n = m.group(1)
        found.append(int(n) if n.isdigit() else _NUMBER_WORDS[n])
    # min() because postings often list a minimum and a "preferred" higher number
    return min(found) if found else None


def score_job_keywords(job: dict) -> dict:
    text = f"{job['title']} {job['description']}".lower()
    score = 40  # baseline: the title already passed the filters
    reasons, flags = [], []

    # Certs I hold, +8 each (max 24)
    hits = [name for name, rx in config.MY_CERTS.items() if re.search(rx, text)]
    if hits:
        score += min(8 * len(hits), 24)
        reasons.append("mentions your certs: " + ", ".join(hits))

    # Other skills, +3 each (max 12)
    skills = [s for s in config.MY_SKILLS if s.lower() in text]
    if skills:
        score += min(3 * len(skills), 12)
        reasons.append("skill matches: " + ", ".join(skills[:4]))

    # Entry-level wording
    if any(re.search(p, text) for p in ENTRY_SIGNALS):
        score += 10
        reasons.append("entry-level wording")

    # Veteran-friendly wording or DoD cert baselines (Sec+ satisfies 8570)
    if any(re.search(p, text) for p in VETERAN_SIGNALS):
        score += 6
        reasons.append("veteran/DoD wording")

    # Required experience
    years = _required_years(text)
    if years is not None and years >= 3:
        score -= 20 if years < 5 else 35
        flags.append(f"asks for {years}+ years of experience")

    # Clearance
    needs = None
    if re.search(r"top secret|ts/sci", text):
        needs = "top secret"
    elif re.search(r"\bsecret\b.{0,20}clearance|clearance.{0,20}\bsecret\b|active secret", text):
        needs = "secret"
    if needs and needs not in config.CLEARANCE_HELD:
        score -= 25
        flags.append(f"requires {needs} clearance")

    # Certs I don't have
    lacking = [c for c in config.CERTS_I_LACK if re.search(rf"\b{re.escape(c)}\b", text)]
    if lacking:
        score -= 5 * len(lacking)
        flags.append("mentions certs you lack: " + ", ".join(c.upper() for c in lacking))

    score = max(0, min(100, score))
    summary = ("Keyword match: " + "; ".join(reasons)) if reasons else "Keyword match: no strong signals"
    return {"score": score, "summary": summary, "red_flags": flags,
            "job_summary": quick_summary(job)}


def quick_summary(job: dict) -> str:
    """Free stand-in for the AI summary: the first couple of real sentences of the
    posting. Returns '' when the posting text is too thin (like email alerts)."""
    text = job.get("description", "") or ""
    # USAJOBS descriptions start with "Agency: X. Pay grade: GS. Pay: A to B." metadata
    text = re.sub(r"^Agency: .*?\. Pay grade: .*?\. Pay: .*?\.\s*", "", text)
    if len(text) < 150:
        return ""
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if 40 <= len(s.strip()) <= 260]
    return " ".join(sentences[:2])
