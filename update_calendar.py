from datetime import datetime
import json
import re
from bs4 import BeautifulSoup
from dateutil import parser as date_parser
from ics import Calendar, Event
import requests

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        " (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
    ),
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
    ),
    "Accept-Language": "en-GB,en;q=0.9",
}

master_cal = Calendar()
seen_events = set()


def add_unique_event(name, begin, location, description="", all_day=False):
    key = f"{name.strip().lower()}_{str(begin)[:10]}"
    if key in seen_events:
        return
    try:
        e = Event()
        e.name = name.strip()
        e.begin = begin
        e.location = location
        e.description = description
        if all_day:
            e.make_all_day()
        master_cal.events.add(e)
        seen_events.add(key)
    except Exception as err:
        print(f"Skipping invalid event '{name}': {err}")


# 1. MAN CITY FEEDS (Etihad Stadium & Joie Stadium)
mancity_feeds = [
    (
        "https://mancity.com",
        "[Etihad Stadium]",
    ),
    (
        "https://mancity.com",
        "[Joie Stadium]",
    ),
    (
        "https://mancity.com",
        "[Joie Stadium]",
    ),
    (
        "https://mancity.com",
        "[Joie Stadium]",
    ),
]

mancity_added = 0
for url, default_venue in mancity_feeds:
    try:
        resp = requests.get(url, headers=HEADERS, timeout=15)
        if resp.status_code == 200 and "BEGIN:VCALENDAR" in resp.text:
            c = Calendar(resp.text)
            for event in c.events:
                summary = event.name or ""
                loc = (event.location or "").lower()
                is_home = (
                    summary.lower().startswith("manchester city v")
                    or "etihad" in loc
                    or "joie" in loc
                    or "academy" in loc
                )
                if is_home:
                    venue_tag = (
                        "[Etihad Stadium]" if "etihad" in loc else default_venue
                    )
                    if not summary.startswith("["):
                        event.name = f"{venue_tag} {summary}"
                    key = f"{event.name.lower()}_{str(event.begin)[:10]}"
                    if key not in seen_events:
                        master_cal.events.add(event)
                        seen_events.add(key)
                        mancity_added += 1
        else:
            print(f"Man City feed returned status {resp.status_code} for {url}")
    except Exception as e:
        print(f"Error fetching Man City feed {url}: {e}")

# Backup for Man City Men's & Women's home matches if api-prod blocks GitHub
if mancity_added == 0:
    backup_feeds = [
        ("https://fixtur.es/en/team/manchester-city", "[Etihad Stadium]"),
        ("https://fixtur.es/en/team/manchester-city-women", "[Joie Stadium]"),
    ]
    for b_url, venue_tag in backup_feeds:
        try:
            b_resp = requests.get(b_url, headers=HEADERS, timeout=15)
            soup = BeautifulSoup(b_resp.text, "html.parser")
            ics_link = soup.find("a", href=re.compile(r"\.ics"))
            if ics_link:
                cal_url = ics_link["href"].replace("webcal://", "https://")
                if cal_url.startswith("/"):
                    cal_url = "https://fixtur.es" + cal_url
                cal_resp = requests.get(cal_url, headers=HEADERS, timeout=15)
                if "BEGIN:VCALENDAR" in cal_resp.text:
                    c = Calendar(cal_resp.text)
                    for event in c.events:
                        summary = event.name or ""
                        if summary.lower().startswith("manchester city -"):
                            event.name = f"{venue_tag} {summary}"
                            key = f"{event.name.lower()}_{str(event.begin)[:10]}"
                            if key not in seen_events:
                                master_cal.events.add(event)
                                seen_events.add(key)
        except Exception as e:
            print(f"Backup Man City feed error: {e}")

# 2. CO-OP LIVE
for page in [1, 2, 3]:
    try:
        page_url = (
            "https://www.cooplive.com/events"
            if page == 1
            else f"https://cooplive.com{page}"
        )
        coop_resp = requests.get(page_url, headers=HEADERS, timeout=15)
        soup = BeautifulSoup(coop_resp.text, "html.parser")

        for script in soup.find_all("script", type="application/ld+json"):
            if not script.string:
                continue
            try:
                data = json.loads(script.string)
                items = data if isinstance(data, list) else [data]
                for item in items:
                    if isinstance(item, dict) and "Event" in str(
                        item.get("@type", "")
                    ):
                        add_unique_event(
                            name=f"[Co-op Live] {item.get('name', 'Event')}",
                            begin=item.get("startDate"),
                            location="Co-op Live, Manchester",
                            description=item.get("url", page_url),
                        )
            except Exception:
                pass

        for link in soup.find_all("a", href=re.compile(r"/events/[^?]+")):
            card = link.find_parent(["li", "article", "div"])
            if not card:
                continue
            text_blocks = [
                t.strip() for t in card.stripped_strings if len(t.strip()) > 1
            ]
            if len(text_blocks) >= 2:
                title = text_blocks[0]
                if title.lower() in ["book now", "find tickets", "more info"]:
                    continue
                date_match = next(
                    (
                        t
                        for t in text_blocks
                        if re.search(
                            r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+202[6-9]\b",
                            t,
                            re.I,
                        )
                    ),
                    None,
                )
                if date_match:
                    first_date = re.split(r"\s+-\s+|\s+–\s+", date_match)[0]
                    try:
                        parsed_dt = date_parser.parse(first_date, fuzzy=True)
                        add_unique_event(
                            name=f"[Co-op Live] {title}",
                            begin=parsed_dt.strftime("%Y-%m-%d"),
                            location="Co-op Live, Manchester",
                            description="https://www.cooplive.com"
                            + link["href"],
                            all_day=True,
                        )
                    except Exception:
                        pass
    except Exception as e:
        print(f"Error scraping Co-op Live page {page}: {e}")

# 3. NATIONAL CYCLING CENTRE
try:
    ncc_resp = requests.get(
        "https://nationalcyclingcentre.com",
        headers=HEADERS,
        timeout=15,
    )
    soup = BeautifulSoup(ncc_resp.text, "html.parser")
    for heading in soup.find_all(["h1", "h2", "h3"]):
        raw_text = heading.get_text(" ", strip=True)
        if re.search(r"\b202[6-9]\b", raw_text):
            parts = re.split(r"\s+-\s+|\s+–\s+", raw_text, maxsplit=1)
            title = parts[0].strip()
            date_part = parts[1] if len(parts) > 1 else raw_text
            clean_date = re.sub(r"(\d+)(st|nd|rd|th)", r"\1", date_part)
            clean_date = re.sub(
                r"^.*?\b(\d{1,2}\s+[A-Za-z]+\s+202\d)\b.*$", r"\1", clean_date
            )
            try:
                parsed_dt = date_parser.parse(clean_date, fuzzy=True)
                add_unique_event(
                    name=f"[National Cycling Centre] {title}",
                    begin=parsed_dt.strftime("%Y-%m-%d"),
                    location="National Cycling Centre, Manchester",
                    description="https://nationalcyclingcentre.com",
                    all_day=True,
                )
            except Exception:
                pass
except Exception as e:
    print(f"Error scraping National Cycling Centre: {e}")

# Save merged calendar
with open("eastlands_events.ics", "w", encoding="utf-8") as f:
    f.writelines(master_cal.serialize_iter())

print(
    f"Done! Total events saved: {len(master_cal.events)} (Man City:"
    f" {mancity_added})"
)
