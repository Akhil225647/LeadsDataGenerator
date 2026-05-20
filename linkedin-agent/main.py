"""LinkedIn automation agent — orchestrator and CLI entry point."""

import argparse
import json
import logging
import os
import signal
import sqlite3
import sys
from datetime import date, datetime
from pathlib import Path

import yaml
from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

from agents.analyzer import score_profile
from agents.composer import draft_connection_note, draft_followup_message
from browser.linkedin import (
    LinkedInAuthError,
    login,
    random_delay,
    scrape_my_network,
    scrape_profile_about,
    send_connection_request,
    send_message,
)

BASE_DIR = Path(__file__).parent
DB_PATH = BASE_DIR / "data" / "queue.db"
SCHEMA_PATH = BASE_DIR / "data" / "schema.sql"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger(__name__)


# ── Database ──────────────────────────────────────────────────────────────────

def init_db() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    schema = SCHEMA_PATH.read_text()
    conn.executescript(schema)
    conn.commit()
    return conn


def upsert_profile(conn: sqlite3.Connection, profile: dict) -> int:
    conn.execute(
        """
        INSERT OR IGNORE INTO profiles (profile_url, name, title, company, about)
        VALUES (:profile_url, :name, :title, :company, :about)
        """,
        profile,
    )
    conn.commit()
    row = conn.execute(
        "SELECT id FROM profiles WHERE profile_url = ?", (profile["profile_url"],)
    ).fetchone()
    return row["id"]


def update_profile_scores(conn: sqlite3.Connection, profile_id: int, analysis: dict) -> None:
    conn.execute(
        """
        UPDATE profiles
        SET seniority_score = ?, relevance_score = ?, warm_signals = ?
        WHERE id = ?
        """,
        (
            analysis["seniority"],
            analysis["relevance"],
            json.dumps(analysis["warm_signals"]),
            profile_id,
        ),
    )
    conn.commit()


def log_connection_request(
    conn: sqlite3.Connection, profile_id: int, note: str, status: str, dry_run: bool
) -> None:
    conn.execute(
        """
        INSERT INTO connection_requests (profile_id, note, status, sent_at, dry_run)
        VALUES (?, ?, ?, ?, ?)
        """,
        (profile_id, note, status, datetime.utcnow().isoformat(), int(dry_run)),
    )
    conn.commit()


def log_message(
    conn: sqlite3.Connection, profile_id: int, body: str, status: str, dry_run: bool
) -> None:
    conn.execute(
        """
        INSERT INTO messages (profile_id, body, status, sent_at, dry_run)
        VALUES (?, ?, ?, ?, ?)
        """,
        (profile_id, body, status, datetime.utcnow().isoformat(), int(dry_run)),
    )
    conn.commit()


def daily_sent_count(conn: sqlite3.Connection, table: str) -> int:
    today = date.today().isoformat()
    row = conn.execute(
        f"SELECT COUNT(*) as n FROM {table} WHERE status = 'sent' AND dry_run = 0 AND sent_at LIKE ?",
        (f"{today}%",),
    ).fetchone()
    return row["n"]


def already_contacted(conn: sqlite3.Connection, profile_id: int) -> bool:
    row = conn.execute(
        "SELECT COUNT(*) as n FROM connection_requests WHERE profile_id = ? AND status = 'sent'",
        (profile_id,),
    ).fetchone()
    return row["n"] > 0


# ── Human approval ────────────────────────────────────────────────────────────

def prompt_approval(profile: dict, analysis: dict, draft: str, action: str) -> str:
    """Show a draft to the user and return 'y', 'n', or 's' (skip forever)."""
    print("\n" + "─" * 60)
    print(f"[PROFILE]  {profile.get('name', '?')} — {profile.get('title', '?')} @ {profile.get('company', '?')}")
    print(f"[SCORES]   Seniority: {analysis['seniority']}/10  Relevance: {analysis['relevance']}/10")
    if analysis.get("hook"):
        print(f"[HOOK]     {analysis['hook']}")
    print(f"\n[{action.upper()}]\n{draft}")
    if action == "connection note":
        print(f"({len(draft)} chars)")
    print()

    while True:
        choice = input("Send? [y=yes / n=skip this / s=skip forever]: ").strip().lower()
        if choice in ("y", "n", "s"):
            return choice
        print("Enter y, n, or s.")


# ── Orchestration ─────────────────────────────────────────────────────────────

def run_connections(page, conn, config, args) -> None:
    limit = args.limit_connections or config["daily_limits"]["connections"]
    dry_run = args.mode == "dry-run"
    auto = args.auto or not config.get("human_approval", True)
    min_score = config.get("min_score", 6)

    sent_today = daily_sent_count(conn, "connection_requests")
    if sent_today >= limit:
        logger.info(f"Daily connection limit already reached ({sent_today}/{limit}). Exiting.")
        return

    profiles = scrape_my_network(page, limit=200)
    logger.info(f"Scraped {len(profiles)} profiles from My Network.")

    for profile in profiles:
        if sent_today >= limit:
            logger.info(f"Hit daily connection limit ({limit}). Stopping.")
            break

        profile_id = upsert_profile(conn, profile)

        if already_contacted(conn, profile_id):
            logger.debug(f"Already contacted {profile.get('name')}. Skipping.")
            continue

        # Enrich about section
        if not profile.get("about"):
            profile["about"] = scrape_profile_about(page, profile["profile_url"])
            conn.execute(
                "UPDATE profiles SET about = ? WHERE id = ?",
                (profile["about"], profile_id),
            )
            conn.commit()

        analysis = score_profile(profile)
        update_profile_scores(conn, profile_id, analysis)

        if analysis["relevance"] < min_score:
            logger.info(
                f"Skipping {profile.get('name')} — relevance {analysis['relevance']} < {min_score}"
            )
            continue

        note = draft_connection_note(profile, analysis, config)
        if not note:
            logger.warning(f"Composer returned empty note for {profile.get('name')}. Skipping.")
            continue

        if not auto and not dry_run:
            choice = prompt_approval(profile, analysis, note, "connection note")
            if choice == "s":
                log_connection_request(conn, profile_id, note, "skipped", dry_run)
                logger.info(f"Permanently skipped {profile.get('name')}.")
                continue
            if choice == "n":
                log_connection_request(conn, profile_id, note, "skipped", dry_run)
                continue

        success = send_connection_request(page, profile["profile_url"], note, dry_run=dry_run)
        status = "sent" if success else "failed"
        log_connection_request(conn, profile_id, note, status, dry_run)

        if success and not dry_run:
            sent_today += 1
            logger.info(f"[{sent_today}/{limit}] Request sent to {profile.get('name')}.")
            random_delay(config)
        elif dry_run:
            sent_today += 1


def run_messages(page, conn, config, args) -> None:
    limit = args.limit_messages or config["daily_limits"]["messages"]
    dry_run = args.mode == "dry-run"
    auto = args.auto or not config.get("human_approval", True)
    min_score = config.get("min_score", 6)

    sent_today = daily_sent_count(conn, "messages")
    if sent_today >= limit:
        logger.info(f"Daily message limit already reached ({sent_today}/{limit}). Exiting.")
        return

    rows = conn.execute(
        """
        SELECT p.id, p.profile_url, p.name, p.title, p.company, p.about,
               p.seniority_score, p.relevance_score, p.warm_signals
        FROM profiles p
        LEFT JOIN messages m ON m.profile_id = p.id AND m.status = 'sent'
        WHERE m.id IS NULL AND p.relevance_score >= ?
        ORDER BY p.relevance_score DESC, p.seniority_score DESC
        """,
        (min_score,),
    ).fetchall()

    logger.info(f"Found {len(rows)} eligible connections to message.")

    for row in rows:
        if sent_today >= limit:
            logger.info(f"Hit daily message limit ({limit}). Stopping.")
            break

        profile = dict(row)
        warm_signals = json.loads(profile.get("warm_signals") or "[]")
        analysis = {
            "seniority": profile["seniority_score"] or 5,
            "relevance": profile["relevance_score"] or 5,
            "warm_signals": warm_signals,
            "hook": warm_signals[0] if warm_signals else "",
        }

        body = draft_followup_message(profile, analysis, config)
        if not body:
            logger.warning(f"Composer returned empty message for {profile.get('name')}. Skipping.")
            continue

        if not auto and not dry_run:
            choice = prompt_approval(profile, analysis, body, "follow-up message")
            if choice in ("n", "s"):
                log_message(conn, profile["id"], body, "skipped", dry_run)
                continue

        success = send_message(page, profile["profile_url"], body, dry_run=dry_run)
        status = "sent" if success else "failed"
        log_message(conn, profile["id"], body, status, dry_run)

        if success and not dry_run:
            sent_today += 1
            logger.info(f"[{sent_today}/{limit}] Message sent to {profile.get('name')}.")
            random_delay(config)
        elif dry_run:
            sent_today += 1


# ── CLI ───────────────────────────────────────────────────────────────────────

def parse_args():
    parser = argparse.ArgumentParser(description="LinkedIn outreach automation agent")
    parser.add_argument(
        "--mode",
        choices=["run", "dry-run", "messages"],
        default="dry-run",
        help="run=send connections, dry-run=preview only, messages=send to existing connections",
    )
    parser.add_argument("--auto", action="store_true", help="Skip human approval prompts")
    parser.add_argument("--limit-connections", type=int, default=None)
    parser.add_argument("--limit-messages", type=int, default=None)
    parser.add_argument("--headless", action="store_true", default=False, help="Run browser headlessly")
    return parser.parse_args()


def main():
    load_dotenv()
    args = parse_args()

    email = os.environ.get("LINKEDIN_EMAIL")
    password = os.environ.get("LINKEDIN_PASSWORD")
    if not email or not password:
        logger.error("Set LINKEDIN_EMAIL and LINKEDIN_PASSWORD in your .env file.")
        sys.exit(1)

    if not os.environ.get("ANTHROPIC_API_KEY"):
        logger.error("Set ANTHROPIC_API_KEY in your .env file.")
        sys.exit(1)

    config_path = BASE_DIR / "config.yaml"
    with open(config_path) as f:
        config = yaml.safe_load(f)

    conn = init_db()

    def _shutdown(sig, frame):
        logger.info("Interrupted — shutting down cleanly.")
        conn.close()
        sys.exit(0)

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    mode_label = args.mode.upper()
    auto_label = "AUTO" if (args.auto or not config.get("human_approval", True)) else "HUMAN-APPROVAL"
    logger.info(f"Starting LinkedIn agent — mode={mode_label} approval={auto_label}")

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=args.headless)
        context = browser.new_context(
            viewport={"width": 1280, "height": 800},
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
        )
        page = context.new_page()

        try:
            login(page, email, password)
        except LinkedInAuthError as e:
            logger.error(str(e))
            browser.close()
            conn.close()
            sys.exit(1)

        try:
            if args.mode in ("run", "dry-run"):
                run_connections(page, conn, config, args)
            if args.mode in ("messages", "dry-run"):
                run_messages(page, conn, config, args)
        finally:
            browser.close()
            conn.close()
            logger.info("Done.")


if __name__ == "__main__":
    main()
