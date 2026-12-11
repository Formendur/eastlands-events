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
        " (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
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
    "https://mancity.com",
    "https://mancity.com",
    "https://mancity.com",
    "https://mancity.com",
]

for url in mancity_feeds:
    try:
        resp = requests.get(url, headers=HEADERS, timeout=15)
        if resp.status_code == 200:
            c = Calendar(resp.text)
            for event in c.events:
                loc = (event.location or "").lower()
                if (
                    "etihad" in loc
                    or "joie" in loc
                    or "academy stadium" in loc
                ):
                    venue_tag = (
                        "[Etihad Stadium]"
                        if "etihad" in loc
                        else "[Joie Stadium]"
                    )
                    if not event.name.startswith("["):
                        event.name = f"{venue_tag} {event.name}"
                    key = f"{event.name.lower()}_{str(event.begin)[:10]}"
                    if key not in seen_events:
                        master_cal.events.add(event)
                        seen_events.add(key)
    except Exception as e:
        print(f"Error fetching Man City feed {url}: {e}")

# 2. CO-OP LIVE (Primary Official Site + Songkick Backup)
coop_count_before = len(master_cal.events)
try:
    coop_resp = requests.get(
        "https://www.cooplive.com/events", headers=HEADERS, timeout=15
    )
    soup = BeautifulSoup(coop_resp.text, "html.parser")
    for script in soup.find_all("script", type="application/ld+json"):
        if not script.string:
            continue
        data = json.loads(script.string)
        items = data if isinstance(data, list) else [data]
        for item in items:
            if isinstance(item, dict) and "Event" in str(item.get("@type", "")):
                add_unique_event(
                    name=f"[Co-op Live] {item.get('name', 'Event')}",
                    begin=item.get("startDate"),
                    location="Co-op Live, Manchester",
                    description=item.get(
                        "url", "https://www.cooplive.com/events"
                    ),
                )
except Exception as e:
    print(f"Error scraping Co-op Live official: {e}")

# Fallback to Songkick venue calendar if official site blocks or yields 0 events
if len(master_cal.events) == coop_count_before:
    try:
        sk_resp = requests.get(
            "https://www.songkick.com/venues/4487485-coop-live/calendar",
            headers=HEADERS,
            timeout=15,
        )
        soup = BeautifulSoup(sk_resp.text, "html.parser")
        for script in soup.find_all("script", type="application/ld+json"):
            if not script.string:
                continue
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
                        description=item.get(
                            "url",
                            "https://www.songkick.com/venues/4487485-coop-live/calendar",
                        ),
                    )
    except Exception as e:
        print(f"Error scraping Co-op Live backup: {e}")

# 3. NATIONAL CYCLING CENTRE
try:
    ncc_resp = requests.get(
        "https://www.nationalcyclingcentre.com/events",
        headers=HEADERS,
        timeout=15,
    )
    soup = BeautifulSoup(ncc_resp.text, "html.parser")
    for heading in soup.find_all(["h1", "h2", "h3"]):
        raw_text = heading.get_text(" ", strip=True)
        # Look for headings containing a year (e.g., "Event Name - Saturday 19th December 2026")
        if re.search(r"\b202[6-9]\b", raw_text):
            parts = re.split(r"\s+-\s+|\s+–\s+", raw_text, maxsplit=1)
            title = parts[0].strip()
            date_part = parts[1] if len(parts) > 1 else raw_text
            # Clean ordinal suffixes (19th -> 19) and multi-day prefixes so dateutil can parse it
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
                    description="https://www.nationalcyclingcentre.com/events",
                    all_day=True,
                )
            except Exception:
                pass
except Exception as e:
    print(f"Error scraping National Cycling Centre: {e}")

# Save merged calendar
with open("eastlands_events.ics", "w", encoding="utf-8") as f:
    f.writelines(master_cal.serialize_iter())

print(f"Done! Total events saved: {len(master_cal.events)}")
