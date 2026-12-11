#!/usr/bin/env python3
"""
Builds eastlands_events.ics: one calendar for the Etihad Campus venues.

  * Etihad Stadium  - Man City men's home games
  * Joie Stadium    - Man City Women and U21 home games
  * Co-op Live      - every event on cooplive.com/events (all pages)
  * National Cycling Centre - events on nationalcyclingcentre.com/events

Football comes from FotMob's public calendar feeds (one per team). Only home
games are kept. Needs: pip install requests beautifulsoup4
"""

import hashlib
import json
import re
import sys
import time
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# --------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------
OUTPUT_FILE = "eastlands_events.ics"
CALENDAR_NAME = "Etihad Campus Events"
KEEP_PAST_DAYS = 7          # keep events that finished up to this many days ago
DEFAULT_EVENT_HOURS = 3     # length of an event when only a start time is known
MAX_PAGES = 30              # safety limit when paging through Co-op Live
FETCH_EVENT_PAGES = True    # visit each event page to get exact times
PAGE_DELAY = 0.5            # seconds between event-page visits (be polite)
COOP_START_AT_DOORS = False # True = Co-op events start at the earliest door time

FOTMOB = "https://pub.fotmob.com/prod/pub/api/v2/calendar/team/{}.ics"

# (label, feed URL, venue to use when the feed gives no location)
FOOTBALL_FEEDS = [
    ("Man City",       FOTMOB.format(8456),   "Etihad Stadium"),
    ("Man City Women", FOTMOB.format(231488), "Joie Stadium"),
    ("Man City U21",   FOTMOB.format(860800), "Joie Stadium"),
]

# Words in a LOCATION that mean "this is one of our venues"
HOME_VENUES = {
    "etihad": "Etihad Stadium",
    "joie": "Joie Stadium",
    "academy stadium": "Joie Stadium",
    "city football academy": "Joie Stadium",
}

# Short labels shown at the start of each event title, e.g. "[Co-op] Blossoms".
# Change the right-hand side to whatever you like.
SHORT_LABELS = {
    "Etihad Stadium": "Etihad",
    "Joie Stadium": "Joie",
    "Co-op Live": "Co-op",
    "National Cycling Centre": "NCC",
}

COOP_LIVE_URL = "https://www.cooplive.com/events"
NCC_URL = "https://www.nationalcyclingcentre.com/events"

LONDON = ZoneInfo("Europe/London")
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
    ),
    "Accept-Language": "en-GB,en;q=0.9",
}

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun",
     "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}
MONTH_RE = (r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|"
            r"July?|Aug(?:ust)?|Sept?(?:ember)?|Oct(?:ober)?|Nov(?:ember)?|"
            r"Dec(?:ember)?)")
ORD = r"(?:st|nd|rd|th)?"


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------
def make_session():
    s = requests.Session()
    s.headers.update(HEADERS)
    retry = Retry(total=3, backoff_factor=2,
                  status_forcelist=(429, 500, 502, 503, 504))
    s.mount("https://", HTTPAdapter(max_retries=retry))
    s.mount("http://", HTTPAdapter(max_retries=retry))
    return s


def fetch(session, url):
    url = re.sub(r"^webcal://", "https://", url)
    r = session.get(url, timeout=30)
    r.raise_for_status()
    r.encoding = r.encoding or "utf-8"
    return r.text


# --------------------------------------------------------------------------
# Minimal iCalendar reading
# --------------------------------------------------------------------------
def ics_unescape(v):
    return (v.replace("\\n", "\n").replace("\\N", "\n").replace("\\,", ",")
             .replace("\\;", ";").replace("\\\\", "\\"))


def parse_ics_datetime(value, params):
    value = value.strip()
    if params.get("VALUE", "").upper() == "DATE" or re.fullmatch(r"\d{8}", value):
        return datetime.strptime(value[:8], "%Y%m%d").date()
    if value.endswith("Z"):
        return datetime.strptime(value[:15], "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc)
    dt = datetime.strptime(value[:15], "%Y%m%dT%H%M%S")
    tzid = params.get("TZID", "").strip('"')
    try:
        tz = ZoneInfo(tzid) if tzid else LONDON
    except Exception:
        tz = LONDON  # e.g. Windows names like "GMT Standard Time"
    return dt.replace(tzinfo=tz)


def parse_ics(text):
    """Returns a list of dicts: {PROPNAME: (value, params)} for each VEVENT."""
    text = re.sub(r"\r?\n[ \t]", "", text)  # unfold continuation lines
    events, current, depth = [], None, 0
    for line in text.splitlines():
        upper = line.strip().upper()
        if upper == "BEGIN:VEVENT":
            current, depth = {}, 0
        elif upper == "END:VEVENT" and current is not None:
            events.append(current)
            current = None
        elif current is not None:
            if upper.startswith("BEGIN:"):
                depth += 1          # skip VALARM etc.
            elif upper.startswith("END:"):
                depth -= 1
            elif depth == 0 and ":" in line:
                left, value = line.split(":", 1)
                name, *raw = left.split(";")
                params = {}
                for p in raw:
                    if "=" in p:
                        k, v = p.split("=", 1)
                        params[k.upper()] = v
                current.setdefault(name.upper(), (value, params))
    return events


# --------------------------------------------------------------------------
# Minimal iCalendar writing
# --------------------------------------------------------------------------
def ics_escape(v):
    return (str(v).replace("\\", "\\\\").replace(";", "\\;")
                  .replace(",", "\\,").replace("\r\n", "\\n").replace("\n", "\\n"))


def fold(line):
    """Split lines longer than 75 bytes, as the iCalendar standard requires."""
    out, cur = [], b""
    for ch in line:
        b = ch.encode("utf-8")
        if len(cur) + len(b) > (75 if not out else 74):
            out.append(cur.decode("utf-8"))
            cur = b""
        cur += b
    out.append(cur.decode("utf-8"))
    return "\r\n ".join(out)


def fmt_dt(prop, value):
    if isinstance(value, datetime):
        return f"{prop}:{value.astimezone(timezone.utc):%Y%m%dT%H%M%SZ}"
    return f"{prop};VALUE=DATE:{value:%Y%m%d}"


def write_ics(events, path):
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//eastlands-events//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{ics_escape(CALENDAR_NAME)}",
        "X-WR-TIMEZONE:Europe/London",
        "REFRESH-INTERVAL;VALUE=DURATION:PT6H",
        "X-PUBLISHED-TTL:PT6H",
    ]
    for e in sorted(events, key=sort_key):
        lines += [
            "BEGIN:VEVENT",
            f"UID:{e['uid']}",
            f"DTSTAMP:{stamp}",
            fmt_dt("DTSTART", e["start"]),
            fmt_dt("DTEND", e["end"]),
            f"SUMMARY:{ics_escape(e['summary'])}",
        ]
        if e.get("location"):
            lines.append(f"LOCATION:{ics_escape(e['location'])}")
        if e.get("description"):
            lines.append(f"DESCRIPTION:{ics_escape(e['description'])}")
        if e.get("url"):
            lines.append(f"URL:{e['url']}")
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write("\r\n".join(fold(l) for l in lines) + "\r\n")


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
def sort_key(e):
    s = e["start"]
    return s.astimezone(timezone.utc) if isinstance(s, datetime) else \
        datetime(s.year, s.month, s.day, tzinfo=LONDON).astimezone(timezone.utc)


def end_as_date(e):
    end = e["end"]
    return end.astimezone(LONDON).date() if isinstance(end, datetime) else end


def make_uid(*parts):
    return hashlib.sha1("|".join(map(str, parts)).encode()).hexdigest()[:20] + "@eastlands-events"


def month_num(name):
    return MONTHS[name[:3].lower()]


TIME_RE = re.compile(r"(?<![£$\d.:])\b(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm)?\b(?![.:]\d)", re.I)


def find_times(text):
    """All clock times in text: '13.00', '19:30', '7.30pm', '7pm' -> [(h, m), ...]
    Bare numbers like '19' are ignored, as are prices like '£10.00'."""
    out = []
    text = re.sub(r"\b(?:12\s*)?(?:noon|midday)\b", "12:00", text, flags=re.I)
    for m in TIME_RE.finditer(text):
        hour, minute, ampm = m.group(1), m.group(2), m.group(3)
        if minute is None and ampm is None:
            continue
        hour, minute = int(hour), int(minute or 0)
        if ampm:
            if hour > 12:
                continue
            hour = hour % 12 + (12 if ampm.lower() == "pm" else 0)
        if hour <= 23 and minute <= 59:
            out.append((hour, minute))
    return out


def at(d, hm):
    return datetime(d.year, d.month, d.day, hm[0], hm[1], tzinfo=LONDON)


def all_day(start_d, end_d=None):
    """All-day event; DTEND is exclusive, so add a day."""
    return start_d, (end_d or start_d) + timedelta(days=1)


# --------------------------------------------------------------------------
# Football (FotMob feeds)
# --------------------------------------------------------------------------
CITY_RE = re.compile(r"\bman(?:chester)?\.?\s+city\b", re.I)
SEPARATOR_RE = re.compile(r"\s+(?:vs?\.?|-|–|—)\s+", re.I)
OTHER_GROUND_RE = re.compile(
    r"stadium|park|arena|ground|road|lane|field|wembley|stadion|estadio|stade", re.I)


def city_listed_first(summary):
    """'Manchester City - Arsenal' -> True, 'Arsenal - Manchester City' -> False."""
    clean = re.sub(r"^[^\w]+", "", summary)            # drop leading emoji etc.
    parts = SEPARATOR_RE.split(clean, maxsplit=1)
    if len(parts) < 2:
        return None
    return bool(CITY_RE.search(parts[0]))


def home_venue(summary, location, default_venue):
    """Returns the venue name if this is a home game at our venues, else None."""
    loc = (location or "").lower()
    for key, venue in HOME_VENUES.items():
        if key in loc:
            return venue
    if loc.strip() and OTHER_GROUND_RE.search(loc):
        return None                                    # named some other ground
    return default_venue if city_listed_first(summary) else None


def football_events(session):
    events = []
    for label, url, default_venue in FOOTBALL_FEEDS:
        try:
            raw = parse_ics(fetch(session, url))
        except Exception as ex:
            print(f"  ! {label}: could not load feed ({ex})")
            continue

        kept = 0
        for ev in raw:
            summary = ics_unescape(ev.get("SUMMARY", ("", {}))[0]).strip()
            location = ics_unescape(ev.get("LOCATION", ("", {}))[0]).strip()
            if "DTSTART" not in ev:
                continue
            venue = home_venue(summary, location, default_venue)
            if not venue:
                continue

            start = parse_ics_datetime(*ev["DTSTART"])
            if "DTEND" in ev:
                end = parse_ics_datetime(*ev["DTEND"])
            elif isinstance(start, datetime):
                end = start + timedelta(hours=2)
            else:
                end = start + timedelta(days=1)

            desc = ics_unescape(ev.get("DESCRIPTION", ("", {}))[0]).strip()
            uid = ev.get("UID", ("", {}))[0] or make_uid(label, summary, start)
            events.append({
                "uid": f"{label.replace(' ', '-').lower()}-{uid}",
                "summary": f"[{SHORT_LABELS.get(venue, venue)}] {summary}",
                "start": start,
                "end": end,
                "location": location or f"{venue}, Manchester",
                "description": (f"{label}\n{desc}").strip(),
            })
            kept += 1

        print(f"  {label}: {len(raw)} fixtures in feed, {kept} home games kept")
        if raw and kept == 0:
            print("    Nothing matched as a home game. First few entries, for checking:")
            for ev in raw[:5]:
                print(f"      SUMMARY={ev.get('SUMMARY', ('',))[0]!r}  "
                      f"LOCATION={ev.get('LOCATION', ('',))[0]!r}")
    return events


# --------------------------------------------------------------------------
# Co-op Live
# --------------------------------------------------------------------------
def parse_coop_date(text):
    """Fallback, from the listing page only:
    'Sat 30 Jan 2027 18:00' / 'Fri 29 Jan 2027 - Sun 31 Jan 2027' /
    'Fri 11 Dec 2026 Multiple times'  ->  (start, end, timed?)"""
    dates = re.findall(rf"(\d{{1,2}}){ORD}\s+({MONTH_RE})\.?,?\s+(\d{{4}})", text, re.I)
    if not dates:
        return None
    d0 = date(int(dates[0][2]), month_num(dates[0][1]), int(dates[0][0]))
    if len(dates) > 1:
        d1 = date(int(dates[1][2]), month_num(dates[1][1]), int(dates[1][0]))
        return (*all_day(d0, max(d0, d1)), False)
    times = find_times(text)
    if times:
        start = at(d0, times[0])
        return start, start + timedelta(hours=DEFAULT_EVENT_HOURS), True
    return (*all_day(d0), False)


def coop_show_times(session, link):
    """Reads an event page's structured data. Returns {date: info} with the
    earliest show start and earliest door time for each performance date."""
    soup = BeautifulSoup(fetch(session, link), "html.parser")
    shows = {}
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "")
        except ValueError:
            continue
        for item in (data if isinstance(data, list) else [data]):
            if not isinstance(item, dict) or item.get("@type") != "Event":
                continue
            try:
                start = datetime.fromisoformat(item["startDate"]).astimezone(LONDON)
            except (KeyError, ValueError, TypeError):
                continue
            doors = None
            if item.get("doorTime"):
                try:
                    doors = datetime.fromisoformat(item["doorTime"]).astimezone(LONDON)
                except ValueError:
                    pass
            status = str(item.get("eventStatus", "")).rsplit("/", 1)[-1]
            day = shows.setdefault(start.date(), {"start": start, "doors": doors, "status": status})
            day["start"] = min(day["start"], start)
            if doors and (day["doors"] is None or doors < day["doors"]):
                day["doors"] = doors
    return shows


STATUS_LABELS = {"EventCancelled": "CANCELLED: ", "EventPostponed": "POSTPONED: ",
                 "EventRescheduled": "RESCHEDULED: "}


def coop_live_events(session):
    # 1. Collect every event from the listing pages
    listings, url, seen = [], COOP_LIVE_URL, set()
    for _ in range(MAX_PAGES):
        if url in seen:
            break
        seen.add(url)
        soup = BeautifulSoup(fetch(session, url), "html.parser")
        cards = soup.select("li.eventCard")
        if not cards and not listings:
            print("  ! Co-op Live: no event cards found - the page layout may have changed")
        for card in cards:
            title_el = card.select_one("h3.title")
            date_el = card.select_one(".top-date") or card.select_one(".datetime")
            if not title_el or not date_el:
                continue
            sub_el = card.select_one(".subtitle")
            link_el = card.select_one("a.desc[href]") or card.select_one("a[href*='/events/']")
            listings.append({
                "title": title_el.get_text(" ", strip=True),
                "subtitle": sub_el.get_text(" ", strip=True) if sub_el else "",
                "link": urljoin(COOP_LIVE_URL, link_el["href"]) if link_el else COOP_LIVE_URL,
                "date_text": date_el.get_text(" ", strip=True),
            })
        nxt = soup.select_one("a.next[href], a[rel='next'][href]")
        if not nxt:
            break
        url = urljoin(url, nxt["href"])

    # 2. Visit each event page for exact times; fall back to the listing date
    events, timed_count = [], 0
    label = SHORT_LABELS["Co-op Live"]
    for item in listings:
        shows = {}
        if FETCH_EVENT_PAGES and item["link"] != COOP_LIVE_URL:
            try:
                shows = coop_show_times(session, item["link"])
            except Exception as ex:
                print(f"    could not read {item['link']} ({ex}) - using listing date")
            time.sleep(PAGE_DELAY)

        if shows:
            for day, info in sorted(shows.items()):
                start = info["doors"] if (COOP_START_AT_DOORS and info["doors"]) else info["start"]
                lines = [item["subtitle"]]
                if info["doors"]:
                    lines.append(f"Doors: {info['doors']:%H:%M}")
                lines.append(f"Show: {info['start']:%H:%M}")
                lines.append(item["link"])
                events.append({
                    "uid": make_uid("coop", item["link"], day),
                    "summary": f"[{label}] {STATUS_LABELS.get(info['status'], '')}{item['title']}",
                    "start": start,
                    "end": info["start"] + timedelta(hours=DEFAULT_EVENT_HOURS),
                    "location": "Co-op Live, Etihad Campus, Manchester",
                    "description": "\n".join(l for l in lines if l),
                    "url": item["link"],
                })
                timed_count += 1
            continue

        parsed = parse_coop_date(item["date_text"])
        if not parsed:
            print(f"    skipped (no date understood): {item['title']} | {item['date_text']}")
            continue
        start, end, timed = parsed
        note = "" if timed else f"\nTimes: {item['date_text']}"
        events.append({
            "uid": make_uid("coop", item["link"], start),
            "summary": f"[{label}] {item['title']}",
            "start": start,
            "end": end,
            "location": "Co-op Live, Etihad Campus, Manchester",
            "description": f"{item['subtitle']}{note}\n{item['link']}".strip(),
            "url": item["link"],
        })
        timed_count += timed
    print(f"  Co-op Live: {len(events)} events ({timed_count} with start times)")
    return events


# --------------------------------------------------------------------------
# National Cycling Centre
# --------------------------------------------------------------------------
def parse_text_dates(text):
    """Finds the first date or date range in free text, e.g.
    'Saturday 19th and Sunday 20th December 2026', '3 - 5 April 2027',
    '30 December - 2 January 2027', 'Sunday 7th March 2027'."""
    day = rf"(\d{{1,2}}){ORD}"
    joiner = r"\s*(?:and|&|-|–|—|to|until)\s*(?:[A-Za-z]+day,?\s+)?"
    # 30 December - 2 January 2027
    m = re.search(rf"{day}\s+({MONTH_RE})(?:\s+(\d{{4}}))?{joiner}{day}\s+({MONTH_RE})\s+(\d{{4}})", text, re.I)
    if m:
        end = date(int(m.group(6)), month_num(m.group(5)), int(m.group(4)))
        y0 = int(m.group(3)) if m.group(3) else end.year - (month_num(m.group(2)) > end.month)
        return all_day(date(y0, month_num(m.group(2)), int(m.group(1))), end)
    # 19th and Sunday 20th December 2026
    m = re.search(rf"{day}{joiner}{day}\s+({MONTH_RE})\s+(\d{{4}})", text, re.I)
    if m:
        y, mo = int(m.group(4)), month_num(m.group(3))
        return all_day(date(y, mo, int(m.group(1))), date(y, mo, int(m.group(2))))
    # 7th March 2027
    m = re.search(rf"{day}\s+({MONTH_RE})\s+(\d{{4}})", text, re.I)
    if m:
        return all_day(date(int(m.group(3)), month_num(m.group(2)), int(m.group(1))))
    return None


WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
MONTH_ABBR = ["", "jan", "feb", "mar", "apr", "may", "jun",
              "jul", "aug", "sep", "oct", "nov", "dec"]


def day_times(text, days):
    """For each date in `days`, finds times written near a mention of that date,
    e.g. 'Day 1 - Saturday 19th December ... 13.00 - 17.00 and 18.00 - 21.45'.
    Returns {date: (first_time, last_time)} for the days where times were found."""
    mentions = []
    for d in days:
        pats = [rf"\b{d.day}{ORD}\s+(?:of\s+)?{MONTH_ABBR[d.month]}[a-z]*\b"]
        if len(days) <= 7:
            pats.append(rf"\b{WEEKDAYS[d.weekday()]}\b")
        for p in pats:
            mentions += [(m.start(), d) for m in re.finditer(p, text, re.I)]
    mentions.sort(key=lambda x: x[0])

    found = {}
    for i, (pos, d) in enumerate(mentions):
        stop = mentions[i + 1][0] if i + 1 < len(mentions) else len(text)
        stop = min(stop, pos + 400)
        found.setdefault(d, []).extend(find_times(text[pos:stop]))
    return {d: (min(t), max(t)) for d, t in found.items() if t}


def ncc_event_text(session, link, fallback):
    """The full description from an event's own page, or the listing text."""
    if not FETCH_EVENT_PAGES or link == NCC_URL:
        return fallback
    try:
        soup = BeautifulSoup(fetch(session, link), "html.parser")
        time.sleep(PAGE_DELAY)
        body = soup.select_one(".news-article") or soup.select_one("main")
        if body:
            return body.get_text(" ", strip=True)
    except Exception as ex:
        print(f"    could not read {link} ({ex}) - using listing text")
    return fallback


def ncc_events(session):
    soup = BeautifulSoup(fetch(session, NCC_URL), "html.parser")
    blocks = soup.select(".news-single") or soup.select("main article")
    if not blocks:
        print("  ! National Cycling Centre: no events found - the page layout may have changed")
    events, timed_count = [], 0
    label = SHORT_LABELS["National Cycling Centre"]
    for block in blocks:
        title_el = block.find(["h2", "h3", "h4"])
        if not title_el:
            continue
        title = title_el.get_text(" ", strip=True)
        body = block.get_text(" ", strip=True)
        parsed = parse_text_dates(title) or parse_text_dates(body)
        if not parsed:
            print(f"    skipped (no date found): {title}")
            continue
        first_day, end_excl = parsed
        link_el = block.find("a", string=re.compile("find out more", re.I)) or block.find("a", href=True)
        link = urljoin(NCC_URL, link_el["href"]) if link_el else NCC_URL
        book_el = block.find("a", string=re.compile(r"^\s*book", re.I))
        # Tidy the title: drop a trailing " - Saturday 19th ... 2026"
        short = re.sub(rf"\s*[-–|:]\s*(?:[A-Za-z]+day\s+)?\d{{1,2}}{ORD}\b.*$", "", title).strip() or title
        desc = title + "\n" + link + (f"\nTickets: {book_el['href']}" if book_el else "")
        base = {"summary": f"[{label}] {short}", "url": link, "description": desc,
                "location": "National Cycling Centre, Stuart Street, Manchester"}

        days = [first_day + timedelta(days=i) for i in range((end_excl - first_day).days)]
        if len(days) > 14:   # long-running thing: one all-day bar, no times
            events.append({**base, "uid": make_uid("ncc", link, first_day),
                           "start": first_day, "end": end_excl})
            continue

        text = ncc_event_text(session, link, body)
        per_day = day_times(text, days)
        if not per_day:
            general = find_times(text)
            if general:
                per_day = {d: (min(general), max(general)) for d in days}

        for d in days:
            uid = make_uid("ncc", link, d)
            if d in per_day:
                t0, t1 = per_day[d]
                start = at(d, t0)
                end = at(d, t1) if t1 > t0 else start + timedelta(hours=DEFAULT_EVENT_HOURS)
                events.append({**base, "uid": uid, "start": start, "end": end})
                timed_count += 1
            else:
                events.append({**base, "uid": uid, "start": d, "end": d + timedelta(days=1)})
    print(f"  National Cycling Centre: {len(events)} event days ({timed_count} with times)")
    return events


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------
def main():
    session = make_session()
    all_events = []
    for name, func in [("Football", football_events),
                       ("Co-op Live", coop_live_events),
                       ("National Cycling Centre", ncc_events)]:
        print(f"{name}:")
        try:
            all_events += func(session)
        except Exception as ex:
            print(f"  ! {name} failed: {ex}")

    cutoff = date.today() - timedelta(days=KEEP_PAST_DAYS)
    unique = {}
    for e in all_events:
        if end_as_date(e) >= cutoff:
            unique[e["uid"]] = e
    events = list(unique.values())

    if not events:
        print("No events found at all - leaving the existing calendar file unchanged.")
        sys.exit(1)

    write_ics(events, OUTPUT_FILE)
    print(f"\nWrote {len(events)} events to {OUTPUT_FILE}")


if __name__ == "__main__":
    main()
