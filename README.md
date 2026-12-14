# Job-search

Python tool that scans company job boards and uses AI to score each posting against a candidate profile.

## How it works
1. `fetchers.py` pulls postings from Greenhouse, Lever and Ashby public job-board APIs and from the official USAJOBS API. `email_alerts.py` also reads Indeed and LinkedIn job-alert emails from a dedicated email inbox, since those sites don't allow scraping.
2. `job_scanner.py` filters by title and location so only relevant roles get scored.
3. Each new posting gets a 0-100 fit score. `scorer.py` asks Claude (needs an API key); `keyword_scorer.py` is a free rule-based alternative that checks certs, entry-level wording, required years, and clearance. `SCORER_MODE` in `config.py` picks which.
4. `storage.py` saves results to a local SQLite database so a posting is never scored twice, and tracks what you've done with each job.
5. `dashboard.py` is a local Flask web dashboard: a sortable table of jobs with posted date, location, a short summary of what the job is, and your fit score.
6. `resume.py` saves your resume once and tailors it to any job on request, producing a new .docx each time. It only rewords facts already in your resume; anything it invents (employers, skills, numbers, credentials) is stripped out before the file is made. It also writes cover letters with the same fact check, and never calls a finished degree "in progress".
7. Application tracker: marking a job Applied stamps the date and sets a follow-up reminder (`FOLLOW_UP_DAYS`). The Details button holds notes, dates, and a box to paste the full posting for email-alert jobs, which only arrive with a title.
8. `dedupe.py` folds copies of the same job (company board + Indeed + LinkedIn) into one row that lists every source. `clearance.py` spots clearance wording; set `CLEARANCE_HELD` in `config.py` so jobs needing a clearance you hold score higher and get a green tag.
9. `notify.py` shows a Windows pop-up when an automatic scan finds new jobs scoring `NOTIFY_MIN_SCORE` or higher.

## Setup
```
pip install -r requirements.txt
```
1. Copy `profile.example.txt` to `profile.txt` and fill in your real details.
2. Set the `ANTHROPIC_API_KEY` environment variable. For federal jobs, also set `USAJOBS_API_KEY` and `USAJOBS_EMAIL` (free key from developer.usajobs.gov); without them the USAJOBS step is skipped. For email alerts, set `EMAIL_ADDRESS` and `EMAIL_APP_PASSWORD` (an app password) and your provider's `EMAIL_IMAP_HOST` in `config.py`.
3. Edit `config.py` with the company boards and title keywords you want.

## Usage
Dashboard (recommended): double-click `start.bat` (no black window; `start_debug.bat` keeps one open for errors), or run
```
python dashboard.py
```
It opens in your browser at http://127.0.0.1:5000. Click **Resume** once to add your resume, click **Scan now**, and use **Tailor resume** on any row to get a tailored .docx (also saved in `tailored_resumes/`). Mark jobs Saved, Applied, or Hidden. AI summaries and tailoring need `ANTHROPIC_API_KEY`; without it the table still works with free keyword scoring. While it's open it re-scans every few hours (`AUTO_SCAN_HOURS` in `config.py`).

To find more companies, or to check which names in `config.py` are real boards:
```
python check_boards.py "Arctic Wolf" Expel Huntress
python check_boards.py --config
```

One-file program (Windows): run `build_exe.bat` once. It builds `dist\JobScanner.exe`, which you can double-click with no Python needed. Put it in its own folder; it keeps its database and resume files next to itself. API keys still come from your Windows environment variables.

Command line:
```
python job_scanner.py            # scan, score new postings, print best matches
python job_scanner.py --top 20   # show the 20 best stored jobs
```

## Roadmap
- Email-alert jobs only arrive with a title, so pasting the posting (Details button) gives the best tailoring
- Auto-apply is deliberately left out
