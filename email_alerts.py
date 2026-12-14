"""
Reads job alert emails (Indeed, LinkedIn) from a dedicated inbox (Gmail, Yahoo, iCloud...).

Why email instead of scraping: Indeed and LinkedIn don't allow scraping, but
they will happily email you new jobs. This reads those emails over IMAP using
an app password and pulls the job links out of them.

Limits to know about: alert emails only contain the title, company, location and
sometimes a short snippet, not the full posting. So scores for these jobs are
rougher than for jobs from Greenhouse, Lever, or USAJOBS.

Inspect what it finds without scanning or scoring anything:
    python email_alerts.py --inspect
"""

import email
import hashlib
import imaplib
import os
import re
import sys
from datetime import date, timedelta
from email.utils import parseaddr, parsedate_to_datetime
from html.parser import HTMLParser

import config

# Link text that is never a job title
_NOISE = re.compile(
    r"unsubscribe|apply|view all|see all|see more|more jobs|edit|manage|settings|privacy|"
    r"terms|help|get the app|download|sign in|log in|^jobs?$|alert|preferences|"
    r"view (this )?job|learn more|feedback|^find jobs|\d+ new .*jobs?|^\W*$", re.I)
# "3 days ago", "Just posted" and similar are not company or location text
_AGE = re.compile(r"^(just posted|today|new|hiring ongoing|(active )?\d+\+? days? ago|posted .*)$", re.I)
# Pulls the number out of "3 days ago"; "just posted" and "today" count as 0
_AGE_DAYS = re.compile(r"^(?:(?:active )?(\d+)\+? days? ago|just posted|today)$", re.I)
# A bare company rating such as "3.4"
_RATING = re.compile(r"^\d(\.\d)?$")
# Looks like a place: "Houston, TX", "Remote", "United States"
_PLACE = re.compile(r",\s*[A-Z]{2}(\s+\d{5})?$|^(remote|hybrid)|united states", re.I)
# Indeed links that point at companies/salaries rather than a posting
_INDEED_NOT_JOB = ("/cmp/", "/career/", "/salaries", "/q-", "/account", "/settings", "/legal")


class _Collector(HTMLParser):
    """Flattens an email into a stream of ("a", href, text) and ("t", text) tokens."""

    BLOCKS = {"br", "td", "tr", "div", "p", "li", "table", "h1", "h2", "h3", "h4", "span"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tokens = []
        self._href = None
        self._abuf, self._tbuf = [], []
        self._skip = 0

    def _flush_text(self):
        text = re.sub(r"\s+", " ", "".join(self._tbuf)).strip()
        if text:
            self.tokens.append(("t", text))
        self._tbuf = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "title"):
            self._skip += 1
        elif tag == "a":
            self._flush_text()
            self._href, self._abuf = dict(attrs).get("href"), []
        elif tag in self.BLOCKS and self._href is None:
            self._flush_text()

    def handle_endtag(self, tag):
        if tag in ("script", "style", "title"):
            self._skip = max(0, self._skip - 1)
        elif tag == "a" and self._href is not None:
            text = re.sub(r"\s+", " ", "".join(self._abuf)).strip()
            self.tokens.append(("a", self._href, text))
            self._href = None
        elif tag in self.BLOCKS and self._href is None:
            self._flush_text()

    def handle_data(self, data):
        if self._skip:
            return
        (self._abuf if self._href is not None else self._tbuf).append(data)

    def close(self):
        self._flush_text()
        super().close()


def _domain(addr: str) -> str:
    return addr.rsplit("@", 1)[-1].lower().strip(" >")


def _is_job_link(href: str, text: str, sender_domain: str) -> bool:
    if not href or not text or not (6 <= len(text) <= 110) or _NOISE.search(text):
        return False
    if "linkedin.com" in sender_domain:
        return "/jobs/view/" in href
    if "indeed.com" in sender_domain:
        return "indeed.com" in href and not any(p in href for p in _INDEED_NOT_JOB)
    return False


def _clean_url(href: str) -> str:
    # LinkedIn links carry tracking junk. The job id is enough to build a clean link.
    m = re.search(r"/jobs/view/(?:[^/?]*-)?(\d{6,})", href)
    return f"https://www.linkedin.com/jobs/view/{m.group(1)}" if m else href


def parse_alert_html(html: str, sender_domain: str, received: date | None = None) -> list[dict]:
    """Pull jobs out of one alert email's HTML. Best effort: email layouts change."""
    parser = _Collector()
    parser.feed(html)
    parser.close()
    tokens = parser.tokens

    job_idx = [i for i, t in enumerate(tokens)
               if t[0] == "a" and _is_job_link(t[1], t[2], sender_domain)]
    jobs, seen = [], {}
    for n, i in enumerate(job_idx):
        end = job_idx[n + 1] if n + 1 < len(job_idx) else len(tokens)
        # Text between this job's link and the next job's link: company, location, snippet
        around, age_days = [], None
        for t in tokens[i + 1:end]:
            text = t[1] if t[0] == "t" else t[2]
            if not text:
                continue
            age = _AGE_DAYS.match(text)
            if age and age_days is None:
                age_days = int(age.group(1)) if age.group(1) else 0
            text = re.sub(r"^[\s\-\u2013\u2014\u00b7\u2022|]+", "", text)  # stray "- " or "· " in front
            if text and not _RATING.match(text) and not _NOISE.search(text) \
                    and not _AGE.match(text) and len(text) < 300:
                around.append(text)
        around = around[:6]

        # Posted date: the email date minus "N days ago" when the email says so
        posted = ""
        if received:
            posted = (received - timedelta(days=age_days or 0)).isoformat()

        company, location = "", ""
        if around:
            first = around[0]
            if " \u00b7 " in first:
                company, location = [p.strip() for p in first.split(" \u00b7 ", 1)]
            elif _PLACE.search(first) and len(first) < 60:
                location = first  # no company shown for this posting
            else:
                company = first
                rest = [t for t in around[1:] if len(t) < 80]
                # Prefer the first line that looks like a place, otherwise the next line
                location = next((t for t in rest if _PLACE.search(t)), rest[0] if rest else "")

        title = tokens[i][2]
        href = tokens[i][1]
        # Prefer the posting's own id so the same job is recognised across emails.
        # Fall back to a hash of its text when the link has none.
        m = re.search(r"/jobs/view/(?:[^/?]*-)?(\d{6,})", href) or re.search(r"[?&]jk=([0-9a-fA-F]+)", href)
        key = m.group(1) if m else hashlib.sha1(
            f"{title}|{company}|{location}".lower().encode()).hexdigest()[:16]

        job = {
            "id": f"mail:{key}",
            "company": company or "(see posting)",
            "title": title,
            "location": location,
            "url": _clean_url(href),
            "description": " ".join(around),
            "posted": posted,
        }
        # The same job is often linked twice (image + title). Keep the copy with details.
        if key in seen:
            existing = jobs[seen[key]]
            if existing["company"] == "(see posting)" and company:
                jobs[seen[key]] = job
            continue
        seen[key] = len(jobs)
        jobs.append(job)
    return jobs


def _html_body(msg) -> str:
    for part in msg.walk():
        if part.get_content_type() == "text/html":
            payload = part.get_payload(decode=True) or b""
            return payload.decode(part.get_content_charset() or "utf-8", errors="replace")
    return ""


def _credentials() -> tuple[str, str]:
    """Works with any IMAP provider. The old GMAIL_* names still work too."""
    address = os.getenv("EMAIL_ADDRESS") or os.getenv("GMAIL_ADDRESS") or ""
    password = os.getenv("EMAIL_APP_PASSWORD") or os.getenv("GMAIL_APP_PASSWORD") or ""
    return address, password.replace(" ", "")  # providers often show app passwords with spaces


def _fetch_messages():
    """Yield (sender_domain, subject, html, date received) for recent alert emails."""
    address, password = _credentials()
    if not address or not password:
        raise RuntimeError("set EMAIL_ADDRESS and EMAIL_APP_PASSWORD")

    box = imaplib.IMAP4_SSL(config.EMAIL_IMAP_HOST)
    try:
        box.login(address, password)
    except imaplib.IMAP4.error:
        raise RuntimeError("Email login failed. Use an app password (not your normal one), "
                           "and check the address and EMAIL_IMAP_HOST in config.py.")
    try:
        box.select("INBOX", readonly=True)  # readonly: we never change or mark anything
        since = (date.today() - timedelta(days=config.EMAIL_DAYS_BACK)).strftime("%d-%b-%Y")
        _, data = box.search(None, "SINCE", since)
        for num in data[0].split():
            _, parts = box.fetch(num, "(BODY.PEEK[])")
            msg = email.message_from_bytes(parts[0][1])
            domain = _domain(parseaddr(msg.get("From", ""))[1])
            if not any(domain == d or domain.endswith("." + d) for d in config.EMAIL_SENDER_DOMAINS):
                continue
            subject = str(email.header.make_header(email.header.decode_header(msg.get("Subject", ""))))
            try:
                received = parsedate_to_datetime(msg.get("Date", "")).date()
            except (TypeError, ValueError):
                received = None
            yield domain, subject, _html_body(msg), received
    finally:
        try:
            box.logout()
        except Exception:
            pass


def fetch_email_jobs() -> list[dict]:
    if not all(_credentials()):
        print("  skipped email alerts: set EMAIL_ADDRESS and EMAIL_APP_PASSWORD")
        return []
    found = {}
    for domain, _subject, html, received in _fetch_messages():
        for job in parse_alert_html(html, domain, received):
            found[job["id"]] = job
    return list(found.values())


def inspect() -> None:
    """Show what's in the inbox and what the parser pulls out. Handy when a layout changes."""
    count = 0
    for domain, subject, html, received in _fetch_messages():
        count += 1
        jobs = parse_alert_html(html, domain, received)
        print(f"\n[{domain}] {subject}\n  jobs found: {len(jobs)}")
        for j in jobs[:3]:
            print(f"    - {j['title']} | {j['company']} | {j['location']}")
        if not jobs:
            p = _Collector(); p.feed(html); p.close()
            links = [t for t in p.tokens if t[0] == "a" and t[2]][:8]
            print("  no jobs parsed. First links in the email:")
            for _, href, text in links:
                print(f"    {text[:50]!r} -> {href[:90]}")
    if not count:
        print("No emails from", ", ".join(config.EMAIL_SENDER_DOMAINS),
              f"in the last {config.EMAIL_DAYS_BACK} days.")


if __name__ == "__main__":
    if "--inspect" in sys.argv:
        try:
            inspect()
        except RuntimeError as e:
            raise SystemExit(str(e))
    else:
        print("Run with --inspect to see what the reader finds.")
