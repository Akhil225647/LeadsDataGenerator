"""Message composer using Claude API with prompt caching."""

import logging
import os

import anthropic

logger = logging.getLogger(__name__)

_client: anthropic.Anthropic | None = None

CONNECTION_SYSTEM = """You are an expert at writing warm, concise LinkedIn connection notes for a senior software engineer seeking job referrals.

Rules:
- STRICT 300 character limit (LinkedIn's hard cap). Count carefully.
- Personalize using the provided hook — never use a generic opener.
- Mention the CTA goal naturally but never sound desperate.
- Tone: {tone}
- No emojis. No hashtags. No clichés like "I came across your profile."
- End with a soft call to action (e.g., "Would love to connect.")

Respond with ONLY the connection note text. Nothing else."""

MESSAGE_SYSTEM = """You are an expert at writing warm, human LinkedIn follow-up messages for a senior software engineer seeking job referrals.

Rules:
- 2-3 sentences. No more.
- Reference the hook naturally.
- Be specific about the CTA — ask for a referral or intro clearly but politely.
- Tone: {tone}
- Vary phrasing from standard templates to avoid spam detection.
- No emojis. No hashtags.

Respond with ONLY the message body. Nothing else."""


def _get_client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        _client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
    return _client


def _build_profile_context(profile: dict, analysis: dict) -> str:
    return (
        f"Name: {profile.get('name', '')}\n"
        f"Title: {profile.get('title', '')}\n"
        f"Company: {profile.get('company', '')}\n"
        f"Hook: {analysis.get('hook', '')}\n"
        f"Warm signals: {', '.join(analysis.get('warm_signals', [])) or 'none'}"
    )


def draft_connection_note(profile: dict, analysis: dict, config: dict) -> str:
    """Draft a ≤300-char LinkedIn connection request note."""
    client = _get_client()
    cta = config.get("cta_goal", "connect professionally")
    tone = config.get("tone", "professional, warm, concise")

    system_text = CONNECTION_SYSTEM.format(tone=tone)
    user_content = (
        f"{_build_profile_context(profile, analysis)}\n"
        f"CTA goal: {cta}"
    )

    try:
        response = client.messages.create(
            model="claude-sonnet-4-6",
            max_tokens=128,
            system=[
                {
                    "type": "text",
                    "text": system_text,
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            messages=[{"role": "user", "content": user_content}],
        )

        note = response.content[0].text.strip()
        if len(note) > 300:
            note = note[:297] + "..."
            logger.warning("Connection note truncated to 300 chars.")

        return note

    except Exception as e:
        logger.error(f"Composer error (connection note): {e}")
        return ""


def draft_followup_message(profile: dict, analysis: dict, config: dict) -> str:
    """Draft a short follow-up message for an existing connection."""
    client = _get_client()
    cta = config.get("cta_goal", "connect professionally")
    tone = config.get("tone", "professional, warm, concise")

    system_text = MESSAGE_SYSTEM.format(tone=tone)
    user_content = (
        f"{_build_profile_context(profile, analysis)}\n"
        f"CTA goal: {cta}"
    )

    try:
        response = client.messages.create(
            model="claude-sonnet-4-6",
            max_tokens=256,
            system=[
                {
                    "type": "text",
                    "text": system_text,
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            messages=[{"role": "user", "content": user_content}],
        )

        return response.content[0].text.strip()

    except Exception as e:
        logger.error(f"Composer error (follow-up message): {e}")
        return ""
