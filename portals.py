"""The 14 portals JobSpy does not cover. Reads the first page of each with a real browser.
Respects robots.txt and never bypasses logins or CAPTCHAs."""
import re
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import requests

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
TECH = re.compile(r"cloud|aws|devops|back.?end|full.?stack|\.net\b|\bjava\b|node|software|developer|"
                  r"\bsde\b|\bqa\b|testing|cyber|security|web dev", re.I)
CITY = {"Pune": "pune", "Bengaluru": "bengaluru|bangalore", "Hyderabad": "hyderabad",
        "Noida": "noida", "Ahmedabad": "ahmedabad", "Gandhinagar": "gandhinagar",
        "Remote": "remote|work from home"}
LINKS_JS = """els => els.map(a => {
  let box = a;
  while (box.parentElement && box.parentElement.innerText.length < 600) box = box.parentElement;
  return [a.innerText, a.href, box.innerText];
})"""


def pick(links, page_url):
    """Keep links that look like one paid tech internship in a preferred city."""
    jobs, done = [], set()
    for title, url, card in links:
        title = " ".join((title or "").split())
        if not url.startswith("http") or url in done or url.rstrip("/") == page_url.rstrip("/"):
            continue
        if not (8 <= len(title) <= 120) or not TECH.search(title):
            continue
        if not re.search(r"\bintern(ship)?\b", title + " " + card, re.I):
            continue
        if len(urlsplit(url).path) < 15 or re.search(r"\bunpaid\b|commission[- ]only", card, re.I):
            continue
        city = next((c for c, p in CITY.items() if re.search(p, card, re.I)), None)
        if not city:
            continue
        pay = re.search(r"(₹|\binr\b|\brs\.?)\s*\d[\d,]*[^\n]{0,20}", card, re.I)
        lines = [l.strip() for l in card.split("\n") if l.strip() and l.strip() != title]
        done.add(url)
        jobs.append(dict(title=title, company=lines[0][:60] if lines else "Check listing",
                         city=city, url=url, posted="", pay=pay.group(0) if pay else ""))
    return jobs


def allowed(url):
    parts = urlsplit(url)
    try:
        r = requests.get(f"{parts.scheme}://{parts.netloc}/robots.txt", timeout=15)
    except requests.RequestException:
        return True
    if r.status_code != 200:
        return True
    rules = RobotFileParser()
    rules.parse(r.text.splitlines())
    return rules.can_fetch("*", url)


def search_portals():
    from playwright.sync_api import sync_playwright
    found, status = [], {}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for name, url in PORTALS.items():
            page = browser.new_page()
            try:
                if not allowed(url):
                    status[name] = "Not searched: the site's robots.txt disallows it"
                    continue
                reply = page.goto(url, timeout=45000, wait_until="domcontentloaded")
                page.wait_for_timeout(5000)
                if reply and reply.status >= 400:
                    status[name] = f"Blocked or unavailable (error {reply.status})"
                    continue
                if re.search(r"captcha|verify you are human", page.inner_text("body"), re.I):
                    status[name] = "Page mentions CAPTCHA, may be blocked. "
                jobs = pick(page.eval_on_selector_all("a[href]", LINKS_JS), url)
                for job in jobs:
                    job["portal"] = name
                found += jobs
                status[name] = status.get(name, "") + f"Loaded, {len(jobs)} matches on first page"
            except Exception as e:
                status[name] = "Failed: " + str(e).split("\n")[0][:100]
            finally:
                page.close()
        browser.close()
    return found, status
