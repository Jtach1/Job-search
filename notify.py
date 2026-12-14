"""
Desktop pop-up for new high-scoring jobs (Windows).

Uses PowerShell's built-in tray balloon, so nothing extra to install. The job text
is passed through environment variables, never pasted into the command, because
titles come from third-party sites and shouldn't be able to run anything.
On other systems this quietly does nothing.
"""

import os
import subprocess
import sys

_SCRIPT = (
    "Add-Type -AssemblyName System.Windows.Forms; Add-Type -AssemblyName System.Drawing; "
    "$n = New-Object System.Windows.Forms.NotifyIcon; "
    "$n.Icon = [System.Drawing.SystemIcons]::Information; "
    "$n.BalloonTipTitle = $env:JS_TITLE; $n.BalloonTipText = $env:JS_BODY; "
    "$n.Visible = $true; $n.ShowBalloonTip(10000); Start-Sleep -Seconds 11; $n.Dispose()"
)


def message_for(hits: list[dict]) -> tuple[str, str]:
    """Build the pop-up title and body from the new high scorers (best first)."""
    n = len(hits)
    title = f"Job Scanner: {n} new job{'s' if n != 1 else ''} worth a look"
    lines = [f"{h['score']}  {h['title']} at {h['company']}" for h in hits[:3]]
    if n > 3:
        lines.append(f"...and {n - 3} more")
    return title, "\n".join(lines)


def notify(hits: list[dict]) -> bool:
    """Show the pop-up. Returns True if it was launched."""
    if not hits or not sys.platform.startswith("win"):
        return False
    title, body = message_for(hits)
    env = dict(os.environ, JS_TITLE=title[:60], JS_BODY=body[:240])
    try:
        subprocess.Popen(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", _SCRIPT],
            env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except OSError:
        return False
