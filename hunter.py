
import csv
import datetime as dt
import os
import re
import time
from collections import defaultdict
from zoneinfo import ZoneInfo

import pandas as pd
from jobspy import scrape_jobs

from portals import search_portals


# ============================================================
# CONFIGURATION
# ============================================================

CITIES = [
    "Pune",
    "Bengaluru",
    "Hyderabad",
    "Noida",
    "Ahmedabad",
    "Gandhinagar",
    "Remote",
]

# Search broad role families while keeping Cloud/AWS first.
ROLES = [
    "AWS cloud intern",
    "cloud computing intern",
    "devops intern",
    "backend developer intern",
    "software developer intern",
    "full stack developer intern",
    ".NET developer intern",
    "Java developer intern",
    "QA automation testing intern",
    "cyber security intern",
]

SITES = [
    "indeed",
    "linkedin",
    "naukri",
    "glassdoor",
]

NAMES = {
    "indeed": "Indeed",
    "linkedin": "LinkedIn",
    "naukri": "Naukri",
    "glassdoor": "Glassdoor",
}

# 14 browser portals + 4 JobSpy sources.
EXPECTED_PORTALS = 18

# Target 30 genuinely eligible new internships.
LIMIT = 30

# Minimum verified monthly compensation.
MIN_MONTHLY_INR = 25000

SEEN = "seen.csv"

# Keep searches reasonably conservative.
RESULTS_PER_SEARCH = 10
HOURS_OLD = 168
REQUEST_DELAY = 1.2

# Previously observed access restrictions.
# These providers get one conservative attempt per run.
RESTRICTED_PROVIDERS = {"linkedin", "glassdoor"}


# ============================================================
# ROLE PRIORITY
# ============================================================

ROLE_PRIORITIES = [
    (
        1,
        re.compile(
            r"\b(aws|amazon web services|cloud|devops|sre|"
            r"site reliability|platform engineer|infrastructure)\b",
            re.I,
        ),
    ),
    (
        2,
        re.compile(
            r"\b(backend|back-end|node\.?js|python developer|"
            r"api developer|server[- ]side)\b",
            re.I,
        ),
    ),
    (
        3,
        re.compile(
            r"\b(full[- ]?stack|react|web developer|"
            r"frontend|front-end)\b",
            re.I,
        ),
    ),
    (
        4,
        re.compile(
            r"\b(\.net|asp\.net|c#|dotnet)\b",
            re.I,
        ),
    ),
    (
        5,
        re.compile(
            r"\b(java|spring boot)\b",
            re.I,
        ),
    ),
    (
        6,
        re.compile(
            r"\b(qa|quality assurance|testing|"
            r"test automation|selenium|playwright)\b",
            re.I,
        ),
    ),
    (
        7,
        re.compile(
            r"\b(cyber ?security|soc analyst|"
            r"security analyst|information security)\b",
            re.I,
        ),
    ),
]


# ============================================================
# GENERAL HELPERS
# ============================================================

def clean(value):
    """Convert pandas and other values into safe strings."""
    if value is None:
        return ""

    try:
        if pd.isna(value):
            return ""
    except (TypeError, ValueError):
        pass

    return str(value).strip()


def normalized_key(company, title, city):
    """Create a stable duplicate-detection key."""
    values = (company, title, city)

    return "|".join(
        re.sub(r"[^a-z0-9]", "", str(value).lower())
        for value in values
    )


def cell(value):
    """Make text safe for Markdown table cells."""
    return re.sub(
        r"\s+",
        " ",
        clean(value)
    ).replace("|", "/")


def parse_date(value):
    """Return an ISO date when the source provides a usable date."""
    value = clean(value)

    if not value:
        return ""

    try:
        return pd.to_datetime(
            value,
            errors="coerce",
            utc=True
        ).strftime("%Y-%m-%d")
    except (ValueError, TypeError):
        return ""


def role_priority(title):
    """Lower number means higher priority."""
    for priority, pattern in ROLE_PRIORITIES:
        if pattern.search(title):
            return priority

    return 99


def today_ist():
    return dt.datetime.now(
        ZoneInfo("Asia/Kolkata")
    ).date().isoformat()


# ============================================================
# DUPLICATE HISTORY
# ============================================================

seen = set()

if os.path.exists(SEEN):
    with open(SEEN, newline="", encoding="utf-8") as file:
        reader = csv.DictReader(file)

        for row in reader:
            url = clean(row.get("url"))
            job_key = clean(row.get("key"))

            if url:
                seen.add(url)

            if job_key:
                seen.add(job_key)


# ============================================================
# COMPENSATION NORMALIZATION
# ============================================================

PERIOD_MULTIPLIERS = {
    "hour": 176,
    "hourly": 176,
    "per hour": 176,
    "day": 22,
    "daily": 22,
    "per day": 22,
    "week": 52 / 12,
    "weekly": 52 / 12,
    "per week": 52 / 12,
    "month": 1,
    "monthly": 1,
    "per month": 1,
    "year": 1 / 12,
    "yearly": 1 / 12,
    "annual": 1 / 12,
    "annually": 1 / 12,
    "per year": 1 / 12,
}


def normalize_period(period):
    period = clean(period).lower()
    period = re.sub(r"[_-]", " ", period)
    period = re.sub(r"\s+", " ", period).strip()

    aliases = {
        "hr": "hour",
        "hrs": "hour",
        "hour": "hourly",
        "hours": "hourly",
        "day": "daily",
        "days": "daily",
        "week": "weekly",
        "weeks": "weekly",
        "month": "monthly",
        "months": "monthly",
        "year": "yearly",
        "years": "yearly",
        "annually": "annual",
    }

    return aliases.get(period, period)


def monthly_amount(amount, period):
    """Convert a verified INR amount to a monthly equivalent."""
    try:
        amount = float(
            str(amount).replace(",", "").replace("₹", "").strip()
        )
    except (ValueError, TypeError):
        return None

    period = normalize_period(period)
    multiplier = PERIOD_MULTIPLIERS.get(period)

    if multiplier is None or amount <= 0:
        return None

    return amount * multiplier


def currency_is_inr(currency):
    currency = clean(currency).lower()

    return currency in {
        "inr",
        "₹",
        "rs",
        "rs.",
        "rupee",
        "rupees",
        "indian rupee",
        "indian rupees",
    }


def structured_compensation(job):
    """
    Read JobSpy compensation fields.

    Uses the minimum disclosed amount, not the maximum,
    to ensure the salary floor is actually met.
    """
    currency = clean(job.get("currency"))
    minimum = clean(job.get("min_amount"))
    period = clean(job.get("interval"))

    if not minimum or not period:
        return None

    if not currency_is_inr(currency):
        return None

    amount = monthly_amount(minimum, period)

    if amount is None:
        return None

    return {
        "monthly": amount,
        "display": (
            f"₹{float(minimum.replace(',', '')):,.0f} "
            f"{normalize_period(period)}"
        ),
    }


def text_compensation(text):
    """
    Extract an explicit INR compensation amount and period.

    A range uses its lower value.
    'Up to' and maximum-only amounts are not accepted.
    """
    text = clean(text)

    if not text:
        return None

    patterns = [
        re.compile(
            r"(?P<currency>₹|INR|Rs\.?)\s*"
            r"(?P<minimum>[\d,]+(?:\.\d+)?)"
            r"(?:\s*(?:-|to|–|—)\s*"
            r"(?:₹|INR|Rs\.?)?\s*"
            r"(?P<maximum>[\d,]+(?:\.\d+)?))?"
            r"\s*(?P<period>per\s+month|per\s+week|per\s+day|"
            r"per\s+hour|per\s+year|monthly|weekly|daily|"
            r"hourly|yearly|annual|annually)\b",
            re.I,
        ),
        re.compile(
            r"(?P<period>monthly|weekly|daily|hourly|yearly|annual)"
            r"\s*(?:stipend|salary|compensation)?\s*"
            r"(?:of|:|-)?\s*"
            r"(?P<currency>₹|INR|Rs\.?)\s*"
            r"(?P<minimum>[\d,]+(?:\.\d+)?)"
            r"(?:\s*(?:-|to|–|—)\s*"
            r"(?:₹|INR|Rs\.?)?\s*"
            r"(?P<maximum>[\d,]+(?:\.\d+)?))?",
            re.I,
        ),
    ]

    for pattern in patterns:
        for match in pattern.finditer(text):
            start = max(0, match.start() - 35)
            context = text[start:match.end() + 20].lower()

            if re.search(r"\b(up to|upto|maximum|max\.?)\b", context):
                continue

            minimum = match.group("minimum")
            period = match.group("period")

            amount = monthly_amount(minimum, period)

            if amount is None:
                continue

            return {
                "monthly": amount,
                "display": (
                    f"₹{float(minimum.replace(',', '')):,.0f} "
                    f"{normalize_period(period)}"
                ),
            }

    return None


def get_compensation(job, description):
    """
    Prefer structured compensation.
    Fall back to explicit compensation in the description.
    """
    result = structured_compensation(job)

    if result is None:
        result = text_compensation(description)

    if result is None:
        return None

    if result["monthly"] < MIN_MONTHLY_INR:
        return None

    return result


# ============================================================
# WORK ARRANGEMENT FILTER
# ============================================================

REMOTE_PATTERN = re.compile(
    r"\b("
    r"fully remote|100%\s*remote|remote[- ]only|"
    r"work from anywhere|work from home|wfh|"
    r"remote position|remote internship|"
    r"permanently remote"
    r")\b",
    re.I,
)

HYBRID_PATTERN = re.compile(
    r"\b("
    r"hybrid|"
    r"partially remote|"
    r"part[- ]time remote|"
    r"office and remote|"
    r"work from office and home"
    r")\b",
    re.I,
)

ONSITE_PATTERN = re.compile(
    r"\b("
    r"on[- ]?site|in[- ]office|work from office|"
    r"office[- ]based|at the office|"
    r"work at office|in person|in-person"
    r")\b",
    re.I,
)


def get_work_mode(job, description):
    """
    Only explicitly confirmed onsite or hybrid roles qualify.
    Unknown work arrangements are excluded.
    """
    explicit_mode = clean(
        job.get("work_mode")
        or job.get("work_arrangement")
        or job.get("location_type")
    ).lower()

    combined = " ".join([
        explicit_mode,
        clean(job.get("title")),
        clean(description),
    ])

    if HYBRID_PATTERN.search(combined):
        return "Hybrid"

    if REMOTE_PATTERN.search(combined):
        return None

    if ONSITE_PATTERN.search(combined):
        return "Onsite"

    if explicit_mode in {"hybrid", "onsite", "on-site", "in-office"}:
        return "Hybrid" if explicit_mode == "hybrid" else "Onsite"

    return None


# ============================================================
# JOB VALIDATION
# ============================================================

INTERN_PATTERN = re.compile(
    r"\b(intern(ship)?|trainee)\b",
    re.I,
)

UNPAID_PATTERN = re.compile(
    r"\b(unpaid|without stipend|no stipend|"
    r"commission[- ]only|unpaid internship)\b",
    re.I,
)

EXCLUDED_PATTERN = re.compile(
    r"\b("
    r"senior intern|lead intern|"
    r"experienced professional|"
    r"commission only"
    r")\b",
    re.I,
)


def validate_job(job, city):
    """
    Return a normalized eligible job or None.
    """
    title = clean(job.get("title"))
    company = clean(job.get("company"))
    url = clean(job.get("job_url") or job.get("url"))
    description = clean(job.get("description"))

    if not title or not company or not url:
        return None

    if not INTERN_PATTERN.search(title):
        return None

    if EXCLUDED_PATTERN.search(title):
        return None

    combined = f"{title}\n{description}"

    if UNPAID_PATTERN.search(combined):
        return None

    work_mode = get_work_mode(job, description)

    if work_mode not in {"Onsite", "Hybrid"}:
        return None

    compensation = get_compensation(job, description)

    if compensation is None:
        return None

    posted = parse_date(job.get("date_posted"))

    return {
        "title": title,
        "company": company,
        "city": city,
        "url": url,
        "posted": posted,
        "pay": compensation["display"],
        "monthly_inr": compensation["monthly"],
        "work_mode": work_mode,
        "portal": clean(job.get("portal")),
    }


# ============================================================
# JOBSPY SEARCH
# ============================================================

found = []
errors = set()
status = {}

for site in SITES:
    before = len(found)
    failures = 0
    blocked = False

    # LinkedIn and Glassdoor have previously returned
    # HTTP 429 and 403 respectively. Keep one attempt per run.
    if site in RESTRICTED_PROVIDERS:
        search_locations = ["India"]
        search_roles = ["software developer intern"]
    else:
        search_locations = CITIES
        search_roles = ROLES

    for city in search_locations:
        for role in search_roles:

            location = (
                "India"
                if city == "Remote"
                else f"{city}, India"
            )

            try:
                jobs = scrape_jobs(
                    site_name=[site],
                    search_term=role,
                    location=location,
                    is_remote=False,
                    hours_old=HOURS_OLD,
                    results_wanted=RESULTS_PER_SEARCH,
                    country_indeed="India",
                    verbose=0,
                )

                failures = 0

            except Exception as error:
                message = str(error)
                errors.add(f"{site}: {message[:160]}")
                failures += 1

                if re.search(
                    r"\b(403|429|forbidden|too many requests|"
                    r"rate.?limit|blocked)\b",
                    message,
                    re.I,
                ):
                    blocked = True
                    break

                if failures >= 3:
                    break

                time.sleep(REQUEST_DELAY)
                continue

            if jobs is None or jobs.empty:
                time.sleep(REQUEST_DELAY)
                continue

            for _, row in jobs.iterrows():
                raw_job = row.to_dict()

                normalized = validate_job(raw_job, city)

                if normalized is None:
                    continue

                normalized["portal"] = NAMES[site]
                normalized["key"] = normalized_key(
                    normalized["company"],
                    normalized["title"],
                    normalized["city"],
                )

                found.append(normalized)

            time.sleep(REQUEST_DELAY)

        if blocked or failures >= 3:
            break

    if blocked:
        status[NAMES[site]] = (
            "Access restricted; stopped further requests"
        )
    elif failures >= 3:
        status[NAMES[site]] = (
            "Search stopped after repeated errors"
        )
    else:
        status[NAMES[site]] = (
            f"Searched, {len(found) - before} eligible matches"
        )


# ============================================================
# ADDITIONAL 14 PORTALS
# ============================================================

try:
    extra, extra_status = search_portals()

    for raw_job in extra:
        # Browser portal results should provide title, company,
        # url, description, and compensation/work-mode evidence.
        raw_job = dict(raw_job)

        if not raw_job.get("portal"):
            raw_job["portal"] = "Browser portal"

        city = clean(raw_job.get("city"))

        if not city:
            city = "India"

        normalized = validate_job(raw_job, city)

        if normalized is None:
            continue

        normalized["portal"] = clean(
            raw_job.get("portal")
        ) or "Browser portal"

        normalized["key"] = normalized_key(
            normalized["company"],
            normalized["title"],
            normalized["city"],
        )

        found.append(normalized)

    status.update(extra_status)

except Exception as error:
    errors.add(
        "Browser search: " + str(error)[:160]
    )

    status["Additional portals"] = (
        "Browser search failed; see Problems"
    )


# ============================================================
# DEDUPLICATION
# ============================================================

unique_jobs = {}
for job in found:
    url = clean(job["url"])
    job_key = clean(job["key"])

    if not url or not job_key:
        continue

    if url in seen or job_key in seen:
        continue

    # Remove duplicate results from different search queries.
    if job_key not in unique_jobs:
        unique_jobs[job_key] = job

    elif (
        unique_jobs[job_key]["monthly_inr"]
        < job["monthly_inr"]
    ):
        unique_jobs[job_key] = job


# ============================================================
# SORTING AND FAIR PORTAL ROTATION
# ============================================================

eligible = list(unique_jobs.values())

eligible.sort(
    key=lambda job: (
        role_priority(job["title"]),
        -job["monthly_inr"],
        job["posted"] or "0000-00-00",
    ),
    reverse=False,
)

# Keep portal representation balanced rather than allowing
# one source to occupy the entire report.
queues = defaultdict(list)

for job in eligible:
    queues[job["portal"]].append(job)

new = []

while queues and len(new) < LIMIT:
    for portal in list(queues.keys()):
        if not queues[portal]:
            del queues[portal]
            continue

        job = queues[portal].pop(0)

        if (
            job["url"] in seen
            or job["key"] in seen
        ):
            continue

        seen.add(job["url"])
        seen.add(job["key"])

        new.append(job)

        if len(new) >= LIMIT:
            break


# ============================================================
# REPORT GENERATION
# ============================================================

today = today_ist()

lines = [
    f"# New internships, {today}",
    "",
    f"**{len(new)} new eligible internships found.**",
    "",
    f"Minimum verified compensation: ₹{MIN_MONTHLY_INR:,}/month.",
    "",
    "Work arrangements: Onsite and Hybrid only.",
    "",
    "Fully remote, unpaid, commission-only, "
    "and undisclosed-compensation listings are excluded.",
    "",
    "| Portal | Company | Role | City | Work Mode | Posted | Monthly Equivalent | Stipend Details | Apply |",
    "|---|---|---|---|---|---|---:|---|---|",
]

for job in new:
    monthly = round(job["monthly_inr"])

    lines.append(
        f"| {cell(job['portal'])} "
        f"| {cell(job['company'])} "
        f"| {cell(job['title'])} "
        f"| {cell(job['city'])} "
        f"| {job['work_mode']} "
        f"| {job['posted'] or '-'} "
        f"| ₹{monthly:,} "
        f"| {cell(job['pay'])} "
        f"| [Open]({job['url']}) |"
    )


# ============================================================
# SOURCE STATUS
# ============================================================

lines += [
    "",
    "## All 18 portals",
    "",
]

for portal, result in status.items():
    lines.append(
        f"- **{cell(portal)}:** {cell(result)}"
    )

lines += [
    "",
    "## Search summary",
    "",
    f"- Eligible results collected: {len(eligible)}",
    f"- New jobs reported: {len(new)}",
    f"- Daily target: {LIMIT}",
    f"- Minimum monthly compensation: ₹{MIN_MONTHLY_INR:,}",
    f"- Compensation must be disclosed and verifiable.",
    f"- Only explicitly confirmed onsite/hybrid roles are included.",
]

if len(new) < LIMIT:
    lines += [
        "",
        (
            f"Only {len(new)} eligible new listings were found. "
            "The report has not been padded with duplicates, "
            "unverified salaries, or unsuitable work arrangements."
        ),
    ]

if errors:
    lines += [
        "",
        "## Problems",
        "",
    ]

    for error in sorted(errors)[:20]:
        lines.append(
            f"- {cell(error)}"
        )


# ============================================================
# SAVE REPORTS
# ============================================================

os.makedirs("reports", exist_ok=True)

report_text = "\n".join(lines) + "\n"

dated_path = f"reports/{today}.md"

if os.path.exists(dated_path):
    timestamp = dt.datetime.now(
        ZoneInfo("Asia/Kolkata")
    ).strftime("%H%M%S")

    dated_path = f"reports/{today}_{timestamp}.md"

with open(
    dated_path,
    "w",
    encoding="utf-8"
) as file:
    file.write(report_text)

with open(
    "reports/latest.md",
    "w",
    encoding="utf-8"
) as file:
    file.write(report_text)


# ============================================================
# SAVE HISTORY
# ============================================================

first = not os.path.exists(SEEN)

with open(
    SEEN,
    "a",
    newline="",
    encoding="utf-8"
) as file:

    writer = csv.DictWriter(
        file,
        fieldnames=["date", "key", "url"],
    )

    if first:
        writer.writeheader()

    for job in new:
        writer.writerow({
            "date": today,
            "key": job["key"],
            "url": job["url"],
        })


# ============================================================
# FINAL CONSOLE SUMMARY
# ============================================================

print("=" * 60)
print("INTERNSHIP HUNTER COMPLETED")
print("=" * 60)
print(f"Date: {today}")
print(f"Eligible listings collected: {len(eligible)}")
print(f"New internships reported: {len(new)}")
print(f"Daily target: {LIMIT}")
print(f"Minimum monthly compensation: ₹{MIN_MONTHLY_INR:,}")
print(f"Report: {dated_path}")
print("Latest report: reports/latest.md")
print(f"History: {SEEN}")
print("=" * 60)
