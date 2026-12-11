"""
Local dashboard for the job scanner.

Run it, and it opens in your browser:   python dashboard.py
It only listens on your own computer (127.0.0.1), so nobody else can reach it.

The page is a single HTML file (PAGE, below) that talks to a few small JSON
endpoints. Scans run in a background thread so the page never freezes.
"""

import threading
import time
import webbrowser
from datetime import datetime

from flask import Flask, Response, jsonify, request

import config
import job_scanner
import storage

app = Flask(__name__)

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


# --- JSON endpoints --------------------------------------------------------------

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
        return jsonify(jobs=jobs, counts=storage.status_counts(conn))
    finally:
        conn.close()


@app.post("/api/status")
def api_status():
    # Requiring JSON blocks other websites from poking this endpoint with a form post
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


@app.post("/api/scan")
def api_scan():
    if not request.is_json:
        return jsonify(error="expected JSON"), 400
    return jsonify(started=start_scan())


@app.get("/api/scan_status")
def api_scan_status():
    return jsonify(running=_scan["running"], last_message=(_scan["log"] or [""])[-1],
                   stats=_scan["stats"], error=_scan["error"], finished=_scan["finished"])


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
         font:15px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif; }
  .wrap { max-width:980px; margin:0 auto; padding:28px 20px 80px; }
  header { display:flex; align-items:center; justify-content:space-between; gap:16px; flex-wrap:wrap; }
  h1 { font-size:22px; margin:0; letter-spacing:-0.01em; }
  button { font:inherit; cursor:pointer; border-radius:6px; border:1px solid var(--line);
           background:var(--panel); color:var(--text); padding:6px 12px; }
  button:hover { border-color:var(--muted); }
  button:disabled { opacity:.5; cursor:default; }
  button.primary { background:var(--accent); border-color:var(--accent); color:#fff; font-weight:600; padding:8px 16px; }
  .scanline { color:var(--muted); font-size:13px; margin:10px 0 18px; min-height:20px; }
  .scanline.err { color:var(--bad); }
  .tabs { display:flex; gap:4px; border-bottom:1px solid var(--line); margin-bottom:14px; flex-wrap:wrap; }
  .tab { background:none; border:none; border-bottom:2px solid transparent; border-radius:0;
         color:var(--muted); padding:8px 12px; }
  .tab.on { color:var(--text); border-bottom-color:var(--accent); }
  .tab .n { color:var(--muted); font-size:12px; margin-left:4px; }
  .filters { display:flex; gap:14px; align-items:center; margin-bottom:16px; flex-wrap:wrap; color:var(--muted); font-size:13px; }
  .filters input[type=text] { background:var(--panel); border:1px solid var(--line); color:var(--text);
         border-radius:6px; padding:6px 10px; font:inherit; width:220px; }
  .card { display:flex; gap:16px; background:var(--panel); border:1px solid var(--line);
          border-radius:8px; padding:14px 16px; margin-bottom:10px; }
  .score { flex:none; width:52px; height:52px; border-radius:8px; display:flex; align-items:center;
           justify-content:center; font-weight:700; font-size:19px; border:1px solid var(--line); }
  .score.good { color:var(--good); border-color:var(--good); }
  .score.warn { color:var(--warn); border-color:var(--warn); }
  .score.low  { color:var(--muted); }
  .body { flex:1; min-width:0; }
  .title { font-weight:600; font-size:16px; color:var(--text); text-decoration:none; }
  a.title:hover { color:var(--accent); text-decoration:underline; }
  .meta { color:var(--muted); font-size:13px; }
  .summary { margin:6px 0; font-size:14px; }
  .flags { display:flex; gap:6px; flex-wrap:wrap; margin:6px 0; }
  .flag { font-size:12px; color:var(--bad); border:1px solid #6e2a2a; background:#2a1517;
          border-radius:999px; padding:1px 9px; }
  .actions { display:flex; gap:6px; margin-top:8px; flex-wrap:wrap; }
  .actions button { font-size:13px; padding:3px 10px; }
  details { margin-top:6px; }
  summary { color:var(--muted); font-size:13px; cursor:pointer; }
  pre { white-space:pre-wrap; font:13px/1.5 inherit; color:var(--muted); margin:8px 0 0; }
  .empty { color:var(--muted); text-align:center; padding:48px 0; }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>Job Scanner</h1>
    <button class="primary" id="scanBtn">Scan now</button>
  </header>
  <div class="scanline" id="scanline"></div>

  <div class="tabs" id="tabs"></div>
  <div class="filters">
    <label>Min score <input type="range" id="min" min="0" max="100" step="5" value="0"> <span id="minVal">0</span></label>
    <input type="text" id="q" placeholder="Search title, company, location">
  </div>
  <div id="jobs"></div>
</div>

<script>
const $ = s => document.querySelector(s);
const TABS = [["new","Inbox"],["saved","Saved"],["applied","Applied"],["hidden","Hidden"],["all","All"]];
let tab = "new", wasRunning = false, searchTimer = null;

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

function card(job) {
  const c = el("div", "card");
  const cls = job.score >= 75 ? "good" : job.score >= 60 ? "warn" : "low";
  c.appendChild(el("div", "score " + cls, job.score));

  const body = el("div", "body");
  const safe = /^https?:\/\//i.test(job.url || "");
  if (safe) {
    const a = el("a", "title", job.title);
    a.href = job.url; a.target = "_blank"; a.rel = "noopener noreferrer";
    body.appendChild(a);
  } else {
    body.appendChild(el("span", "title", job.title));
  }
  body.appendChild(el("div", "meta", [job.company, job.location].filter(Boolean).join("  ·  ")));
  body.appendChild(el("div", "summary", job.summary));

  if (job.red_flags.length) {
    const f = el("div", "flags");
    job.red_flags.forEach(t => f.appendChild(el("span", "flag", t)));
    body.appendChild(f);
  }

  const actions = el("div", "actions");
  const act = (label, status) => {
    const b = el("button", "", label);
    b.onclick = async () => { await post("/api/status", { id: job.id, status }); load(); };
    actions.appendChild(b);
  };
  job.status === "saved"   ? act("Unsave", "new")   : act("Save", "saved");
  job.status === "applied" ? act("Undo applied", "new") : act("Mark applied", "applied");
  job.status === "hidden"  ? act("Restore", "new")  : act("Hide", "hidden");
  body.appendChild(actions);

  if (job.description) {
    const d = el("details");
    d.appendChild(el("summary", "", "Posting text"));
    d.appendChild(el("pre", "", job.description.slice(0, 4000)));
    body.appendChild(d);
  }
  c.appendChild(body);
  return c;
}

async function load() {
  const p = new URLSearchParams({ status: tab, min: $("#min").value, q: $("#q").value });
  const data = await api("/api/jobs?" + p);
  renderTabs(data.counts);
  const box = $("#jobs");
  box.replaceChildren();
  if (!data.jobs.length) {
    box.appendChild(el("div", "empty", tab === "new"
      ? "Nothing new here. Hit Scan now, or lower the minimum score."
      : "Nothing in this list."));
    return;
  }
  data.jobs.forEach(j => box.appendChild(card(j)));
}

function renderScan(s) {
  const line = $("#scanline");
  line.className = "scanline";
  $("#scanBtn").disabled = s.running;
  $("#scanBtn").textContent = s.running ? "Scanning..." : "Scan now";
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
  renderScan(s);
  if (s.running) { wasRunning = true; setTimeout(pollScan, 1000); }
  else if (wasRunning) { wasRunning = false; load(); }
}

$("#scanBtn").onclick = async () => { await post("/api/scan"); wasRunning = true; pollScan(); };
$("#min").oninput = () => { $("#minVal").textContent = $("#min").value; load(); };
$("#q").oninput = () => { clearTimeout(searchTimer); searchTimer = setTimeout(load, 250); };

load();
pollScan();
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
