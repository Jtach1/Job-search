"""
Security clearance wording in postings, and whether you hold what they ask for.

Cleared jobs are a real edge for you: fewer people qualify, and many are junior SOC roles.
Set CLEARANCE_HELD in config.py (for example ["secret"]) so the scorer treats a clearance you
hold as a plus instead of a gap.
"""

import re

import config

# "ability to obtain / eligible for" a clearance doesn't need one on day one
_SOFT = re.compile(r"obtain|eligib|ability to|able to|capable of|willing to|must be able")


def needed(text: str) -> dict | None:
    """What clearance a posting mentions. Returns {"level": "top secret"|"secret"|"unspecified",
    "soft": bool} or None. soft=True means 'be eligible to get one', not 'already have one'."""
    t = (text or "").lower()
    m = re.search(r"top secret|ts\s*/\s*sci|\bts/sci\b", t.replace(" / ", "/"))
    level = "top secret" if m else None
    if not m:
        m = (re.search(r"\bsecret\b.{0,20}clearance|clearance.{0,20}\bsecret\b|active secret|\bsecret level\b", t))
        level = "secret" if m else None
    if not m:
        m = re.search(r"security clearance|clearance (?:is )?required|\bdod clearance\b|active clearance", t)
        level = "unspecified" if m else None
    if not m:
        return None
    around = t[max(0, m.start() - 60):m.start()]
    return {"level": level, "soft": bool(_SOFT.search(around))}


def held(level: str) -> bool:
    """Do you hold what a posting asks for? A top secret clearance covers secret jobs too."""
    mine = {c.lower() for c in config.CLEARANCE_HELD}
    if level == "secret":
        return "secret" in mine or "top secret" in mine
    if level == "top secret":
        return "top secret" in mine
    return bool(mine)  # level not stated: assume it's something you could meet if you hold any
