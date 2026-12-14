"""
Local dashboard for the job scanner.

Run it, and it opens in your browser:   python dashboard.py
It only listens on your own computer (127.0.0.1), so nobody else can reach it.

The page is a single HTML file (PAGE, below) that talks to a few small JSON
endpoints. Scans run in a background thread so the page never freezes.
"""

import os
import threading
import time
import webbrowser
from datetime import datetime

from flask import Flask, Response, jsonify, request, send_file

import ai
import config
import job_scanner
import resume
import storage
from keyword_scorer import quick_summary

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024  # resume uploads: 5 MB max

# --- scan state ----------------------------------------------------------------
# One scan at a time. The lock stops a manual scan and the auto-scan from overlapping.
_scan_lock = threading.Lock()
_scan = {"running": False, "log": [], "stats": None, "error": None, "finished": None}


def _scan_worker() -> None:
    try:
        stats = job_scanner.run_scan(log=lambda msg: _scan["log"].append(msg))
        stats.pop("scored_ids", None)  # not needed by the page
        _scan["stats"] = stats
    except Exception as e:  # show the problem on the page instead of dying silently
        _scan["error"] = str(e)
    finally:
        _scan["running"] = False
        _scan["finished"] = datetime.now().isoformat()
        _scan_lock.release()


def start_scan() -> bool:
    """Start a scan in the background. False if one is already running."""
    if not _scan_lock.acquire(blocking=False):
        return False
    _scan.update(running=True, log=[], error=None)
    threading.Thread(target=_scan_worker, daemon=True).start()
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
        jobs = storage.list_jobs(conn, status, min_score, request.args.get("q", "").strip())
        for job in jobs:
            if not job["job_summary"]:
                job["job_summary"] = quick_summary(job)  # free fallback when there's no AI summary
            job["description"] = job["description"][:3000]
        return jsonify(jobs=jobs, counts=storage.status_counts(conn))
    finally:
        conn.close()


@app.post("/api/status")
def api_status():
    if not request.is_json:
        return jsonify(error="expected JSON"), 400
    data = request.get_json()
    conn = storage.init_db()
    try:
        storage.set_status(conn, str(data.get("id", "")), str(data.get("status", "")))
    except ValueError as e:
        return jsonify(error=str(e)), 400
    finally:
        conn.close()
    return jsonify(ok=True)


# --- scanning ------------------------------------------------------------------------

@app.post("/api/scan")
def api_scan():
    if not request.is_json:
        return jsonify(error="expected JSON"), 400
    return jsonify(started=start_scan())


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
        preview=((r or {}).get("text") or "")[:1500],
    )


@app.post("/api/resume")
def api_resume_save():
    """Save the master resume once. Accepts an uploaded file or pasted text."""
    upload = request.files.get("file")
    try:
        if upload and upload.filename:
            text = resume.extract_text(upload.filename, upload.read())
            filename = upload.filename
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
    resume.save(text, data, filename)
    return jsonify(ok=True, warning=warning, roles=len(data["experience"]) if data else 0)


@app.post("/api/tailor")
def api_tailor():
    if not request.is_json:
        return jsonify(error="expected JSON"), 400
    if not ai.available():
        return jsonify(error="Tailoring needs an Anthropic API key (ANTHROPIC_API_KEY)."), 400
    saved = resume.load()
    if not saved or not saved.get("data"):
        return jsonify(error="Add your resume first with the Resume button."), 400

    conn = storage.init_db()
    try:
        job = storage.get_job(conn, str(request.get_json().get("id", "")))
    finally:
        conn.close()
    if not job:
        return jsonify(error="Job not found."), 404

    try:
        tailored = resume.tailor(saved["data"], saved["text"], job)
        path = resume.write_docx(tailored, job)
    except Exception as e:
        return jsonify(error=f"Tailoring failed: {e}"), 500

    name = os.path.basename(path)
    response = send_file(os.path.abspath(path), as_attachment=True, download_name=name,
                         mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    response.headers["X-Filename"] = name  # lets the page name the download
    response.headers["Access-Control-Expose-Headers"] = "X-Filename"
    return response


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
</div>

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

function renderTabs(counts) {
  const box = $("#tabs");
  box.replaceChildren();
  for (const [key, label] of TABS) {
    const b = el("button", "tab" + (key === tab ? " on" : ""), label);
    b.appendChild(el("span", "n", counts[key] ?? 0));
    b.onclick = () => { tab = key; load(); };
    box.appendChild(b);
  }
}

async function tailor(job, btn) {
  if ((job.description || "").length < 200 &&
      !confirm("This job only has a short description (it came from an email alert), so the resume will be tailored mostly to the title. Continue?")) return;
  const label = btn.textContent;
  btn.disabled = true; btn.textContent = "Tailoring...";
  try {
    const res = await fetch("/api/tailor", { method:"POST", headers:{"Content-Type":"application/json"},
                                             body:JSON.stringify({ id: job.id }) });
    if (!res.ok) { const e = await res.json().catch(() => ({})); throw new Error(e.error || "Something went wrong."); }
    const name = res.headers.get("X-Filename") || "tailored resume.docx";
    const url = URL.createObjectURL(await res.blob());
    const a = document.createElement("a");
    a.href = url; a.download = name; document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 5000);
    toast("Done: " + name + " (also saved in the tailored_resumes folder)");
  } catch (e) {
    toast(e.message, true);
  } finally {
    btn.disabled = false; btn.textContent = label;
  }
}

function row(job) {
  const tr = el("tr");

  const s = el("td"); const cls = job.score >= 75 ? "good" : job.score >= 60 ? "warn" : "low";
  s.appendChild(el("div", "score " + cls, job.score)); tr.appendChild(s);

  const j = el("td", "job");
  if (/^https?:\/\//i.test(job.url || "")) {
    const a = el("a", "title", job.title);
    a.href = job.url; a.target = "_blank"; a.rel = "noopener noreferrer"; j.appendChild(a);
  } else { j.appendChild(el("span", "title", job.title)); }
  j.appendChild(el("div", "company", job.company)); tr.appendChild(j);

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
  t.onclick = () => {
    if (!aiOn) return toast("Tailoring needs an Anthropic API key. See the AI badge at the top.", true);
    if (!hasResume) { openResume(); return toast("Add your resume first, then click Tailor again.", true); }
    tailor(job, t);
  };
  act.appendChild(t);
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
    td.colSpan = 6; const tr = el("tr"); tr.appendChild(td); body.appendChild(tr); return;
  }
  sorted.forEach(j => body.appendChild(row(j)));
  document.querySelectorAll("th.sort").forEach(th => {
    const on = th.dataset.k === sortKey;
    th.classList.toggle("sorted", on); th.dataset.arrow = sortDir < 0 ? "↓" : "↑";
  });
}

async function load() {
  const p = new URLSearchParams({ status: tab, min: $("#min").value, q: $("#q").value });
  const data = await api("/api/jobs?" + p);
  jobs = data.jobs; renderTabs(data.counts); renderRows();
}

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
      + s.stats.passed + " passed filters, " + s.stats.new + " new." + (r ? " Dropped: " + r + "." : "");
    return;
  }
  line.textContent = "No scan yet since the dashboard started.";
}

async function pollScan() {
  const s = await api("/api/scan_status");
  renderScan(s); refreshBanner();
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
    ? "Saved: " + r.filename + (r.structured ? " (" + r.roles + " role" + (r.roles === 1 ? "" : "s") + " found). Saving again replaces it." : " (not organised yet).")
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
  renderRows();
});
$("#scanBtn").onclick = async () => { await post("/api/scan"); wasRunning = true; pollScan(); };
$("#min").oninput = () => { $("#minVal").textContent = $("#min").value; load(); };
$("#q").oninput = () => { clearTimeout(searchTimer); searchTimer = setTimeout(load, 250); };

load(); pollScan();
</script>
</body>
</html>
"""


if __name__ == "__main__":
    url = f"http://127.0.0.1:{config.DASHBOARD_PORT}"
    if config.AUTO_SCAN_HOURS > 0:
        threading.Thread(target=_auto_scan_loop, daemon=True).start()
    threading.Timer(1.0, webbrowser.open, args=[url]).start()
    print(f"Dashboard running at {url}  (close this window to stop it)")
    app.run(host="127.0.0.1", port=config.DASHBOARD_PORT, debug=False)
