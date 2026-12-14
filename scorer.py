"""
Scores a job posting against the candidate profile using Claude.

The model returns JSON (a points breakdown, one-line summary, red flags). Models
sometimes wrap JSON in code fences or add stray text, so the parsing is
defensive: a bad response becomes a score of 0 instead of a crash.
"""

import json
import re

import config

# Five factors with fixed maximums. Claude fills in points and a short reason for each, and the
# code adds them up, so every score can be explained and scores stay consistent between jobs.
FACTORS = [
    ("Role fit", 25, "how closely the day-to-day duties match junior SOC / security analyst work"),
    ("Skills and certs", 30, "how well the candidate's certs, tools and skills match what is asked for. "
                            "A required clearance the candidate already holds (see the resume) is a strong match"),
    ("Experience level", 25, "whether the seniority and years of experience asked for are realistic for the "
                             "candidate. 25 means entry level. Asking for 3+ years should score low"),
    ("Requirement gaps", 10, "start at 10 and deduct for hard requirements the candidate lacks, such as a "
                             "clearance they do NOT hold, specific tools, or certifications. A clearance they hold is not a gap"),
    ("Location and logistics", 10, "the candidate is in the US and willing to relocate, and fine with "
                                   "remote or hybrid. Deduct for non-US, unclear, or unusual arrangements"),
]
_FACTOR_LINES = "\n".join(f'- "{name}" (0 to {mx}): {what}' for name, mx, what in FACTORS)

# The "be strict" and "only credit what's in the profile" lines matter.
# Without them the model tends to inflate scores and assume skills.
SYSTEM_PROMPT = f"""You score job postings for one candidate. Be honest and strict: \
a high total means the candidate would realistically get an interview. \
Only credit experience that appears in the candidate profile. Never assume extra skills.

Score these five factors:
{_FACTOR_LINES}

Return ONLY a JSON object, no other text:
{{"breakdown": [{{"label": "<factor name exactly as above>", "points": <integer>, "note": "<under 15 words: why>"}}],
 "summary": "<one sentence, under 25 words: overall fit>",
 "job_summary": "<2-3 plain sentences on what the job actually involves: main duties, tools, level>",
 "red_flags": ["<at most 4, each under 10 words: hard requirements the candidate lacks, e.g. clearance, years of SOC experience, specific tools>"]}}"""


def score_job(client, profile: str, job: dict) -> dict:
    user_msg = (
        f"CANDIDATE PROFILE:\n{profile}\n\n"
        f"JOB POSTING:\nCompany: {job['company']}\nTitle: {job['title']}\n"
        f"Location: {job['location']}\n\n"
        f"{job['description'][:6000]}"  # cap length to keep cost down
    )

    resp = client.messages.create(
        model=config.MODEL,
        max_tokens=900,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": user_msg}],
    )

    text = "".join(block.text for block in resp.content if block.type == "text")
    text = re.sub(r"```json|```", "", text).strip()  # strip code fences if present

    try:
        data = json.loads(text)
        given = {str(b.get("label")): b for b in data.get("breakdown", []) if isinstance(b, dict)}
        breakdown, total = [], 0
        for name, mx, _ in FACTORS:
            b = given.get(name, {})
            points = max(0, min(mx, int(b.get("points", 0))))  # never trust a number outside the range
            breakdown.append({"label": name, "points": points, "max": mx, "note": str(b.get("note", ""))})
            total += points
        if not given:  # the model skipped the breakdown, so fall back to a plain score if it gave one
            total, breakdown = max(0, min(100, int(data.get("score", 0)))), []
        return {
            "score": total,
            "summary": str(data.get("summary", "")),
            "job_summary": str(data.get("job_summary", "")),
            "red_flags": [str(f) for f in list(data.get("red_flags", []))[:4]],
            "breakdown": breakdown,
        }
    except (json.JSONDecodeError, ValueError, TypeError, AttributeError):
        return {"score": 0, "summary": "Could not parse model output.", "job_summary": "",
                "red_flags": [], "breakdown": []}
