import csv, datetime as dt, os, re
import pandas as pd
from jobspy import scrape_jobs

from portals import search_portals

CITIES = ["Pune", "Bengaluru", "Hyderabad", "Noida", "Ahmedabad", "Gandhinagar", "Remote"]
ROLES = ["cloud intern", "devops intern", "backend developer intern", ".net intern",
         "full stack intern", "java intern", "node.js intern",
         "software developer intern", "qa testing intern", "cyber security intern"]
SITES = ["indeed", "linkedin", "naukri", "glassdoor"]
NAMES = {"indeed": "Indeed", "linkedin": "LinkedIn", "naukri": "Naukri", "glassdoor": "Glassdoor"}
LIMIT = 20
SEEN = "seen.csv"


def clean(value):
    return "" if pd.isna(value) else str(value).strip()


def key(company, title, city):
    return "|".join(re.sub(r"[^a-z0-9]", "", x.lower()) for x in (company, title, city))


seen = set()
if os.path.exists(SEEN):
    with open(SEEN, encoding="utf-8") as f:
        for row in csv.DictReader(f):
            seen.update([row["url"], row["key"]])

found, errors, status = [], set(), {}
for site in SITES:
    failures = 0
    before = len(found)
    for city in CITIES:
        for role in ROLES:
            if failures >= 5:
                break
            try:
                jobs = scrape_jobs(
                    site_name=[site], search_term=role,
                    location="India" if city == "Remote" else city + ", India",
                    is_remote=city == "Remote", hours_old=72,
                    results_wanted=10, country_indeed="India", verbose=0)
                failures = 0
            except Exception as e:
                failures += 1
                errors.add(f"{site}: {str(e)[:100]}")
                continue
            for _, j in jobs.iterrows():
                title, company = clean(j.get("title")), clean(j.get("company"))
                url = clean(j.get("job_url"))
                text = clean(j.get("description"))
                if not url or not re.search(r"\bintern(ship)?\b", title, re.I):
                    continue
                if re.search(r"\bunpaid\b|commission[- ]only", text, re.I):
                    continue
                pay = ""
                if clean(j.get("min_amount")):
                    pay = f"{clean(j.get('currency'))} {clean(j.get('min_amount'))} {clean(j.get('interval'))}"
                else:
                    m = re.search(r"stipend[^\n]{0,20}?(₹|rs\.?|inr)\s*[\d,]+[^\n]{0,20}", text, re.I)
                    pay = m.group(0) if m else ""
                found.append(dict(
                    title=title, company=company, city=city, url=url,
                    posted=clean(j.get("date_posted"))[:10], pay=pay, portal=NAMES[site]))

    note = " (errors, see Problems)" if any(e.startswith(site) for e in errors) else ""
    status[NAMES[site]] = f"Searched, {len(found) - before} matches{note}"

try:
    extra, extra_status = search_portals()
    found += extra
    status.update(extra_status)
except Exception as e:
    errors.add("browser search: " + str(e)[:150])
for job in found:
    job["key"] = key(job["company"], job["title"], job["city"])

# Stipend found first, then newest first
found.sort(key=lambda x: (bool(x["pay"]), x["posted"]), reverse=True)
queues = {}
for job in found:
    queues.setdefault(job["portal"], []).append(job)
new = []
while queues and len(new) < LIMIT:  # take turns, so one portal cannot fill the list
    for portal in list(queues):
        if not queues[portal]:
            del queues[portal]
            continue
        job = queues[portal].pop(0)
        if len(new) == LIMIT or job["url"] in seen or job["key"] in seen:
            continue
        seen.update([job["url"], job["key"]])
        new.append(job)

today = (dt.datetime.utcnow() + dt.timedelta(hours=5, minutes=30)).date().isoformat()


def cell(text):
    return re.sub(r"\s+", " ", text).replace("|", "/") or "-"


lines = [f"# New internships, {today}", "", f"{len(new)} new jobs.", "",
         "| Portal | Company | Role | City | Posted | Stipend | Apply |", "|---|---|---|---|---|---|---|"]
for n in new:
    lines.append(f"| {n['portal']} | {cell(n['company'])} | {cell(n['title'])} | {n['city']} | {n['posted'] or '-'} "
                 f"| {cell(n['pay']) if n['pay'] else 'Not found, check'} | [Open]({n['url']}) |")
lines += ["", "## All 18 portals"] + [f"- {k}: {v}" for k, v in status.items()]
if errors:
    lines += ["", "## Problems"] + [f"- {cell(e)}" for e in sorted(errors)[:10]]

os.makedirs("reports", exist_ok=True)
for path in (f"reports/{today}.md", "reports/latest.md"):
    if path != "reports/latest.md" and os.path.exists(path):
        path = path.replace(".md", f"_{dt.datetime.utcnow():%H%M%S}.md")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

first = not os.path.exists(SEEN)
with open(SEEN, "a", newline="", encoding="utf-8") as f:
    w = csv.DictWriter(f, fieldnames=["date", "key", "url"])
    if first:
        w.writeheader()
    for n in new:
        w.writerow(dict(date=today, key=n["key"], url=n["url"]))
