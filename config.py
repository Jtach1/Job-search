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
# The extra names below are educated guesses at security-heavy employers. A name that
# isn't a real board is skipped (the scan log says which), and `python check_boards.py --config`
# tests every name here and tells you which ones actually exist and have matching jobs.
GREENHOUSE = [
    "cloudflare", "okta", "datadog", "sentinelone", "tanium", "zscaler", "wizinc",
    "huntress", "expel", "arcticwolf", "abnormalsecurity", "redcanary", "axonius",
    "cybereason", "rubrik", "netskope", "coalfire", "securityscorecard", "dragos",
    "gitlab", "coinbase", "robinhood", "twilio", "dropbox", "elastic", "pagerduty",
]
LEVER = ["palantir"]
# Ashby is a newer job-board system that many startups use. Same idea: the name comes from
# jobs.ashbyhq.com/<name>.
ASHBY = ["snyk", "vanta", "drata", "1password"]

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
    # cleared and contractor wording
    r"cyber defense", r"network defense", r"information assurance", r"\bisso\b",
    r"information system security", r"security control assessor", r"\bcnd\b",
]
# Filtering out senior/management titles up front saves API calls on jobs
# that would score low anyway.
TITLE_EXCLUDE = [
    r"\bsenior\b", r"\bsr\.?\b", r"\bstaff\b", r"\bprincipal\b", r"\blead\b",
    r"\bmanager\b", r"\bdirector\b", r"\bhead of\b", r"\barchitect\b",
]

# If this list is empty, every location is kept. Otherwise the posting's
# location must contain at least one of these (lowercase). Empty = willing to
# relocate anywhere, plus remote and hybrid.
LOCATION_KEYWORDS = []

# Locations to skip even when the list above is empty: anything outside the US.
# Matched as whole words in the lowercase location text. Add more as you see them.
LOCATION_EXCLUDE = [
    "emea", "apac", "latam", "uk", "united kingdom", "london", "ireland", "dublin",
    "germany", "berlin", "munich", "france", "paris", "spain", "madrid", "italy",
    "netherlands", "amsterdam", "poland", "warsaw", "israel", "tel aviv", "india",
    "bangalore", "bengaluru", "pune", "hyderabad", "singapore", "japan", "tokyo",
    "australia", "sydney", "canada", "toronto", "vancouver", "montreal", "brazil",
    "mexico", "philippines", "ukraine", "romania", "portugal", "lisbon", "sweden",
    "denmark", "norway", "finland", "switzerland", "zurich", "dubai", "uae",
]

# --- USAJOBS -----------------------------------------------------------------
# Needs USAJOBS_API_KEY and USAJOBS_EMAIL set as environment variables.
# Without them the USAJOBS step is skipped and everything else still runs.
USAJOBS_KEYWORDS = ["SOC analyst", "cybersecurity analyst", "information security analyst",
                    "cyber defense analyst", "information assurance", "IT specialist INFOSEC",
                    "security operations", "incident response"]
USAJOBS_DAYS_POSTED = 30  # only look at postings from the last N days (max 60)

# --- Email alerts ----------------------------------------------------------------
# Reads the dedicated inbox that receives your Indeed and LinkedIn job alerts.
# Needs EMAIL_ADDRESS and EMAIL_APP_PASSWORD set as environment variables.
# Without them the email step is skipped and everything else still runs.
# Mail server for your provider:
#   Gmail: imap.gmail.com   Yahoo: imap.mail.yahoo.com   iCloud: imap.mail.me.com
EMAIL_IMAP_HOST = "imap.gmail.com"
EMAIL_DAYS_BACK = 7                                  # how far back to read
EMAIL_SENDER_DOMAINS = ["indeed.com", "linkedin.com"]  # only emails from these are read

# --- Scoring -----------------------------------------------------------------
# "auto"     = use Claude if ANTHROPIC_API_KEY is set, otherwise the free keyword scorer
# "keywords" = always use the free keyword scorer (no API key, no cost)
# "claude"   = always use Claude (needs an API key and a few dollars of credit)
SCORER_MODE = "auto"

# --- Free keyword scorer settings ---------------------------------------------
# Certs you hold. Each key is a label, each value is a regex for how postings write it.
MY_CERTS = {
    "Security+": r"security\s?\+|sec\s?\+|comptia security",
    "CySA+": r"cysa\s?\+|cybersecurity analyst\s?\+",
    "Network+": r"network\s?\+|net\s?\+",
    "A+": r"(?<![\w])a\+",
    "Project+": r"project\s?\+",
    "Data+": r"data\s?\+",
}
# Other skills or tools you can honestly claim. Add your real ones (splunk, python, ...).
MY_SKILLS = ["siem", "incident response", "triage", "python", "networking", "active directory"]
# Clearance levels you hold, lowercase. Valid values: "secret", "top secret".
# Leave empty if you have none or it has lapsed. If you hold one, list it: jobs that need it get
# a bonus instead of a penalty, and show a green "you have it" tag in the dashboard.
CLEARANCE_HELD = ["secret"]
# Certs you do NOT have. If a posting mentions one, it gets flagged and docked a little.
CERTS_I_LACK = ["cissp", "cism", "ceh", "gcih", "gcia", "gsec", "oscp", "casp"]

MIN_SCORE_TO_SHOW = 60  # only print new jobs at or above this score
MODEL = os.getenv("SCORER_MODEL", "claude-sonnet-5-5")  # override with an env var if needed

# --- Files -------------------------------------------------------------------
# --- Dashboard -----------------------------------------------------------------
DASHBOARD_PORT = 5000
SCAN_ON_START = True  # run a scan as soon as the dashboard opens
AI_SCORES_PER_SCAN = 60  # most jobs Claude scores per scan (caps cost). Extras are scored
                         # for free by keywords now and get AI-scored on a later scan.
AI_WORKERS = 4  # how many Claude scoring calls run at the same time (1 = one at a time)
AUTO_SCAN_HOURS = 4  # re-scan this often while the dashboard is open. 0 turns it off.

# Desktop pop-up (Windows) when a scan finds brand-new jobs scoring at least this much.
# Only automatic scans notify; when you click Scan now you're already looking at the page.
NOTIFY = True
NOTIFY_MIN_SCORE = 80

# --- Application tracker -----------------------------------------------------------
# When you mark a job Applied, a follow-up reminder is set this many days out.
FOLLOW_UP_DAYS = 7

# --- Resume tailoring ----------------------------------------------------------
RESUME_PATH = "master_resume.json"   # your resume, saved once from the dashboard
RESUME_DOCX = "master_resume.docx"   # a copy of your original Word file, so its layout can be kept
TAILORED_DIR = "tailored_resumes"    # tailored .docx files are saved here too

DB_PATH = "jobs.db"
PROFILE_PATH = "profile.txt"
