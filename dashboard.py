"""
Local dashboard for the job scanner.

Run it, and it opens in your browser:   python dashboard.py
It only listens on your own computer (127.0.0.1), so nobody else can reach it.

The page is a single HTML file (PAGE, below) that talks to a few small JSON
endpoints. Scans run in a background thread so the page never freezes.
"""

import os
import socket
import sys
import threading
import time
import webbrowser
from datetime import datetime

from flask import Flask, Response, jsonify, request, send_file

import ai
import clearance
import config
import dedupe
import job_scanner
import notify
import resume
import storage
from keyword_scorer import quick_summary

APP_VERSION = "5"  # bumped when the page changes, so a stale copy still running can be spotted

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024  # resume uploads: 5 MB max

# --- scan state ----------------------------------------------------------------
# One scan at a time. The lock stops a manual scan and the auto-scan from overlapping.
_scan_lock = threading.Lock()
_scan = {"running": False, "log": [], "stats": None, "error": None, "finished": None}


def _scan_worker(pop_up: bool) -> None:
    try:
        stats = job_scanner.run_scan(log=lambda msg: _scan["log"].append(msg))
        stats.pop("scored_ids", None)  # not needed by the page
        hits = stats.pop("new_hits", [])
        if pop_up and config.NOTIFY:
            notify.notify(hits)
        _scan["stats"] = stats
    except Exception as e:  # show the problem on the page instead of dying silently
        _scan["error"] = str(e)
    finally:
        _scan["running"] = False
        _scan["finished"] = datetime.now().isoformat()
        _scan_lock.release()


def start_scan(pop_up: bool = True) -> bool:
    """Start a scan in the background. False if one is already running. Scans you start
    with the button pass pop_up=False, since you're already looking at the page."""
    if not _scan_lock.acquire(blocking=False):
        return False
    _scan.update(running=True, log=[], error=None)
    threading.Thread(target=_scan_worker, args=(pop_up,), daemon=True).start()
    return True


def _auto_scan_loop() -> None:
    while True:
        time.sleep(config.AUTO_SCAN_HOURS * 3600)
        start_scan()


# --- safety: only this computer's own pages may change anything --------------------

@app.before_request
def _same_origin_only():
    """Browsers attach an Origin header to cross-site posts. Reject any that isn't us."""
    if request.method == "POST":
        origin = request.headers.get("Origin")
        allowed = {f"http://127.0.0.1:{config.DASHBOARD_PORT}",
                   f"http://localhost:{config.DASHBOARD_PORT}"}
        if origin and origin not in allowed:
            return jsonify(error="blocked: request came from another site"), 403


# --- jobs --------------------------------------------------------------------------

def job_source(job: dict) -> str:
    """Which site a job came from, worked out from its id and link."""
    prefix = job["id"].split(":", 1)[0]
    if prefix == "gh":
        return "Greenhouse"
    if prefix == "lv":
        return "Lever"
    if prefix == "usa":
        return "USAJOBS"
    if prefix == "mail":
        url = job.get("url", "").lower()
        site = "LinkedIn" if "linkedin.com" in url else "Indeed" if "indeed.com" in url else "Email"
        return f"{site} (email alert)"
    return ""


_RANK = {"new": 0, "hidden": 1, "saved": 2, "applied": 3}


def merged_jobs(conn) -> list[dict]:
    """Every job, with copies of the same posting folded into one row.
    The best copy (full text first, then highest score) is shown; the others become extra sources."""
    jobs = storage.list_jobs(conn, "all", 0, "", limit=20000)
    for job in jobs:
        job["source"] = job_source(job)
    merged = []
    for members in dedupe.group(jobs):
        members.sort(key=lambda j: (len(j["description"]) >= 200, j["score"], len(j["description"])), reverse=True)
        row = dict(members[0])
        row["member_ids"] = [m["id"] for m in members]
        seen, row["sources"] = set(), []
        for m in members:
            if m["source"] not in seen:
                seen.add(m["source"])
                row["sources"].append({"source": m["source"], "url": m["url"]})
        by_action = sorted(members, key=lambda m: -_RANK.get(m["status"], 0))
        row["status"] = by_action[0]["status"]  # applied beats saved beats hidden beats new
        row["applied_on"] = next((m["applied_on"] for m in by_action if m["applied_on"]), "")
        row["follow_up"] = next((m["follow_up"] for m in by_action if m["follow_up"]), "")
        row["notes"] = "\n".join(dict.fromkeys(m["notes"] for m in by_action if m["notes"]))
        merged.append(row)
    return merged


def members_of(conn, job_id: str) -> list[str]:
    """Ids of every copy of the same posting as job_id (including itself)."""
    for row in merged_jobs(conn):
        if job_id in row["member_ids"]:
            return row["member_ids"]
    return [job_id]


def _clearance_tag(job: dict) -> dict | None:
    need = clearance.needed(f"{job['title']} {job['description']}")
    if not need:
        return None
    return {"level": need["level"], "soft": need["soft"], "held": clearance.held(need["level"])}


@app.get("/api/jobs")
def api_jobs():
    conn = storage.init_db()
    try:
        status = request.args.get("status", "new")
        if status != "all" and status not in storage.STATUSES:
            status = "new"
        try:
            min_score = int(request.args.get("min", 0))
        except ValueError:
            min_score = 0
        q = request.args.get("q", "").strip().lower()

        everything = merged_jobs(conn)
        counts = {s: 0 for s in storage.STATUSES}
        today = datetime.now().strftime("%Y-%m-%d")
        due = 0
        for j in everything:
            counts[j["status"]] += 1
            if j["status"] == "applied" and j["follow_up"] and j["follow_up"] <= today:
                due += 1
        counts["all"] = len(everything)

        jobs = [j for j in everything
                if (status == "all" or j["status"] == status) and j["score"] >= min_score
                and (not q or q in f"{j['title']} {j['company']} {j['location']}".lower())]
        jobs.sort(key=lambda j: j["first_seen"], reverse=True)  # newest first, then best score first
        jobs.sort(key=lambda j: -j["score"])
        jobs = jobs[:500]
        for job in jobs:
            if not job["job_summary"]:
                job["job_summary"] = quick_summary(job)  # free fallback when there's no AI summary
            job["clearance"] = _clearance_tag(job)
            job["description"] = job["description"][:3000]
        return jsonify(jobs=jobs, counts=counts, due=due)
    finally:
        conn.close()


@app.post("/api/status")
def api_status():
    if not request.is_json:
        return jsonify(error="expected JSON"), 400
    data = request.get_json()
    conn = storage.init_db()
    try:
        for job_id in members_of(conn, str(data.get("id", ""))):  # every copy of the same posting
            storage.set_status(conn, job_id, str(data.get("status", "")))
    except ValueError as e:
        return jsonify(error=str(e)), 400
    finally:
        conn.close()
    return jsonify(ok=True)


@app.post("/api/track")
def api_track():
    """Save your notes and dates (applied on, follow up on) for one job."""
    if not request.is_json:
        return jsonify(error="expected JSON"), 400
    d = request.get_json()
    conn = storage.init_db()
    try:
        if not storage.get_job(conn, str(d.get("id", ""))):
            return jsonify(error="Job not found."), 404
        for job_id in members_of(conn, str(d["id"])):
            storage.update_tracking(conn, job_id, str(d.get("notes", "")),
                                    str(d.get("applied_on", "")), str(d.get("follow_up", "")))
    except ValueError:
        return jsonify(error="Dates need to look like 2026-12-31."), 400
    finally:
        conn.close()
    return jsonify(ok=True)


@app.post("/api/description")
def api_description():
    """Replace a job's posting text with the full text you pasted, then re-score it."""
    if not request.is_json:
        return jsonify(error="expected JSON"), 400
    d = request.get_json()
    text = str(d.get("text", "")).strip()
    if len(text) < 200:
        return jsonify(error="That's very short. Paste the whole job posting."), 400
    conn = storage.init_db()
    try:
        job = storage.get_job(conn, str(d.get("id", "")))
        if not job:
            return jsonify(error="Job not found."), 404
        storage.set_description(conn, job["id"], text)
        job["description"] = text
        result, by = None, ""
        try:  # re-score with the real text: Claude if it's set up, otherwise the free scorer
            use_claude, client, profile = job_scanner.pick_scorer()
            if use_claude:
                result, by = job_scanner.score_job(client, profile, job), "claude"
        except Exception:
            result = None
        if result is None:
            result, by = job_scanner.score_job_keywords(job), "keywords"
        result["scored_by"] = by
        storage.update_scores(conn, job["id"], result)
        return jsonify(ok=True, score=result["score"], scored_by=by)
    except Exception as e:
        return jsonify(error=f"Saved the text, but re-scoring failed: {e}"), 500
    finally:
        conn.close()


# --- scanning ------------------------------------------------------------------------

@app.post("/api/scan")
def api_scan():
    if not request.is_json:
        return jsonify(error="expected JSON"), 400
    return jsonify(started=start_scan(pop_up=False))


@app.get("/api/scan_status")
def api_scan_status():
    return jsonify(running=_scan["running"], last_message=(_scan["log"] or [""])[-1],
                   stats=_scan["stats"], error=_scan["error"], finished=_scan["finished"],
                   ai=ai.available())


# --- resume ----------------------------------------------------------------------------

@app.get("/api/resume")
def api_resume():
    r = resume.load()
    data = (r or {}).get("data")
    return jsonify(
        has_resume=bool(r), ai=ai.available(),
        filename=(r or {}).get("filename", ""), updated=(r or {}).get("updated", ""),
        structured=bool(data), roles=len(data["experience"]) if data else 0,
        keeps_layout=resume.keeps_layout(),
        preview=((r or {}).get("text") or "")[:1500],
    )


@app.post("/api/resume")
def api_resume_save():
    """Save the master resume once. Accepts an uploaded file or pasted text."""
    upload = request.files.get("file")
    original = None
    try:
        if upload and upload.filename:
            raw = upload.read()
            text = resume.extract_text(upload.filename, raw)
            filename = upload.filename
            if filename.lower().endswith(".docx"):
                original = raw  # keep the file so tailored copies can reuse its layout
        else:
            text = request.form.get("text", "")
            filename = "pasted text"
    except Exception as e:
        return jsonify(error=f"Couldn't read that file: {e}"), 400
    if len(text.strip()) < 200:
        return jsonify(error="That looks too short to be a full resume. Check the file or paste more."), 400

    data, warning = None, ""
    if ai.available():
        try:
            data = resume.structure(text)
        except Exception as e:
            warning = f"Saved, but the AI couldn't organise it: {e}"
    else:
        warning = "Saved. Set ANTHROPIC_API_KEY to enable tailoring."
    resume.save(text, data, filename, original)
    return jsonify(ok=True, warning=warning, roles=len(data["experience"]) if data else 0)


def _resume_and_job():
    """Shared checks for the two buttons that need your resume. Returns (saved, job, error_response)."""
    if not request.is_json:
        return None, None, (jsonify(error="expected JSON"), 400)
    if not ai.available():
        return None, None, (jsonify(error="This needs an Anthropic API key (ANTHROPIC_API_KEY)."), 400)
    saved = resume.load()
    if not saved or not saved.get("data"):
        return None, None, (jsonify(error="Add your resume first with the Resume button."), 400)
    conn = storage.init_db()
    try:
        job = storage.get_job(conn, str(request.get_json().get("id", "")))
    finally:
        conn.close()
    if not job:
        return None, None, (jsonify(error="Job not found."), 404)
    return saved, job, None


def _send_docx(path: str, layout: str = ""):
    name = os.path.basename(path)
    response = send_file(os.path.abspath(path), as_attachment=True, download_name=name,
                         mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    response.headers["X-Filename"] = name  # lets the page name the download
    response.headers["X-Layout"] = layout
    response.headers["Access-Control-Expose-Headers"] = "X-Filename, X-Layout"
    return response


@app.post("/api/tailor")
def api_tailor():
    saved, job, err = _resume_and_job()
    if err:
        return err
    try:
        tailored = resume.tailor(saved["data"], saved["text"], job)
        path, layout = resume.write_docx(tailored, job, saved["data"])
    except Exception as e:
        return jsonify(error=f"Tailoring failed: {e}"), 500
    return _send_docx(path, layout)


@app.post("/api/cover_letter")
def api_cover_letter():
    saved, job, err = _resume_and_job()
    if err:
        return err
    try:
        paragraphs = resume.cover_letter(saved["data"], saved["text"], job)
        path = resume.write_letter_docx(saved["data"], job, paragraphs)
    except Exception as e:
        return jsonify(error=f"Cover letter failed: {e}"), 500
    return _send_docx(path, "letter")


@app.get("/api/version")
def api_version():
    return jsonify(app="job-scanner", version=APP_VERSION)


@app.get("/")
def index():
    return Response(PAGE, mimetype="text/html")


# --- the page ----------------------------------------------------------------------
# Job text comes from third-party sites, so the script below only ever uses
# textContent (never innerHTML) to show it.

PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Job Scanner</title>
<style>
  :root { --bg:#0d1117; --panel:#161b22; --line:#30363d; --text:#e6edf3; --muted:#8b949e;
          --accent:#2f81f7; --good:#3fb950; --warn:#d29922; --bad:#f85149; }
  * { box-sizing: border-box; }
  body { margin:0; background:var(--bg); color:var(--text);
         font:14px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif; }
  .wrap { max-width:1280px; margin:0 auto; padding:24px 20px 80px; }
  header { display:flex; align-items:center; justify-content:space-between; gap:16px; flex-wrap:wrap; }
  .hdr-right { display:flex; align-items:center; gap:10px; }
  h1 { font-size:22px; margin:0; letter-spacing:-0.01em; }
  button { font:inherit; cursor:pointer; border-radius:6px; border:1px solid var(--line);
           background:var(--panel); color:var(--text); padding:6px 12px; }
  button:hover { border-color:var(--muted); }
  button:disabled { opacity:.55; cursor:default; }
  button.primary { background:var(--accent); border-color:var(--accent); color:#fff; font-weight:600; }
  .badge { font-size:12px; border:1px solid var(--line); border-radius:999px; padding:2px 10px; color:var(--muted); }
  .badge.on { color:var(--good); border-color:#238636; }
  .scanline { color:var(--muted); font-size:13px; margin:10px 0 14px; min-height:20px; }
  .scanline.err { color:var(--bad); }
  .banner { background:#1c2a3f; border:1px solid #2f4b78; border-radius:8px; padding:10px 14px;
            margin-bottom:14px; display:flex; align-items:center; justify-content:space-between; gap:12px; }
  .banner[hidden] { display:none; }
  .tabs { display:flex; gap:4px; border-bottom:1px solid var(--line); margin-bottom:12px; flex-wrap:wrap; }
  .tab { background:none; border:none; border-bottom:2px solid transparent; border-radius:0;
         color:var(--muted); padding:8px 12px; }
  .tab.on { color:var(--text); border-bottom-color:var(--accent); }
  .tab .n { color:var(--muted); font-size:12px; margin-left:4px; }
  .filters { display:flex; gap:14px; align-items:center; margin-bottom:14px; flex-wrap:wrap; color:var(--muted); font-size:13px; }
  input[type=text] { background:var(--panel); border:1px solid var(--line); color:var(--text);
         border-radius:6px; padding:6px 10px; font:inherit; width:240px; }

  table { width:100%; border-collapse:collapse; background:var(--panel); border:1px solid var(--line);
          border-radius:8px; overflow:hidden; }
  th { text-align:left; font-weight:600; font-size:12px; text-transform:uppercase; letter-spacing:.04em;
       color:var(--muted); padding:10px 12px; border-bottom:1px solid var(--line); background:#12171e; white-space:nowrap; }
  th.sort { cursor:pointer; user-select:none; }
  th.sort:hover { color:var(--text); }
  th.sorted::after { content:attr(data-arrow); margin-left:4px; }
  td { padding:12px; border-bottom:1px solid var(--line); vertical-align:top; }
  tr:last-child td { border-bottom:none; }
  tbody tr:hover { background:#1a2029; }
  .score { width:46px; height:46px; border-radius:8px; display:flex; align-items:center;
           justify-content:center; font-weight:700; font-size:17px; border:1px solid var(--line); }
  .score.good { color:var(--good); border-color:var(--good); }
  .score.warn { color:var(--warn); border-color:var(--warn); }
  .score.low  { color:var(--muted); }
  .job { min-width:200px; max-width:280px; }
  .title { font-weight:600; font-size:14px; color:var(--text); text-decoration:none; }
  a.title:hover { color:var(--accent); text-decoration:underline; }
  .company { color:var(--muted); font-size:13px; }
  .source { color:var(--muted); font-size:11px; opacity:.8; margin-top:2px; }
  .loc, .posted { white-space:nowrap; color:var(--muted); }
  .posted b { color:var(--text); font-weight:500; }
  .desc { min-width:300px; max-width:460px; }
  .desc .blurb { margin:0 0 6px; }
  .desc .fit { color:var(--muted); font-size:12px; }
  .flags { display:flex; gap:6px; flex-wrap:wrap; margin-top:6px; }
  .flag { font-size:11px; color:var(--bad); border:1px solid #6e2a2a; background:#2a1517;
          border-radius:999px; padding:0 8px; }
  details { margin-top:6px; }
  summary { color:var(--muted); font-size:12px; cursor:pointer; }
  pre { white-space:pre-wrap; font:12px/1.5 inherit; color:var(--muted); margin:6px 0 0; max-height:260px; overflow:auto; }
  .actions { white-space:nowrap; }
  .actions .tailor { display:block; margin-bottom:6px; width:100%; }
  .mini { display:flex; gap:4px; }
  .mini button { font-size:12px; padding:2px 8px; }
  .score.click { cursor:pointer; }
  .score.click:hover { background:#1f2733; }
  .pager { display:flex; gap:6px; align-items:center; justify-content:center; margin:16px 0; flex-wrap:wrap; }
  .pager button { min-width:34px; }
  .pager button.on { background:var(--accent); border-color:var(--accent); color:#fff; }
  .bd-row { display:flex; justify-content:space-between; gap:16px; padding:8px 0; border-bottom:1px solid var(--line); }
  .bd-row:last-of-type { border-bottom:none; }
  .bd-label { font-weight:600; }
  .bd-note { color:var(--muted); font-size:13px; }
  .bd-pts { font-weight:700; white-space:nowrap; }
  .bd-pts.pos { color:var(--good); } .bd-pts.neg { color:var(--bad); }
  .bd-total { display:flex; justify-content:space-between; padding:10px 0 4px; font-weight:700; font-size:16px; border-top:2px solid var(--line); }
  .actions .two { display:flex; gap:4px; margin-bottom:6px; }
  .actions .two button { flex:1; font-size:12px; padding:4px 6px; }
  .source a.srclink { color:inherit; text-decoration:underline dotted; }
  .source a.srclink:hover { color:var(--accent); }
  .clr { font-size:11px; margin-top:3px; color:var(--muted); }
  .clr.ok { color:var(--good); } .clr.no { color:var(--warn); }
  .track { font-size:11px; color:var(--muted); margin-top:2px; }
  .track.due { color:var(--warn); font-weight:600; }
  .tab .n.due { color:var(--warn); }
  dialog label.f { display:block; margin:10px 0 2px; color:var(--muted); font-size:13px; }
  dialog input[type=date] { background:var(--bg); color:var(--text); border:1px solid var(--line);
                            border-radius:6px; padding:5px 8px; font:inherit; color-scheme:dark; }
  dialog .sect { border-top:1px solid var(--line); margin-top:14px; padding-top:4px; }
  .empty { color:var(--muted); text-align:center; padding:48px 0; }
  .muted { color:var(--muted); }

  dialog { background:var(--panel); color:var(--text); border:1px solid var(--line); border-radius:10px;
           padding:20px; width:min(640px, 92vw); }
  dialog::backdrop { background:rgba(0,0,0,.6); }
  dialog h2 { margin:0 0 6px; font-size:18px; }
  dialog textarea { width:100%; height:130px; background:var(--bg); color:var(--text); border:1px solid var(--line);
                    border-radius:6px; padding:8px; font:inherit; margin:6px 0 10px; }
  .row { display:flex; gap:10px; align-items:center; justify-content:flex-end; margin-top:12px; }
  #toast { position:fixed; bottom:20px; left:50%; transform:translateX(-50%); background:#1f6feb; color:#fff;
           padding:10px 16px; border-radius:8px; display:none; max-width:80vw; z-index:10; }
  #toast.err { background:#b62324; }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>Job Scanner</h1>
    <div class="hdr-right">
      <span class="badge" id="aiBadge"></span>
      <button id="resumeBtn">Resume</button>
      <button class="primary" id="scanBtn">Scan now</button>
    </div>
  </header>
  <div class="scanline" id="scanline"></div>
  <div class="banner" id="banner" hidden>
    <span id="bannerText"></span>
    <button id="bannerBtn">Add resume</button>
  </div>

  <div class="tabs" id="tabs"></div>
  <div class="filters">
    <label>Min score <input type="range" id="min" min="0" max="100" step="5" value="0"> <span id="minVal">0</span></label>
    <input type="text" id="q" placeholder="Search title, company, location">
    <button id="refreshBtn" title="Reload the table">Refresh</button>
  </div>

  <table>
    <thead><tr>
      <th class="sort" data-k="score">Score</th>
      <th>Job</th>
      <th class="sort" data-k="location">Location</th>
      <th class="sort" data-k="posted">Posted</th>
      <th>What the job is</th>
      <th></th>
    </tr></thead>
    <tbody id="rows"></tbody>
  </table>
  <div class="pager" id="pager"></div>
</div>

<dialog id="scoreDlg">
  <h2 id="scoreTitle"></h2>
  <div class="muted" id="scoreSub"></div>
  <div id="scoreBody" style="margin-top:10px"></div>
  <p class="muted" id="scoreLegend" style="margin:12px 0 0"></p>
  <div class="row"><button id="scoreClose">Close</button></div>
</dialog>

<dialog id="thinDlg">
  <h2>This posting is only a title</h2>
  <p class="muted" id="thinText"></p>
  <div class="row">
    <button id="thinCancel">Cancel</button>
    <button id="thinGo">Continue anyway</button>
    <button class="primary" id="thinPaste">Paste the posting</button>
  </div>
</dialog>

<dialog id="detailDlg">
  <h2 id="detailTitle"></h2>
  <div class="muted" id="detailSub"></div>
  <div class="sect">
    <label class="f" for="detailText">Full job posting. Open the job link, copy the whole posting, paste it here. It's used for tailoring and a better score.</label>
    <textarea id="detailText" placeholder="Paste the full posting text"></textarea>
    <div class="row" style="margin-top:0"><span class="muted" id="detailPostMsg"></span><button id="detailPostSave">Save posting and re-score</button></div>
  </div>
  <div class="sect">
    <label class="f" for="detailNotes">Your notes</label>
    <textarea id="detailNotes" style="height:90px" placeholder="Recruiter name, referral, how it went..."></textarea>
    <div style="display:flex; gap:18px; flex-wrap:wrap">
      <div><label class="f" for="detailApplied">Applied on</label><input type="date" id="detailApplied"></div>
      <div><label class="f" for="detailFollow">Follow up on</label><input type="date" id="detailFollow"></div>
    </div>
    <div class="row"><span class="muted" id="detailTrackMsg"></span><button id="detailTrackSave">Save notes and dates</button></div>
  </div>
  <div class="row"><button id="detailClose">Close</button></div>
</dialog>

<dialog id="resumeDlg">
  <h2>Your resume</h2>
  <div class="muted" id="resumeStatus"></div>
  <p class="muted" style="margin:10px 0 4px">Upload it once (.docx, .pdf or .txt), or paste the text. Tailored copies are built from this.</p>
  <input type="file" id="resumeFile" accept=".docx,.pdf,.txt,.md">
  <div class="muted" style="margin-top:8px">or paste text:</div>
  <textarea id="resumeText" placeholder="Paste your resume text here"></textarea>
  <div class="muted" id="resumeMsg"></div>
  <div class="row">
    <button id="resumeClose">Close</button>
    <button class="primary" id="resumeSave">Save resume</button>
  </div>
</dialog>
<div id="toast"></div>

<script>
const $ = s => document.querySelector(s);
const TABS = [["new","Inbox"],["saved","Saved"],["applied","Applied"],["hidden","Hidden"],["all","All"]];
let tab = "new", wasRunning = false, searchTimer = null, jobs = [];
let sortKey = "score", sortDir = -1, hasResume = false, aiOn = false;
const PAGE_SIZE = 12;
let page = 0;

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}
async function api(path, opts) { return (await fetch(path, opts)).json(); }
function post(path, body) {
  return api(path, { method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(body || {}) });
}
let toastTimer = null;
function toast(msg, isErr) {
  const t = $("#toast");
  t.textContent = msg; t.className = isErr ? "err" : ""; t.style.display = "block";
  clearTimeout(toastTimer); toastTimer = setTimeout(() => t.style.display = "none", isErr ? 8000 : 5000);
}

function ago(iso) {
  if (!iso) return null;
  const d = new Date(iso + "T00:00:00");
  const days = Math.round((Date.now() - d) / 86400000);
  const label = days <= 0 ? "Today" : days === 1 ? "1d ago" : days < 30 ? days + "d ago"
              : d.toLocaleDateString([], { month:"short", day:"numeric" });
  return [label, d.toLocaleDateString([], { year:"numeric", month:"short", day:"numeric" })];
}

function renderTabs(counts, due) {
  const box = $("#tabs");
  box.replaceChildren();
  for (const [key, label] of TABS) {
    const b = el("button", "tab" + (key === tab ? " on" : ""), label);
    b.appendChild(el("span", "n", counts[key] ?? 0));
    if (key === "applied" && due) b.appendChild(el("span", "n due", due + " due"));
    b.onclick = () => { tab = key; load(true); };
    box.appendChild(b);
  }
}

// Email-alert jobs have no real description. Ask whether to paste it, go on, or stop.
function askThin(job) {
  return new Promise(resolve => {
    const dlg = $("#thinDlg");
    $("#thinText").textContent = "Only the title came through (the job came from an email alert), so the result will be based mostly on the title. Paste the full posting from the job link for a much better match.";
    const done = v => { dlg.close(); resolve(v); };
    $("#thinGo").onclick = () => done("go"); $("#thinCancel").onclick = () => done("cancel");
    $("#thinPaste").onclick = () => done("paste");
    dlg.oncancel = () => resolve("cancel");
    dlg.showModal();
  });
}

async function makeFile(kind, job, btn) {
  if (!aiOn) return toast("This needs an Anthropic API key. See the AI badge at the top.", true);
  if (!hasResume) { openResume(); return toast("Add your resume first, then try again.", true); }
  if ((job.description || "").length < 200) {
    const choice = await askThin(job);
    if (choice === "cancel") return;
    if (choice === "paste") return openDetails(job);
  }
  const label = btn.textContent;
  btn.disabled = true; btn.textContent = kind === "letter" ? "Writing..." : "Tailoring...";
  try {
    const res = await fetch(kind === "letter" ? "/api/cover_letter" : "/api/tailor",
      { method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({ id: job.id }) });
    if (!res.ok) { const e = await res.json().catch(() => ({})); throw new Error(e.error || "Something went wrong."); }
    const name = res.headers.get("X-Filename") || (kind === "letter" ? "cover letter.docx" : "tailored resume.docx");
    const url = URL.createObjectURL(await res.blob());
    const a = document.createElement("a");
    a.href = url; a.download = name; document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 5000);
    toast("Done: " + name + (kind === "letter" ? " (also saved in the tailored_resumes folder)"
      : res.headers.get("X-Layout") === "original"
        ? " (your own layout kept; also saved in the tailored_resumes folder)"
        : " (plain layout. Upload your resume as a .docx to keep your own design.)"));
  } catch (e) {
    toast(e.message, true);
  } finally {
    btn.disabled = false; btn.textContent = label;
  }
}

// --- details dialog: paste the posting, notes, dates ---
let detailJob = null;
function openDetails(job) {
  detailJob = job;
  $("#detailTitle").textContent = job.title;
  $("#detailSub").textContent = job.company + ((job.sources || []).length ? "  |  via " + job.sources.map(s => s.source).join(" + ") : "");
  $("#detailText").value = ""; $("#detailPostMsg").textContent = "";
  $("#detailText").placeholder = (job.description || "").length < 200
    ? "Only the title is saved for this job. Paste the full posting here."
    : "A posting is already saved (" + job.description.length + "+ characters). Paste here only to replace it.";
  $("#detailNotes").value = job.notes || "";
  $("#detailApplied").value = job.applied_on || ""; $("#detailFollow").value = job.follow_up || "";
  $("#detailTrackMsg").textContent = "";
  $("#detailDlg").showModal();
}
$("#detailClose").onclick = () => $("#detailDlg").close();
$("#detailPostSave").onclick = async () => {
  const btn = $("#detailPostSave"), msg = $("#detailPostMsg");
  btn.disabled = true; msg.textContent = "Saving and re-scoring...";
  try {
    const d = await post("/api/description", { id: detailJob.id, text: $("#detailText").value });
    if (d.error) { msg.textContent = d.error; return; }
    msg.textContent = "Saved. New score: " + d.score + (d.scored_by === "claude" ? " (Claude)" : " (keywords)");
    $("#detailText").value = ""; load();
  } catch (e) { msg.textContent = "Something went wrong: " + e.message; }
  finally { btn.disabled = false; }
};
$("#detailTrackSave").onclick = async () => {
  const d = await post("/api/track", { id: detailJob.id, notes: $("#detailNotes").value,
                                       applied_on: $("#detailApplied").value, follow_up: $("#detailFollow").value });
  $("#detailTrackMsg").textContent = d.error || "Saved.";
  if (!d.error) load();
};

function row(job) {
  const tr = el("tr");

  const s = el("td"); const cls = job.score >= 75 ? "good" : job.score >= 60 ? "warn" : "low";
  const badge = el("div", "score click " + cls, job.score);
  badge.title = "Click to see how this score was worked out";
  badge.onclick = () => showScore(job);
  s.appendChild(badge); tr.appendChild(s);

  const j = el("td", "job");
  if (/^https?:\/\//i.test(job.url || "")) {
    const a = el("a", "title", job.title);
    a.href = job.url; a.target = "_blank"; a.rel = "noopener noreferrer"; j.appendChild(a);
  } else { j.appendChild(el("span", "title", job.title)); }
  j.appendChild(el("div", "company", job.company));
  if ((job.sources || []).length) {
    const src = el("div", "source", "via ");
    job.sources.forEach((s, i) => {
      if (i) src.appendChild(document.createTextNode(" + "));
      if (/^https?:\/\//i.test(s.url || "")) {
        const a = el("a", "srclink", s.source); a.href = s.url; a.target = "_blank"; a.rel = "noopener noreferrer";
        src.appendChild(a);
      } else src.appendChild(document.createTextNode(s.source));
    });
    j.appendChild(src);
  }
  if (job.clearance) {
    const c = job.clearance, lvl = c.level === "unspecified" ? "Clearance" : c.level === "top secret" ? "Top Secret" : "Secret";
    const txt = lvl + (c.level === "unspecified" ? " mentioned" : " clearance") + (c.soft ? " (eligibility)" : "")
              + (c.level !== "unspecified" ? (c.held ? " | you have it" : " | you don't have it") : "");
    j.appendChild(el("div", "clr " + (c.level !== "unspecified" && c.held ? "ok" : c.soft || c.level === "unspecified" ? "" : "no"), txt));
  }
  if (job.applied_on || job.follow_up || job.notes) {
    const fmt = d => new Date(d + "T00:00:00").toLocaleDateString([], { month:"short", day:"numeric" });
    const due = job.status === "applied" && job.follow_up && job.follow_up <= new Date().toLocaleDateString("en-CA");
    const bits = [];
    if (job.applied_on) bits.push("Applied " + fmt(job.applied_on));
    if (job.follow_up) bits.push((due ? "Follow up due " : "Follow up ") + fmt(job.follow_up));
    if (job.notes) bits.push("has notes");
    const t = el("div", "track" + (due ? " due" : ""), bits.join(" | ")); if (job.notes) t.title = job.notes;
    j.appendChild(t);
  }
  tr.appendChild(j);

  tr.appendChild(el("td", "loc", job.location || "Not listed"));

  const p = el("td", "posted"); const a = ago(job.posted);
  if (a) { const b = el("b", "", a[0]); b.title = a[1]; p.appendChild(b); } else { p.textContent = "Unknown"; }
  tr.appendChild(p);

  const d = el("td", "desc");
  d.appendChild(el("p", "blurb" + (job.job_summary ? "" : " muted"),
      job.job_summary || "No description in the alert email. Open the posting for details."));
  d.appendChild(el("div", "fit", job.summary));
  if (job.red_flags.length) {
    const f = el("div", "flags"); job.red_flags.forEach(t => f.appendChild(el("span", "flag", t))); d.appendChild(f);
  }
  if (job.description) {
    const det = el("details"); det.appendChild(el("summary", "", "Posting text"));
    det.appendChild(el("pre", "", job.description)); d.appendChild(det);
  }
  tr.appendChild(d);

  const act = el("td", "actions");
  const t = el("button", "primary tailor", "Tailor resume");
  t.onclick = () => makeFile("resume", job, t);
  act.appendChild(t);
  const two = el("div", "two");
  const cl = el("button", "", "Cover letter"); cl.onclick = () => makeFile("letter", job, cl);
  const dt = el("button", "", "Details"); dt.title = "Paste the full posting, add notes and dates"; dt.onclick = () => openDetails(job);
  two.appendChild(cl); two.appendChild(dt); act.appendChild(two);
  const mini = el("div", "mini");
  const set = (label, status) => {
    const b = el("button", "", label);
    b.onclick = async () => { await post("/api/status", { id: job.id, status }); load(); };
    mini.appendChild(b);
  };
  job.status === "saved"   ? set("Unsave", "new")  : set("Save", "saved");
  job.status === "applied" ? set("Undo", "new")    : set("Applied", "applied");
  job.status === "hidden"  ? set("Restore", "new") : set("Hide", "hidden");
  act.appendChild(mini); tr.appendChild(act);
  return tr;
}

function renderRows() {
  const body = $("#rows");
  body.replaceChildren();
  const sorted = jobs.slice().sort((x, y) => {
    let a = x[sortKey] ?? "", b = y[sortKey] ?? "";
    if (sortKey === "posted" && (!a || !b)) return a ? -1 : b ? 1 : 0;   // unknown dates last
    const c = typeof a === "number" ? a - b : String(a).localeCompare(String(b));
    return c * sortDir;
  });
  if (!sorted.length) {
    const td = el("td", "empty", tab === "new" ? "Nothing new here. Hit Scan now, or lower the minimum score." : "Nothing in this list.");
    td.colSpan = 6; const tr = el("tr"); tr.appendChild(td); body.appendChild(tr);
    $("#pager").replaceChildren(); return;
  }
  const pages = Math.ceil(sorted.length / PAGE_SIZE);
  if (page > pages - 1) page = pages - 1;  // e.g. the last job on the last page was hidden
  sorted.slice(page * PAGE_SIZE, (page + 1) * PAGE_SIZE).forEach(j => body.appendChild(row(j)));
  renderPager(sorted.length);
  document.querySelectorAll("th.sort").forEach(th => {
    const on = th.dataset.k === sortKey;
    th.classList.toggle("sorted", on); th.dataset.arrow = sortDir < 0 ? "↓" : "↑";
  });
}

async function load(resetPage) {
  if (resetPage === true) page = 0;
  const p = new URLSearchParams({ status: tab, min: $("#min").value, q: $("#q").value });
  const data = await api("/api/jobs?" + p);
  jobs = data.jobs; renderTabs(data.counts, data.due); renderRows();
}

function renderPager(total) {
  const box = $("#pager"); box.replaceChildren();
  const pages = Math.ceil(total / PAGE_SIZE);
  if (pages <= 1) { if (total) box.appendChild(el("span", "muted", total + " job" + (total === 1 ? "" : "s"))); return; }
  const go = p => { page = p; renderRows(); window.scrollTo({ top: 0 }); };
  const mk = (label, p, disabled, on) => {
    const b = el("button", on ? "on" : "", label); b.disabled = disabled; b.onclick = () => go(p); box.appendChild(b);
  };
  mk("Prev", page - 1, page === 0);
  let last = -1;
  [...new Set([0, pages - 1, page - 1, page, page + 1])].filter(n => n >= 0 && n < pages).sort((a, b) => a - b)
    .forEach(n => {
      if (last !== -1 && n - last > 1) box.appendChild(el("span", "muted", "..."));
      mk(String(n + 1), n, false, n === page); last = n;
    });
  mk("Next", page + 1, page === pages - 1);
  box.appendChild(el("span", "muted", "Showing " + (page * PAGE_SIZE + 1) + "-" + Math.min(total, (page + 1) * PAGE_SIZE) + " of " + total));
}

function showScore(job) {
  $("#scoreTitle").textContent = "Score " + job.score + " / 100";
  $("#scoreSub").textContent = job.title + " at " + job.company + "  |  scored by "
    + (job.scored_by === "claude" ? "Claude, from your resume and the posting" : "the free keyword scorer");
  const body = $("#scoreBody"); body.replaceChildren();
  if (!job.breakdown.length) {
    body.appendChild(el("p", "muted", "No breakdown was saved for this score. Run a scan and it will be added."));
  } else {
    let sum = 0;
    job.breakdown.forEach(b => {
      sum += b.points;
      const row = el("div", "bd-row"), left = el("div");
      left.appendChild(el("div", "bd-label", b.label));
      if (b.note) left.appendChild(el("div", "bd-note", b.note));
      row.appendChild(left);
      const hasMax = b.max !== undefined && b.max !== null;
      const txt = hasMax ? b.points + " / " + b.max : (b.points > 0 ? "+" : "") + b.points;
      row.appendChild(el("div", "bd-pts" + (hasMax ? "" : b.points >= 0 ? " pos" : " neg"), txt));
      body.appendChild(row);
    });
    const t = el("div", "bd-total"); t.appendChild(el("span", "", "Total"));
    t.appendChild(el("span", "", job.score + " / 100")); body.appendChild(t);
    if (job.breakdown.every(b => b.max === undefined || b.max === null) && sum !== job.score)
      body.appendChild(el("div", "bd-note", "Raw sum " + sum + ", kept between 0 and 100."));
  }
  $("#scoreLegend").textContent = "75 and up: strong fit (green). 60 to 74: worth a look (yellow). Under 60: weak fit (gray).";
  $("#scoreDlg").showModal();
}
$("#scoreClose").onclick = () => $("#scoreDlg").close();

function renderScan(s) {
  aiOn = s.ai;
  const badge = $("#aiBadge");
  badge.textContent = s.ai ? "AI on" : "AI off";
  badge.className = "badge" + (s.ai ? " on" : "");
  badge.title = s.ai ? "Summaries, scoring and resume tailoring use Claude."
                     : "Set the ANTHROPIC_API_KEY environment variable to turn on AI summaries and resume tailoring.";
  const line = $("#scanline"); line.className = "scanline";
  $("#scanBtn").disabled = s.running; $("#scanBtn").textContent = s.running ? "Scanning..." : "Scan now";
  if (s.running) { line.textContent = s.last_message || "Starting..."; return; }
  if (s.error) { line.className = "scanline err"; line.textContent = "Scan failed: " + s.error; return; }
  if (s.stats) {
    const t = new Date(s.finished).toLocaleTimeString([], { hour:"numeric", minute:"2-digit" });
    const r = Object.entries(s.stats.rejected).map(([why, n]) => n + " " + why).join(", ");
    line.textContent = "Last scan " + t + " (" + s.stats.scorer + "): " + s.stats.fetched + " fetched, "
      + s.stats.passed + " passed filters, " + s.stats.new + " new." + (r ? " Dropped: " + r + "." : "")
      + (s.stats.waiting_for_ai ? " " + s.stats.waiting_for_ai + " more will get AI summaries on the next scan." : "");
    return;
  }
  line.textContent = "No scan yet since the dashboard started.";
}

let polls = 0;
async function pollScan() {
  const s = await api("/api/scan_status");
  renderScan(s); refreshBanner();
  // While a scan runs, refresh the table every few seconds so new jobs appear as they're scored
  if (s.running && ++polls % 5 === 0 && !document.querySelector("dialog[open]")) load();
  if (s.running) { wasRunning = true; setTimeout(pollScan, 1000); }
  else if (wasRunning) { wasRunning = false; load(); }
}

// --- resume dialog ---
async function resumeInfo() {
  const r = await api("/api/resume"); hasResume = r.has_resume && r.structured; return r;
}
async function refreshBanner() {
  const r = await resumeInfo(), b = $("#banner");
  if (!r.has_resume) { b.hidden = false; $("#bannerText").textContent = "Add your resume once to turn on the Tailor resume buttons."; }
  else if (!r.structured && r.ai) { b.hidden = false; $("#bannerText").textContent = "Your resume is saved but hasn't been organised yet. Open Resume and save it again."; }
  else b.hidden = true;
}
async function openResume() {
  const r = await resumeInfo();
  $("#resumeStatus").textContent = r.has_resume
    ? "Saved: " + r.filename + (r.structured ? " (" + r.roles + " role" + (r.roles === 1 ? "" : "s") + " found). " : " (not organised yet). ")
      + (r.keeps_layout ? "Your own Word layout will be kept." : "Plain layout will be used. Upload a .docx to keep your own design.")
    : "No resume saved yet.";
  $("#resumeMsg").textContent = ""; $("#resumeFile").value = ""; $("#resumeText").value = "";
  $("#resumeDlg").showModal();
}
$("#resumeBtn").onclick = openResume; $("#bannerBtn").onclick = openResume;
$("#resumeClose").onclick = () => $("#resumeDlg").close();
$("#resumeSave").onclick = async () => {
  const fd = new FormData(), f = $("#resumeFile").files[0];
  if (f) fd.append("file", f); else fd.append("text", $("#resumeText").value);
  const btn = $("#resumeSave"); btn.disabled = true; $("#resumeMsg").textContent = "Saving... this takes a few seconds.";
  try {
    const res = await fetch("/api/resume", { method:"POST", body: fd }), d = await res.json();
    if (!res.ok) { $("#resumeMsg").textContent = d.error; return; }
    $("#resumeDlg").close(); await refreshBanner();
    toast(d.warning || ("Resume saved (" + d.roles + " role" + (d.roles === 1 ? "" : "s") + " found). You can now tailor it to any job."), !!d.warning && d.warning.startsWith("Saved, but"));
  } finally { btn.disabled = false; }
};

document.querySelectorAll("th.sort").forEach(th => th.onclick = () => {
  if (sortKey === th.dataset.k) sortDir = -sortDir; else { sortKey = th.dataset.k; sortDir = th.dataset.k === "location" ? 1 : -1; }
  page = 0; renderRows();
});
$("#scanBtn").onclick = async () => { await post("/api/scan"); wasRunning = true; pollScan(); };
$("#refreshBtn").onclick = () => load();
$("#min").oninput = () => { $("#minVal").textContent = $("#min").value; load(true); };
$("#q").oninput = () => { clearTimeout(searchTimer); searchTimer = setTimeout(() => load(true), 250); };

load(); pollScan();
</script>
</body>
</html>
"""


def _port_in_use(port: int) -> bool:
    with socket.socket() as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def _same_app_running(url: str) -> bool:
    """True if whatever is on our port is this version of the dashboard."""
    try:
        import requests
        info = requests.get(url + "/api/version", timeout=2).json()
        return info.get("app") == "job-scanner" and info.get("version") == APP_VERSION
    except Exception:
        return False


def _tell_user(message: str) -> None:
    """Show a message even when there's no console window (Windows pop-up, else print)."""
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, message, "Job Scanner", 0x40)
    except Exception:
        print(message)


if __name__ == "__main__":
    # Packaged .exe: keep the database and resumes next to the program, not wherever it was launched from
    if getattr(sys, "frozen", False):
        os.chdir(os.path.dirname(sys.executable))
    # Started with no console window: send output to a log file instead of nowhere
    if sys.stdout is None or sys.stderr is None:
        log_file = open("dashboard.log", "a", buffering=1, encoding="utf-8")
        sys.stdout = sys.stdout or log_file
        sys.stderr = sys.stderr or log_file

    url = f"http://127.0.0.1:{config.DASHBOARD_PORT}"
    if _port_in_use(config.DASHBOARD_PORT):
        # Already running: just open it, unless it's an old copy that would show the old page
        if _same_app_running(url):
            webbrowser.open(url)
        else:
            _tell_user("An older copy of Job Scanner (or something else) is still using port "
                       f"{config.DASHBOARD_PORT}.\n\nClose it first: Task Manager > find 'python' or "
                       "'JobScanner' > End task. Then start Job Scanner again.")
        sys.exit(0)

    if config.AUTO_SCAN_HOURS > 0:
        threading.Thread(target=_auto_scan_loop, daemon=True).start()
    threading.Timer(1.0, webbrowser.open, args=[url]).start()
    if config.SCAN_ON_START:
        threading.Timer(2.0, start_scan).start()
    print(f"Dashboard running at {url}  (close this window to stop it)")
    app.run(host="127.0.0.1", port=config.DASHBOARD_PORT, debug=False)
