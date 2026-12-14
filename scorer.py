"""
Scores a job posting against the candidate profile using Claude.

The model returns JSON (score, one-line summary, red flags). Models
sometimes wrap JSON in code fences or add stray text, so the parsing is
defensive: a bad response becomes a score of 0 instead of a crash.
"""

import json
import re

import config

# The "be strict" and "only credit what's in the profile" lines matter.
# Without them the model tends to inflate scores and assume skills.
SYSTEM_PROMPT = """You score job postings for one candidate. Be honest and strict: \
a high score means the candidate would realistically get an interview. \
Only credit experience that appears in the candidate profile. Never assume extra skills.

Return ONLY a JSON object, no other text:
{"score": <0-100 integer>,
 "summary": "<one sentence: why this score>",
 "job_summary": "<2-3 plain sentences on what the job actually involves: main duties, tools, level>",
 "red_flags": ["<hard requirements the candidate lacks, e.g. clearance, years of SOC experience, specific tools>"]}"""


def score_job(client, profile: str, job: dict) -> dict:
    user_msg = (
        f"CANDIDATE PROFILE:\n{profile}\n\n"
        f"JOB POSTING:\nCompany: {job['company']}\nTitle: {job['title']}\n"
        f"Location: {job['location']}\n\n"
        f"{job['description'][:6000]}"  # cap length to keep cost down
    )

    resp = client.messages.create(
        model=config.MODEL,
        max_tokens=700,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": user_msg}],
    )

    text = "".join(block.text for block in resp.content if block.type == "text")
    text = re.sub(r"```json|```", "", text).strip()  # strip code fences if present

    try:
        data = json.loads(text)
        return {
            "score": int(data.get("score", 0)),
            "summary": str(data.get("summary", "")),
            "job_summary": str(data.get("job_summary", "")),
            "red_flags": list(data.get("red_flags", [])),
        }
    except (json.JSONDecodeError, ValueError, TypeError):
        return {"score": 0, "summary": "Could not parse model output.", "job_summary": "", "red_flags": []}
