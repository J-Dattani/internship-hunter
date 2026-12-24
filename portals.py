
"""
Internship Hunter — Additional 14 job portals.

Uses Playwright to inspect publicly accessible first-page listings.
Respects robots.txt and does not bypass logins, CAPTCHAs,
rate limits, or other access restrictions.

Output is compatible with hunter.py.
"""

import re
import time
from urllib.parse import urlsplit, urljoin
from urllib.robotparser import RobotFileParser

import requests


# ============================================================
# PORTAL CONFIGURATION
# ============================================================

PORTALS = {
    "Internshala": "https://internshala.com/internships/",
    "Wellfound": "https://wellfound.com/jobs",
    "Cutshort": "https://cutshort.io/jobs",
    "Instahyre": "https://www.instahyre.com/jobs",
    "Foundit": "https://www.foundit.in/search/internship-jobs",
    "Freshersworld": "https://www.freshersworld.com/internship-jobs",
    "Hirist": "https://www.hirist.tech/",
    "TimesJobs": "https://www.timesjobs.com/",
    "Shine": "https://www.shine.com/job-search/internship-jobs",
    "National Career Service": "https://www.ncs.gov.in/",
    "Apna": "https://apna.co/jobs",
    "FreshersNow": "https://www.freshersnow.com/internships/",
    "LetsIntern": "https://letsintern.com/",
    "Youth4work": "https://www.youth4work.com/",
}


# ============================================================
# SEARCH CONFIGURATION
# ============================================================

MIN_TITLE_LENGTH = 8
MAX_TITLE_LENGTH = 120
MAX_CARD_LENGTH = 2500
PAGE_TIMEOUT = 45000
WAIT_AFTER_LOAD_MS = 3500
REQUEST_DELAY_SECONDS = 1.5

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


# ============================================================
# ROLE FILTERS
# ============================================================

TECH = re.compile(
    r"\b("
    r"cloud|aws|devops|sre|platform|infrastructure|"
    r"back.?end|full.?stack|front.?end|frontend|"
    r"\.net|dotnet|c#|java|node(?:\.?js)?|python|"
    r"software|developer|engineer|sde|"
    r"qa|quality assurance|testing|automation|"
    r"cyber|security|soc analyst|web development|"
    r"react|api"
    r")\b",
    re.I,
)

INTERN = re.compile(
    r"\b(intern(?:ship)?|trainee)\b",
    re.I,
)

UNPAID = re.compile(
    r"\b("
    r"unpaid|without stipend|no stipend|"
    r"commission[- ]only|unpaid internship"
    r")\b",
    re.I,
)

# Location matching is intentionally limited to the user's
# selected cities. Remote is retained as a search label, but
# fully remote jobs are rejected by the hunter.py work-mode filter.
CITY_PATTERNS = {
    "Pune": r"\bpune\b",
    "Bengaluru": r"\b(bengaluru|bangalore)\b",
    "Hyderabad": r"\bhyderabad\b",
    "Noida": r"\bnoida\b",
    "Ahmedabad": r"\bahmedabad\b",
    "Gandhinagar": r"\bgandhinagar\b",
    "Remote": r"\b(remote|work from home|wfh)\b",
}


# ============================================================
# PLAYWRIGHT EXTRACTION
# ============================================================

# Extract anchor text, URL and the nearest useful parent card.
# The parent traversal is bounded to avoid selecting the entire page.
LINKS_JS = r"""
elements => elements.map(anchor => {
    let box = anchor;
    let previousLength = 0;

    for (let i = 0; i < 5 && box.parentElement; i++) {
        const parent = box.parentElement;
        const text = (parent.innerText || "").trim();

        if (!text) break;
        if (text.length > 2500) break;

        box = parent;

        if (text.length > 80 && text.length > previousLength) {
            previousLength = text.length;
        }
    }

    return {
        title: (anchor.innerText || anchor.getAttribute("aria-label") || "").trim(),
        url: anchor.href,
        card: (box.innerText || "").trim()
    };
})
"""


# ============================================================
# TEXT HELPERS
# ============================================================

def clean(value):
    if value is None:
        return ""

    return re.sub(
        r"\s+",
        " ",
        str(value)
    ).strip()


def normalize_url(url, page_url):
    """Resolve relative URLs and reject unsafe/non-web destinations."""
    if not url:
        return ""

    absolute = urljoin(page_url, url.strip())

    parts = urlsplit(absolute)

    if parts.scheme not in {"http", "https"}:
        return ""

    if not parts.netloc:
        return ""

    return absolute


def detect_city(text):
    """Return a configured city if it is explicitly present."""
    text = clean(text)

    for city, pattern in CITY_PATTERNS.items():
        if re.search(pattern, text, re.I):
            return city

    return None


def extract_company(card, title):
    """
    Estimate company name from public card text.

    This is a heuristic. The full listing should be checked
    before treating the extracted company as verified.
    """
    lines = [
        clean(line)
        for line in card.splitlines()
        if clean(line)
    ]

    excluded = re.compile(
        r"\b("
        r"apply now|view job|view details|"
        r"internship|intern|trainee|"
        r"full time|part time|hybrid|remote|"
        r"onsite|on-site|work from home|"
        r"₹|inr|stipend|salary|"
        r"posted|days ago|hours ago"
        r")\b",
        re.I,
    )

    normalized_title = clean(title).lower()

    for line in lines:
        if line.lower() == normalized_title:
            continue

        if len(line) < 2 or len(line) > 100:
            continue

        if excluded.search(line):
            continue

        if re.search(r"\b(pune|bengaluru|bangalore|hyderabad|"
                     r"noida|ahmedabad|gandhinagar)\b", line, re.I):
            continue

        return line[:80]

    return ""


# ============================================================
# ROBOTS.TXT COMPLIANCE
# ============================================================

_robot_cache = {}


def allowed(url):
    """
    Check robots.txt before opening a portal.

    Conservative behavior:
    - 2xx: parse and obey robots.txt.
    - 404: no robots.txt file found; access may proceed.
    - 401/403: deny.
    - 429/5xx/network error: deny to avoid repeated access.
    """
    parts = urlsplit(url)

    robots_url = f"{parts.scheme}://{parts.netloc}/robots.txt"

    if robots_url in _robot_cache:
        return _robot_cache[robots_url]

    try:
        response = requests.get(
            robots_url,
            headers={"User-Agent": USER_AGENT},
            timeout=15,
            allow_redirects=True,
        )

        if response.status_code == 404:
            _robot_cache[robots_url] = True
            return True

        if response.status_code != 200:
            _robot_cache[robots_url] = False
            return False

        parser = RobotFileParser()
        parser.set_url(robots_url)
        parser.parse(response.text.splitlines())

        result = parser.can_fetch(USER_AGENT, url)

        _robot_cache[robots_url] = result

        return result

    except requests.RequestException:
        _robot_cache[robots_url] = False
        return False


# ============================================================
# LISTING EXTRACTION
# ============================================================

def pick(links, page_url):
    """
    Extract plausible technology internship listings.

    Returns a list of normalized dictionaries compatible
    with hunter.py. Compensation and work-mode eligibility
    are verified again by hunter.py.
    """
    jobs = []
    seen_urls = set()

    for item in links:
        if not isinstance(item, dict):
            continue

        title = clean(item.get("title"))
        url = normalize_url(item.get("url"), page_url)
        card = clean(item.get("card"))

        if not url:
            continue

        if url.rstrip("/") == page_url.rstrip("/"):
            continue

        if url in seen_urls:
            continue

        if not (
            MIN_TITLE_LENGTH
            <= len(title)
            <= MAX_TITLE_LENGTH
        ):
            continue

        if not TECH.search(title):
            continue

        # Internship must appear in the title itself.
        # A card containing the word internship somewhere
        # is not enough to establish the role type.
        if not INTERN.search(title):
            continue

        if UNPAID.search(card):
            continue

        if len(urlsplit(url).path) < 8:
            continue

        if len(card) > MAX_CARD_LENGTH:
            card = card[:MAX_CARD_LENGTH]

        city = detect_city(card)

        if not city:
            continue

        company = extract_company(card, title)

        # Do not invent company names when extraction fails.
        if not company:
            company = "Not identified"

        seen_urls.add(url)

        jobs.append({
            "title": title,
            "company": company,
            "city": city,
            "url": url,
            "job_url": url,
            "posted": "",
            "description": card,
            "pay": "",
            "work_mode": "",
            "portal": "",
        })

    return jobs


# ============================================================
# PAGE ACCESS CHECKS
# ============================================================

def page_mentions_captcha(page):
    """Detect common CAPTCHA or human-verification messages."""
    try:
        text = page.locator("body").inner_text(timeout=5000)

        return bool(
            re.search(
                r"captcha|verify you are human|"
                r"checking your browser|"
                r"security verification",
                text,
                re.I,
            )
        )

    except Exception:
        return False


def page_mentions_login(page):
    """Detect pages that appear to require account access."""
    try:
        text = page.locator("body").inner_text(timeout=5000)

        return bool(
            re.search(
                r"sign in to continue|"
                r"log in to view jobs|"
                r"login required|"
                r"please sign in",
                text,
                re.I,
            )
        )

    except Exception:
        return False


# ============================================================
# PORTAL SEARCH
# ============================================================

def search_portals():
    """
    Visit each configured portal once.

    Reads publicly visible first-page job links only.
    Does not authenticate, bypass restrictions, or crawl
    hidden APIs.
    """
    from playwright.sync_api import sync_playwright

    found = []
    status = {}

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            headless=True
        )

        context = browser.new_context(
            user_agent=USER_AGENT,
            viewport={
                "width": 1440,
                "height": 1000,
            },
            locale="en-IN",
        )

        for name, url in PORTALS.items():
            page = context.new_page()

            try:
                if not allowed(url):
                    status[name] = (
                        "Not searched: robots.txt disallows access "
                        "or its availability could not be verified"
                    )
                    continue

                response = page.goto(
                    url,
                    timeout=PAGE_TIMEOUT,
                    wait_until="domcontentloaded",
                )

                if response:
                    response_status = response.status

                    if response_status == 429:
                        status[name] = (
                            "Rate limited (HTTP 429); stopped"
                        )
                        continue

                    if response_status in {401, 403}:
                        status[name] = (
                            f"Access restricted (HTTP {response_status})"
                        )
                        continue

                    if response_status >= 500:
                        status[name] = (
                            f"Server error (HTTP {response_status})"
                        )
                        continue

                    if response_status >= 400:
                        status[name] = (
                            f"Unavailable (HTTP {response_status})"
                        )
                        continue

                page.wait_for_timeout(
                    WAIT_AFTER_LOAD_MS
                )

                if page_mentions_captcha(page):
                    status[name] = (
                        "CAPTCHA/human verification detected; skipped"
                    )
                    continue

                if page_mentions_login(page):
                    status[name] = (
                        "Login required; public listings unavailable"
                    )
                    continue

                extracted = page.eval_on_selector_all(
                    "a[href]",
                    LINKS_JS,
                )

                jobs = pick(extracted, url)

                for job in jobs:
                    job["portal"] = name

                found.extend(jobs)

                status[name] = (
                    f"First page loaded; "
                    f"{len(jobs)} candidate listings extracted"
                )

            except Exception as error:
                message = str(error).splitlines()[0][:120]

                status[name] = (
                    f"Failed: {message}"
                )

            finally:
                page.close()

            time.sleep(REQUEST_DELAY_SECONDS)

        context.close()
        browser.close()

    return found, status


# ============================================================
# DIRECT EXECUTION TEST
# ============================================================

if __name__ == "__main__":
    jobs, statuses = search_portals()

    print("=" * 55)
    print("INTERNSHIP HUNTER — 14 PORTAL TEST")
    print("=" * 55)

    print(f"Candidate listings extracted: {len(jobs)}")

    for portal, result in statuses.items():
        print(f"{portal}: {result}")

    print("=" * 55)
