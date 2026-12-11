# Job-search

Python tool that scans company job boards and uses AI to score each posting against a candidate profile.

## How it works
1. `fetchers.py` pulls postings from Greenhouse and Lever public job-board APIs and from the official USAJOBS API.
2. `job_scanner.py` filters by title and location so only relevant roles get scored.
3. `scorer.py` asks Claude to rate each new posting 0-100 against your profile, with a one-line reason and any red flags.
4. `storage.py` saves results to a local SQLite database so a posting is never scored twice.

## Setup
```
pip install -r requirements.txt
```
1. Copy `profile.example.txt` to `profile.txt` and fill in your real details.
2. Set the `ANTHROPIC_API_KEY` environment variable. For federal jobs, also set `USAJOBS_API_KEY` and `USAJOBS_EMAIL` (free key from developer.usajobs.gov); without them the USAJOBS step is skipped.
3. Edit `config.py` with the company boards and title keywords you want.

## Usage
```
python job_scanner.py            # scan, score new postings, print best matches
python job_scanner.py --top 20   # show the 20 best stored jobs
```

## Roadmap
- Resume tailoring per posting
- Scheduled background runs
- Dashboard view
