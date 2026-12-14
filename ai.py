"""
Shared helper for talking to Claude.

Everything that needs the AI (scoring, summaries, resume tailoring) goes
through here, so the model name and the JSON handling live in one place.
"""

import json
import os
import re

import config

_client = None


def available() -> bool:
    """True when an Anthropic API key is set on this computer."""
    return bool(os.getenv("ANTHROPIC_API_KEY"))


def get_client():
    global _client
    if _client is None:
        import anthropic  # imported here so the app still runs without it installed
        _client = anthropic.Anthropic()
    return _client


def parse_json(text: str) -> dict:
    """Models sometimes wrap JSON in code fences or add a sentence around it."""
    text = re.sub(r"```(?:json)?", "", text).strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("no JSON object in the reply")
    return json.loads(text[start:end + 1])


def ask_json(system: str, user: str, max_tokens: int = 2000, retries: int = 1) -> dict:
    """Ask Claude for a JSON object. Retries once if the reply can't be parsed."""
    last_error = None
    for _ in range(retries + 1):
        resp = get_client().messages.create(
            model=config.MODEL,
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": user}],
        )
        text = "".join(block.text for block in resp.content if block.type == "text")
        try:
            return parse_json(text)
        except ValueError as e:  # includes json.JSONDecodeError
            last_error = e
    raise RuntimeError(f"The AI's reply wasn't valid JSON ({last_error}). Try again.")
