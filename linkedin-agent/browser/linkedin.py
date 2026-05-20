"""Playwright-based LinkedIn browser automation."""

import random
import time
import logging
from typing import Optional

from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError

logger = logging.getLogger(__name__)

LINKEDIN_BASE = "https://www.linkedin.com"


class LinkedInAuthError(Exception):
    pass


class LinkedInRateLimitError(Exception):
    pass


def random_delay(config: dict) -> None:
    delay = random.uniform(
        config["delays"]["min_seconds"],
        config["delays"]["max_seconds"],
    )
    logger.info(f"Waiting {delay:.0f}s before next action...")
    time.sleep(delay)


def login(page: Page, email: str, password: str) -> None:
    logger.info("Logging in to LinkedIn...")
    page.goto(f"{LINKEDIN_BASE}/login", wait_until="domcontentloaded")

    page.fill('input[name="session_key"]', email)
    page.fill('input[name="session_password"]', password)
    page.click('button[type="submit"]')

    try:
        page.wait_for_url("**/feed/**", timeout=15_000)
        logger.info("Login successful.")
    except PlaywrightTimeoutError:
        if "checkpoint" in page.url or "challenge" in page.url:
            raise LinkedInAuthError(
                "LinkedIn triggered a security challenge. "
                "Complete it manually in the browser and re-run."
            )
        if "login" in page.url:
            raise LinkedInAuthError("Login failed — check LINKEDIN_EMAIL and LINKEDIN_PASSWORD.")
        # Already past login (e.g. redirected to home)
        logger.info("Login successful (redirected).")


def _extract_profile_card(card) -> Optional[dict]:
    try:
        name_el = card.query_selector(".discover-person-card__name, .member-insights__name, a.app-aware-link")
        title_el = card.query_selector(".discover-person-card__occupation, .member-insights__occupation")
        link_el = card.query_selector("a[href*='/in/']")

        if not link_el:
            return None

        href = link_el.get_attribute("href") or ""
        profile_url = href.split("?")[0].rstrip("/")
        if not profile_url or "/in/" not in profile_url:
            return None

        name = name_el.inner_text().strip() if name_el else ""
        raw_title = title_el.inner_text().strip() if title_el else ""

        # Split "Title at Company" pattern
        title, company = raw_title, ""
        if " at " in raw_title:
            parts = raw_title.split(" at ", 1)
            title, company = parts[0].strip(), parts[1].strip()

        return {"profile_url": profile_url, "name": name, "title": title, "company": company, "about": ""}
    except Exception as e:
        logger.debug(f"Card extraction error: {e}")
        return None


def scrape_my_network(page: Page, limit: int = 100) -> list[dict]:
    """Navigate to My Network and scrape suggested connection profiles."""
    logger.info("Navigating to My Network...")
    page.goto(f"{LINKEDIN_BASE}/mynetwork/", wait_until="domcontentloaded")
    time.sleep(3)

    profiles = []
    seen_urls = set()

    # Scroll to load more cards
    for _ in range(5):
        page.evaluate("window.scrollBy(0, 800)")
        time.sleep(1.5)

    cards = page.query_selector_all(
        ".discover-person-card, .mn-pymk-iso__card, [data-view-name='pymk-card']"
    )
    logger.info(f"Found {len(cards)} profile cards.")

    for card in cards:
        if len(profiles) >= limit:
            break
        profile = _extract_profile_card(card)
        if profile and profile["profile_url"] not in seen_urls:
            seen_urls.add(profile["profile_url"])
            profiles.append(profile)

    return profiles


def scrape_profile_about(page: Page, profile_url: str) -> str:
    """Visit a profile page and grab the About section text."""
    try:
        page.goto(profile_url, wait_until="domcontentloaded", timeout=15_000)
        time.sleep(2)
        about_el = page.query_selector("#about ~ .pvs-list__container, section:has(#about) .visually-hidden")
        if about_el:
            return about_el.inner_text().strip()[:1000]
    except Exception as e:
        logger.debug(f"Could not scrape about for {profile_url}: {e}")
    return ""


def send_connection_request(page: Page, profile_url: str, note: str, dry_run: bool = False) -> bool:
    """Navigate to profile and send a connection request with a note."""
    if dry_run:
        logger.info(f"[DRY-RUN] Would send connection request to {profile_url}")
        return True

    try:
        page.goto(profile_url, wait_until="domcontentloaded", timeout=15_000)
        time.sleep(2)

        connect_btn = page.query_selector('button:has-text("Connect")')
        if not connect_btn:
            # May already be connected or pending
            logger.warning(f"No Connect button found at {profile_url}")
            return False

        connect_btn.click()
        time.sleep(1)

        # Handle "Add a note" modal
        add_note_btn = page.query_selector('button:has-text("Add a note")')
        if add_note_btn:
            add_note_btn.click()
            time.sleep(0.5)
            note_input = page.query_selector("textarea#custom-message")
            if note_input:
                note_input.fill(note[:300])

        send_btn = page.query_selector('button:has-text("Send"), button:has-text("Send now")')
        if send_btn:
            send_btn.click()
            logger.info(f"Connection request sent to {profile_url}")
            return True

        logger.warning(f"Could not complete connection request for {profile_url}")
        return False

    except Exception as e:
        logger.error(f"Error sending connection request to {profile_url}: {e}")
        return False


def send_message(page: Page, profile_url: str, body: str, dry_run: bool = False) -> bool:
    """Navigate to a connection's profile and send them a message."""
    if dry_run:
        logger.info(f"[DRY-RUN] Would send message to {profile_url}")
        return True

    try:
        page.goto(profile_url, wait_until="domcontentloaded", timeout=15_000)
        time.sleep(2)

        msg_btn = page.query_selector('button:has-text("Message"), a:has-text("Message")')
        if not msg_btn:
            logger.warning(f"No Message button found at {profile_url}")
            return False

        msg_btn.click()
        time.sleep(1)

        msg_input = page.query_selector(".msg-form__contenteditable, div[contenteditable='true']")
        if not msg_input:
            logger.warning("Could not find message input field.")
            return False

        msg_input.click()
        msg_input.type(body)
        time.sleep(0.5)

        send_btn = page.query_selector('button.msg-form__send-button, button[type="submit"]:has-text("Send")')
        if send_btn:
            send_btn.click()
            logger.info(f"Message sent to {profile_url}")
            return True

        logger.warning(f"Could not send message to {profile_url}")
        return False

    except Exception as e:
        logger.error(f"Error sending message to {profile_url}: {e}")
        return False
