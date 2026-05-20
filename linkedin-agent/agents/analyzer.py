"""Profile scorer using Claude API with prompt caching."""

import json
import logging
import os

import anthropic

logger = logging.getLogger(__name__)

_client: anthropic.Anthropic | None = None

SYSTEM_PROMPT = """You are a professional networking analyst. A user is actively seeking senior software engineering job referrals and wants to identify which LinkedIn profiles are most worth reaching out to.

Score each profile on two dimensions (integers 1-10):
- seniority: How senior/influential is this person? (10 = C-suite/VP/Founder, 1 = intern/entry-level)
- relevance: How likely can this person help with job referrals at a tech company? (10 = recruiter or VP Eng at a tech company, 1 = unrelated field/role)

Also extract:
- warm_signals: A JSON array of strings — any hook that could personalize outreach (e.g. recent activity, shared background, notable achievement). Empty array if none.
- hook: One sentence (max 20 words) summarizing the best personalization angle. Empty string if none.

Respond ONLY with valid JSON. No markdown fences, no explanation. Example:
{"seniority": 8, "relevance": 9, "warm_signals": ["Posted about hiring senior engineers", "Built team at FAANG"], "hook": "Jane is actively hiring senior engineers at a fast-growing startup."}"""


def _get_client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        _client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
    return _client


def score_profile(profile: dict) -> dict:
    """Score a LinkedIn profile for seniority, relevance, and warm signals."""
    client = _get_client()

    user_content = (
        f"Name: {profile.get('name', '')}\n"
        f"Title: {profile.get('title', '')}\n"
        f"Company: {profile.get('company', '')}\n"
        f"About: {profile.get('about', '')[:500]}"
    )

    try:
        response = client.messages.create(
            model="claude-sonnet-4-6",
            max_tokens=256,
            system=[
                {
                    "type": "text",
                    "text": SYSTEM_PROMPT,
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            messages=[{"role": "user", "content": user_content}],
        )

        raw = response.content[0].text.strip()
        result = json.loads(raw)

        # Validate and clamp scores
        result["seniority"] = max(1, min(10, int(result.get("seniority", 5))))
        result["relevance"] = max(1, min(10, int(result.get("relevance", 5))))
        result["warm_signals"] = result.get("warm_signals", [])
        result["hook"] = result.get("hook", "")

        logger.info(
            f"Scored {profile.get('name', '?')}: "
            f"seniority={result['seniority']} relevance={result['relevance']}"
        )
        return result

    except json.JSONDecodeError as e:
        logger.error(f"JSON parse error from analyzer: {e}")
        return {"seniority": 5, "relevance": 5, "warm_signals": [], "hook": ""}
    except Exception as e:
        logger.error(f"Analyzer error for {profile.get('name', '?')}: {e}")
        return {"seniority": 5, "relevance": 5, "warm_signals": [], "hook": ""}
