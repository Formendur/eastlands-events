import re
from datetime import datetime, timedelta
from bs4 import BeautifulSoup
from ics import Calendar, Event
import requests

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        " (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    )
}

master_cal = Calendar()

# 1. Fetch & Filter Man City Feeds (Etihad Stadium & Joie Stadium)
mancity_feeds = [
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
                # Keep only home games at Etihad or Joie Stadium
                if (
                    "etihad" in loc
                    or "joie" in loc
                    or "academy stadium" in loc
                ):
                    master_cal.events.add(event)
    except Exception as e:
        print(f"Error fetching {url}: {e}")

# 2. Scrape Co-op Live Events
try:
    coop_resp = requests.get(
        "https://www.cooplive.com/events", headers=HEADERS, timeout=15
    )
    soup = BeautifulSoup(coop_resp.text, "html.parser")
    # Look for structured JSON-LD event data embedded in the page
    for script in soup.find_all("script", type="application/ld+json"):
        import json

        data = json.loads(script.string)
        items = data if isinstance(data, list) else [data]
        for item in items:
            if item.get("@type") in [
                "Event",
                "MusicEvent",
                "SportsEvent",
                "ComedyEvent",
            ]:
                e = Event()
                e.name = f"[Co-op Live] {item.get('name', 'Event')}"
                e.begin = item.get("startDate")
                e.location = "Co-op Live, Manchester"
                e.description = item.get("url", "https://www.cooplive.com/events")
                master_cal.events.add(e)
except Exception as e:
    print(f"Error scraping Co-op Live: {e}")

# 3. Scrape National Cycling Centre Events
try:
    ncc_resp = requests.get(
        "https://www.nationalcyclingcentre.com/events",
        headers=HEADERS,
        timeout=15,
    )
    soup = BeautifulSoup(ncc_resp.text, "html.parser")
    for card in soup.find_all(["article", "div"], class_=re.compile(r"event|card", re.I)):
        title_el = card.find(["h2", "h3", "h4"])
        date_el = card.find("time") or card.find(string=re.compile(r"\b202[6-9]\b"))
        if title_el and date_el:
            title_text = title_el.get_text(strip=True)
            date_str = date_el.get("datetime") if hasattr(date_el, "get") else str(date_el).strip()
            try:
                e = Event()
                e.name = f"[National Cycling Centre] {title_text}"
                e.begin = date_str
                e.location = "National Cycling Centre, Manchester"
                e.make_all_day()
                master_cal.events.add(e)
            except Exception:
                pass
except Exception as e:
    print(f"Error scraping NCC: {e}")

# Save the merged calendar
with open("eastlands_events.ics", "w", encoding="utf-8") as f:
    f.writelines(master_cal.serialize_iter())

print(f"Successfully generated calendar with {len(master_cal.events)} events.")
