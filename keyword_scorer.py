"""
Free scorer: rates a posting 0-100 using keyword rules, no API needed.

It is much simpler than the Claude scorer. It can't read between the
lines, but it catches the big things: certs you hold, entry-level
wording, required years of experience, and clearance requirements.
All the numbers below are easy to tweak.
"""

import re

import clearance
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
    # Each part is one line of the breakdown shown in the dashboard. The score is their sum.
    parts = [{"label": "Title matches your target roles", "points": 40,
              "note": "Starting score for passing the title filter"}]
    reasons, flags = [], []

    # Certs I hold, +8 each (max 24)
    hits = [name for name, rx in config.MY_CERTS.items() if re.search(rx, text)]
    if hits:
        parts.append({"label": "Certs you hold", "points": min(8 * len(hits), 24),
                      "note": ", ".join(hits) + " (+8 each, max +24)"})
        reasons.append("mentions your certs: " + ", ".join(hits))

    # Other skills, +3 each (max 12)
    skills = [s for s in config.MY_SKILLS if s.lower() in text]
    if skills:
        parts.append({"label": "Skill matches", "points": min(3 * len(skills), 12),
                      "note": ", ".join(skills[:5]) + " (+3 each, max +12)"})
        reasons.append("skill matches: " + ", ".join(skills[:4]))

    # Entry-level wording
    if any(re.search(p, text) for p in ENTRY_SIGNALS):
        parts.append({"label": "Entry-level wording", "points": 10,
                      "note": "Mentions junior, entry level, tier 1, or a low federal grade"})
        reasons.append("entry-level wording")

    # Veteran-friendly wording or DoD cert baselines (Sec+ satisfies 8570)
    if any(re.search(p, text) for p in VETERAN_SIGNALS):
        parts.append({"label": "Veteran / DoD wording", "points": 6,
                      "note": "Mentions veterans, military, or DoD 8570/8140"})
        reasons.append("veteran/DoD wording")

    # Required experience
    years = _required_years(text)
    if years is not None and years >= 3:
        parts.append({"label": "Experience required", "points": -20 if years < 5 else -35,
                      "note": f"Asks for {years}+ years of experience"})
        flags.append(f"asks for {years}+ years of experience")

    # Clearance: a gap if you lack it, a plus if you hold it (fewer applicants qualify)
    need = clearance.needed(text)
    if need and need["level"] != "unspecified":
        lvl = need["level"]
        if clearance.held(lvl):
            if not need["soft"]:
                parts.append({"label": "Clearance you hold", "points": 8,
                              "note": f"Needs a {lvl} clearance, which you have, so fewer applicants qualify"})
                reasons.append(f"{lvl} clearance you hold")
        elif not need["soft"]:
            parts.append({"label": "Clearance required", "points": -25,
                          "note": f"Needs a {lvl} clearance (set CLEARANCE_HELD in config.py if you have one)"})
            flags.append(f"requires {lvl} clearance")

    # Certs I don't have
    lacking = [c for c in config.CERTS_I_LACK if re.search(rf"\b{re.escape(c)}\b", text)]
    if lacking:
        parts.append({"label": "Certs you lack", "points": -5 * len(lacking),
                      "note": ", ".join(c.upper() for c in lacking) + " (-5 each)"})
        flags.append("mentions certs you lack: " + ", ".join(c.upper() for c in lacking))

    score = max(0, min(100, sum(p["points"] for p in parts)))
    summary = ("Keyword match: " + "; ".join(reasons)) if reasons else "Keyword match: no strong signals"
    return {"score": score, "summary": summary, "red_flags": flags,
            "job_summary": quick_summary(job), "breakdown": parts}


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
