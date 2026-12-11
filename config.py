"""
Settings for the job scanner.

Everything you'd want to tweak lives here, so you never have to dig
through the logic files just to change a company or a keyword.
"""

import os

# --- Where to look -----------------------------------------------------------
# Board slugs come from the careers URL:
#   boards.greenhouse.io/<slug>   or   jobs.lever.co/<slug>
# These are examples. Swap in the companies you actually care about.
# A slug that doesn't exist is skipped, so a typo won't crash the run.
GREENHOUSE = ["cloudflare", "okta"]
LEVER = ["palantir"]

# --- What to keep ------------------------------------------------------------
# A title has to match at least one INCLUDE pattern and none of the EXCLUDE ones.
# These are regexes, matched against the lowercased title.
TITLE_INCLUDE = [
    r"soc\b", r"security analyst", r"cyber ?security analyst", r"threat",
    r"incident response", r"detection", r"security operations",
    r"information security analyst", r"blue team", r"vulnerability",
    # federal titles are worded differently, e.g. "IT Specialist (INFOSEC)"
    r"infosec", r"cybersecurity", r"cyber security", r"information security",
    r"it specialist",
]
# Filtering out senior/management titles up front saves API calls on jobs
# that would score low anyway.
TITLE_EXCLUDE = [
    r"\bsenior\b", r"\bsr\.?\b", r"\bstaff\b", r"\bprincipal\b", r"\blead\b",
    r"\bmanager\b", r"\bdirector\b", r"\bhead of\b", r"\barchitect\b",
]

# If this list is empty, every location is kept. Otherwise the posting's
# location must contain at least one of these (lowercase).
LOCATION_KEYWORDS = [
    "remote", "massachusetts", ", ma", "boston", "united states",
    "multiple locations", "anywhere in the u",  # how USAJOBS labels nationwide/remote jobs
]

# --- USAJOBS -----------------------------------------------------------------
# Needs USAJOBS_API_KEY and USAJOBS_EMAIL set as environment variables.
# Without them the USAJOBS step is skipped and everything else still runs.
USAJOBS_KEYWORDS = ["SOC analyst", "cybersecurity analyst", "information security analyst"]
USAJOBS_DAYS_POSTED = 30  # only look at postings from the last N days (max 60)

# --- Scoring -----------------------------------------------------------------
MIN_SCORE_TO_SHOW = 60  # only print new jobs at or above this score
MODEL = os.getenv("SCORER_MODEL", "claude-sonnet-5-5")  # override with an env var if needed

# --- Files -------------------------------------------------------------------
DB_PATH = "jobs.db"
PROFILE_PATH = "profile.txt"
