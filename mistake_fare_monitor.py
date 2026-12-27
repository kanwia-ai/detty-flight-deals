"""
Detty Flight Deals - Mistake Fare Monitor
Monitors deal sites (RSS + secretflying scrape) for Africa mistake fares:
explicitly-labeled error fares, or unlabeled fares at or below 35% of a
researched normal for the destination.
Runs hourly - lightweight feed checking.
"""

import json
import os
import re
import smtplib
import time
import feedparser
import requests
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from datetime import datetime
from html import unescape
from pathlib import Path

# Import Google Sheets subscriber functions from mvp0_sender
try:
    from mvp0_sender import get_subscribers, send_to_subscriber
    HAS_GSHEET_SUPPORT = True
except ImportError:
    HAS_GSHEET_SUPPORT = False

# ============================================================
# CONFIGURATION
# ============================================================

SMTP_EMAIL = os.environ.get("SMTP_EMAIL")
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD")
NOTIFY_EMAIL = os.environ.get("NOTIFY_EMAIL", SMTP_EMAIL)

# Persistent state for deduplication
SEEN_DEALS_FILE = Path(__file__).parent / "seen_mistake_fares.json"
DEAL_EXPIRY_HOURS = 72  # 3 days - mistake fares are time-sensitive

# Email test mode: only send to NOTIFY_EMAIL until this date
# Set to None to send to all subscribers
# 2026-07 revival warm-up: full list opens after this date.
TEST_EMAIL_ONLY_UNTIL = "2026-07-08"

# Destinations with thresholds - synced with deal_finder.py research
# Format: code -> (name, normal_price, good, great, wow)
DESTINATIONS = {
    "LOS": ("Lagos", 1200, 900, 700, 700),
    "ABV": ("Abuja", 1200, 900, 700, 700),
    "ACC": ("Accra", 1100, 850, 650, 650),
    "DSS": ("Dakar", 1000, 750, 550, 550),
    "FNA": ("Freetown", 1100, 900, 700, 700),
    "ABJ": ("Abidjan", 1300, 1000, 800, 800),
    "LFW": ("Lomé", 1300, 1000, 750, 750),
    "COO": ("Cotonou", 1200, 900, 700, 700),
    "DLA": ("Douala", 1000, 800, 600, 600),
    "NSI": ("Yaoundé", 1000, 800, 600, 600),
    "FIH": ("Kinshasa", 1500, 1100, 850, 850),
}

# What a round trip normally costs from the US East Coast, synced with
# deal_finder.py's researched table, keyed by city, IATA code and country.
# An unlabeled fare is judged against THIS and nothing else: a destination
# missing here gets no unlabeled mistake-fare call. 2026-12: all 29 OMO
# alerts sent Aug–Dec were judged against a $1200 default guess, because
# none of their destinations were in the old 11-city table. None was a
# mistake fare.
NORMAL_PRICES = {
    # West Africa
    "lagos": 1200, "los": 1200, "nigeria": 1200,
    "abuja": 1200, "abv": 1200,
    "port harcourt": 1300, "phc": 1300,
    "accra": 1100, "acc": 1100, "ghana": 1100,
    "dakar": 1000, "dss": 1000, "senegal": 1000,
    "freetown": 1100, "fna": 1100, "sierra leone": 1100,
    "abidjan": 1300, "abj": 1300, "ivory coast": 1300, "cote d'ivoire": 1300,
    "lome": 1300, "lomé": 1300, "lfw": 1300, "togo": 1300,
    "cotonou": 1200, "coo": 1200, "benin": 1200,
    "banjul": 1100, "bjl": 1100, "gambia": 1100,
    "conakry": 1200, "cky": 1200, "guinea": 1200,
    "monrovia": 1200, "rob": 1200, "liberia": 1200,
    "ouagadougou": 1300, "oua": 1300, "burkina faso": 1300,
    "niamey": 1300, "nim": 1300, "niger": 1300,
    "bamako": 1200, "bko": 1200, "mali": 1200,
    # Central Africa
    "douala": 1000, "dla": 1000, "yaounde": 1000, "yaoundé": 1000, "nsi": 1000, "cameroon": 1000,
    "kinshasa": 1500, "fih": 1500, "drc": 1500, "congo": 1500,
    "libreville": 1400, "lbv": 1400, "gabon": 1400,
    "brazzaville": 1400, "bzv": 1400,
    "n'djamena": 1400, "ndj": 1400, "chad": 1400,
    # East Africa
    "addis ababa": 1100, "add": 1100, "ethiopia": 1100,
    "nairobi": 1200, "nbo": 1200, "kenya": 1200,
    "kigali": 1200, "kgl": 1200, "rwanda": 1200,
    "entebbe": 1200, "kampala": 1200, "ebb": 1200, "uganda": 1200,
    "dar es salaam": 1200, "dar": 1200, "tanzania": 1200,
    "zanzibar": 1250, "znz": 1250,
    "asmara": 1300, "asm": 1300, "eritrea": 1300,
    "mogadishu": 1400, "mgq": 1400, "somalia": 1400,
    # Southern Africa + Indian Ocean
    "johannesburg": 1300, "joburg": 1300, "jnb": 1300, "south africa": 1300,
    "cape town": 1300, "cpt": 1300,
    "durban": 1300, "dbn": 1300,
    "harare": 1300, "hre": 1300, "zimbabwe": 1300,
    "lusaka": 1300, "lun": 1300, "zambia": 1300,
    "lilongwe": 1350, "llw": 1350, "malawi": 1350,
    "maputo": 1350, "mpm": 1350, "mozambique": 1350,
    "gaborone": 1400, "gbe": 1400, "botswana": 1400,
    "windhoek": 1400, "wdh": 1400, "namibia": 1400,
    "antananarivo": 1500, "tnr": 1500, "madagascar": 1500,
    "mauritius": 1400, "mru": 1400,
    "seychelles": 1400, "sez": 1400,
    # North Africa
    "cairo": 900, "cai": 900, "egypt": 900,
    "casablanca": 850, "cmn": 850, "marrakech": 850, "marrakesh": 850, "rak": 850,
    "tangier": 850, "morocco": 850,
    "tunis": 950, "tun": 950, "tunisia": 950,
    "algiers": 900, "alg": 900, "algeria": 900,
}

# RSS feeds with source names.
# 2026-08-13 audit: secretflying killed RSS (every /feed/ URL serves the site
# HTML — scraped directly instead, see scrape_secretflying()); the
# thepointsguy deals subdomain no longer resolves. Both had been silently
# contributing nothing.
RSS_FEEDS = [
    ("https://www.theflightdeal.com/feed/", "theflightdeal"),
    ("https://www.fly4free.com/feed/", "fly4free"),
    # Dedicated error-fare category — empty most days, high-signal when live
    ("https://www.fly4free.com/flights/error-fares/feed/", "fly4free-error"),
    ("https://www.travelpirates.com/feed", "travelpirates"),
    # Wide nets for sources with no usable RSS of their own. Both verified
    # live 2026-08-13; reddit may throttle cloud IPs — the per-feed
    # try/except treats that as a skipped source, not a failure.
    ("https://news.google.com/rss/search?q=%22error+fare%22+OR+%22mistake+fare%22",
     "googlenews"),
    ("https://www.reddit.com/r/flightdeals/new/.rss", "reddit-flightdeals"),
]

SECRETFLYING_ERROR_PAGE = "https://www.secretflying.com/errorfares/"

REQUEST_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; DettyFlightDeals/1.0)"}

# Africa matching. The old flat keyword list was substring-matched, which
# meant "Standard Economy" hit "dar" and "additional" hit "add" — every
# theflightdeal US-domestic post passed the Africa filter and then died
# downstream. Names match word-bounded case-insensitive; IATA codes match
# word-bounded CASE-SENSITIVE ("ADD" the airport, not "add a bag";
# "LOS" the airport, not "Los Angeles").
AFRICA_NAMES = [
    # Our tracked cities (accented + plain)
    *[info[0].lower() for info in DESTINATIONS.values()],
    *[info[0].lower().replace("é", "e") for info in DESTINATIONS.values()],

    # West Africa
    "nigeria", "port harcourt", "ghana", "senegal", "sierra leone",
    "ivory coast", "cote d'ivoire", "togo", "benin", "cameroon",
    "gambia", "banjul", "guinea", "conakry", "liberia", "monrovia",
    "mali", "bamako", "mauritania", "niger", "niamey",
    "burkina faso", "ouagadougou",

    # Central Africa
    "congo", "brazzaville", "drc", "gabon", "libreville",
    "equatorial guinea", "chad", "central african republic", "sao tome",

    # East Africa
    "kenya", "nairobi", "tanzania", "dar es salaam", "zanzibar",
    "uganda", "kampala", "entebbe", "rwanda", "kigali",
    "ethiopia", "addis ababa", "djibouti", "somalia", "mogadishu",
    "eritrea", "asmara",

    # Southern Africa
    "south africa", "johannesburg", "joburg", "cape town", "durban",
    "zimbabwe", "harare", "zambia", "lusaka", "botswana", "gaborone",
    "namibia", "windhoek", "mozambique", "maputo", "malawi", "lilongwe",
    "mauritius", "seychelles", "madagascar", "antananarivo",

    # North Africa
    "morocco", "casablanca", "marrakech", "egypt", "cairo",
    "tunisia", "tunis", "algeria", "algiers",

    # General
    "africa", "sub-saharan",
]

AFRICA_CODES = [
    *DESTINATIONS.keys(),
    "NBO", "EBB", "KGL", "ADD", "JNB", "CPT", "DBN", "HRE", "CMN", "RAK",
    "CAI", "DKR", "ZNZ", "DAR", "MRU", "SEZ", "TNR", "LUN", "GBE", "WDH",
]


def _word_re(words, flags=0):
    """Word-bounded alternation, longest-first so 'dar es salaam' wins
    over any shorter overlapping token."""
    longest_first = sorted(words, key=len, reverse=True)
    return re.compile(
        r"\b(?:" + "|".join(re.escape(w) for w in longest_first) + r")\b", flags)


AFRICA_NAME_RE = _word_re(AFRICA_NAMES, re.IGNORECASE)
AFRICA_CODE_RE = _word_re(AFRICA_CODES)

# Some Africa names collide with well-known non-African destinations that
# deal sites cover constantly. If the disqualifying context appears anywhere
# in the text, that name doesn't count as an Africa mention. 2026-08-14:
# Delta "New York – Liberia, Costa Rica" (LIR, Guanacaste) alerted as a
# $331 mistake fare to Liberia the country.
NAMESAKE_DISQUALIFIERS = {
    "liberia": [re.compile(r"\bcosta rica\b|\bguanacaste\b", re.IGNORECASE),
                re.compile(r"\bLIR\b")],
    "guinea": [re.compile(r"\bpapua\b|\bnew guinea\b", re.IGNORECASE),
               re.compile(r"\bPOM\b")],
}


def _is_namesake(word: str, text: str) -> bool:
    return any(p.search(text)
               for p in NAMESAKE_DISQUALIFIERS.get(word.lower(), ()))


def mentions_africa(text: str) -> bool:
    return any(not _is_namesake(m.group(0), text)
               for m in AFRICA_NAME_RE.finditer(text)) \
        or bool(AFRICA_CODE_RE.search(text))


# Origins: same split — city names case-insensitive, codes case-sensitive
# (the old substring check made "afford" match ORD).
US_ORIGIN_CODES = [
    "JFK", "EWR", "LGA", "IAD", "DCA", "BWI", "ATL", "DFW", "IAH",
    "ORD", "MDW", "LAX", "SFO", "OAK", "SJC", "BOS", "MIA", "FLL",
    "DEN", "SEA", "PHL", "PHX", "MSP", "DTW", "CLT", "LAS",
]
US_ORIGIN_NAMES = [
    "new york", "newark", "washington", "atlanta", "dallas", "houston",
    "chicago", "los angeles", "san francisco", "boston", "miami",
    "denver", "seattle", "philadelphia", "phoenix", "minneapolis",
    "detroit", "charlotte", "las vegas",
    # "US nationwide" phrasings — secretflying/fly4free use these constantly
    "nationwide", "the us", "u.s.", "usa", "united states", "us cities",
]
# US departures only. 2026-10-16: European origins used to count as valid
# too, and that week every OMO alert was a Europe departure off fly4free
# ("Madrid to South Africa €477", "Kenya from European cities €372") —
# ordinary European sale fares that only looked mistake-grade against the
# US-origin normals above, and no use to a US-based list.
ORIGIN_NAME_RE = _word_re(US_ORIGIN_NAMES, re.IGNORECASE)
ORIGIN_CODE_RE = _word_re(US_ORIGIN_CODES)


# ============================================================
# PERSISTENT DEDUPLICATION
# ============================================================

def load_seen_deals() -> dict:
    """Load seen deals from JSON file."""
    if not SEEN_DEALS_FILE.exists():
        return {}
    try:
        with open(SEEN_DEALS_FILE) as f:
            return json.load(f)
    except (json.JSONDecodeError, IOError):
        return {}


def save_seen_deals(seen: dict):
    """Save seen deals to JSON file."""
    with open(SEEN_DEALS_FILE, 'w') as f:
        json.dump(seen, f, indent=2)


def is_deal_seen(url: str, seen: dict) -> bool:
    """Check if deal was seen in past 72 hours."""
    if url not in seen:
        return False
    try:
        last_seen = datetime.fromisoformat(seen[url]["last_seen"])
        return (datetime.now() - last_seen).total_seconds() < DEAL_EXPIRY_HOURS * 3600
    except (KeyError, ValueError):
        return False


# ============================================================
# ORIGIN FILTERING
# ============================================================

def extract_origin(text: str) -> str | None:
    """Extract US origin city/airport from deal text (word-bounded; codes
    must be uppercase in the source text)."""
    match = ORIGIN_NAME_RE.search(text)
    if match:
        return match.group(0)
    match = ORIGIN_CODE_RE.search(text)
    if match:
        return match.group(0)
    return None


def is_valid_origin(text: str) -> bool:
    """Check if deal originates from the US."""
    return extract_origin(text) is not None


# Packages, hotels and cruises are not fares. 2026-11/12: a travelpirates
# "7 nights in Cairo, $1,699 per person — approximately $243 per person,
# per night, airfare from several US cities" package alerted twice as a
# $243 Egypt mistake fare: the lowest dollar figure in a package post is a
# per-night or hotel price, never the flight.
PACKAGE_URL_RE = re.compile(
    r"/(packages?|hotels?|cruises?|vacations?|tours?|holidays?)/", re.IGNORECASE)
# Wording that only a package uses. Bare "hotel" / "resort" are not in the
# list: fly4free flight blurbs say "treat yourself to luxury resorts".
PACKAGE_TEXT_RE = re.compile(
    r"\b\d+[- ]nights?\b|\bnights? (?:stay|accommodation)|\bper night\b|/(?:double|night)\b"
    r"|\bp\.p\.|\bpackages?\b|\ball[- ]inclusive\b|\bcruises?\b"
    r"|\bincludes? (?:round[- ]?trip )?airfare\b"
    r"|\bflights? (?:\+|and|&|plus) (?:hotel|stay|accommodation)"
    r"|\bhotel (?:stay|\+)|\bresort stay\b", re.IGNORECASE)


def is_package(text: str, link: str = "") -> bool:
    """True for package / hotel / cruise posts, by URL section or wording."""
    return bool(PACKAGE_URL_RE.search(link or "")) or bool(PACKAGE_TEXT_RE.search(text))


# ============================================================
# PARSING
# ============================================================

def extract_price(text: str) -> int | None:
    """Extract the lowest USD price in the text.

    Handles $520, $1,234, USD 499, 499 USD. The old regexes required either
    4 digits or a trailing "USD", so a "$520 roundtrip" Lagos error fare —
    the typical mistake-fare price shape — parsed as NO price and the deal
    was silently dropped.

    USD only, on purpose: a fare quoted solely in € or £ is sold out of
    Europe, so it's dropped here even if a US-looking token slipped past
    the origin check ("RED SEA" reads as Seattle's SEA). It also keeps a
    "$520 from New York, £300 from London" post from alerting at the
    London price."""
    amount = r"(\d{1,4}(?:,\d{3})?)"
    patterns = [
        rf"[$]\s?{amount}",
        rf"{amount}\s?[$]",
        rf"\bUSD\s?{amount}",
        rf"{amount}\s?USD\b",
    ]

    prices = []
    for pattern in patterns:
        for match in re.findall(pattern, text, re.IGNORECASE):
            usd = int(match.replace(",", ""))
            if 100 <= usd <= 5000:  # Realistic flight price range
                prices.append(usd)

    return min(prices) if prices else None


def extract_destination(text: str) -> str | None:
    """First Africa mention in the text — ANY of the continent keywords.
    The old version only recognized the 11 tracked West/Central cities, so
    a Johannesburg or Nairobi mistake fare — exactly what this monitor
    exists to catch — extracted no destination and was dropped."""
    for match in AFRICA_NAME_RE.finditer(text):
        if not _is_namesake(match.group(0), text):
            return match.group(0).replace("é", "e").title()
    match = AFRICA_CODE_RE.search(text)
    if match:
        return match.group(0)
    return None


def get_normal_price(destination: str) -> int | None:
    """Researched normal for a destination, or None when we have no number."""
    return NORMAL_PRICES.get(destination.lower().replace("é", "e")) \
        or NORMAL_PRICES.get(destination.lower())


# How far below normal an UNLABELED fare must be before it counts as a
# mistake fare. Calibrated on real ones — the [MISTAKE FARE] alerts Thrifty
# Traveler sent Kyra priced at 16% and 32% of the usual fare — with a
# margin. Good sales trade at 50–70% of normal and are deal_finder.py's WOW
# tier, which already scans these routes; at the old 45% every decent sale
# became an OMO. Labeled error fares pass regardless of price.
MISTAKE_DISCOUNT_RATIO = 0.35

EXPLICIT_MISTAKE_TERMS = (
    "mistake fare", "error fare", "pricing error", "glitch fare",
    "mistake-fare", "error-fare",
)


def classify_deal(price: int, destination: str, text: str) -> dict | None:
    """
    Mistake fares only; deal_finder.py owns routine deals. Two ways in:

      1. The source calls it a mistake / error / glitch fare. Any price.
      2. Unlabeled, but at or below 35% of a researched normal for the
         destination (NORMAL_PRICES). No baseline, no call: an unlabeled
         fare to a destination we have no number for is skipped however
         cheap it reads. Guessing a normal is how a $243-a-night Egypt
         package and a €477 Madrid sale were sent as "mistake fares".
    """
    text_lower = text.lower()
    is_explicit_mistake = any(term in text_lower for term in EXPLICIT_MISTAKE_TERMS)

    normal_price = get_normal_price(destination)
    if not is_explicit_mistake:
        if normal_price is None or price > round(normal_price * MISTAKE_DISCOUNT_RATIO):
            return None  # a sale at best — deal_finder.py's territory

    return {
        "tier": "mistake",
        "label": "OMO!",
        "action": "Drop everything. Book NOW.",
        "urgency": "critical",
        "normal_price": normal_price,  # None for a labeled fare to an unlisted destination
    }


# ============================================================
# RSS MONITORING
# ============================================================

def consider_entry(title: str, summary: str, link: str, source_name: str,
                   seen_deals: dict, deals: list):
    """Run one entry (from RSS or a scrape) through the alert funnel."""
    full_text = f"{title} {summary}"

    # Skip if already seen
    if is_deal_seen(link, seen_deals):
        return

    # Check if it's an Africa deal
    if not mentions_africa(full_text):
        return

    # Check if origin is in the US
    if not is_valid_origin(full_text):
        return

    # Flights only — a package's lowest price is never the fare
    if is_package(full_text, link):
        return

    # Extract price and destination
    price = extract_price(full_text)
    destination = extract_destination(full_text)

    if not price or not destination:
        return

    # Classify the deal
    classification = classify_deal(price, destination, full_text)
    if classification:
        deals.append({
            "destination": destination,
            "price": price,
            "title": title,
            "url": link,
            "source": source_name,
            "origin": extract_origin(full_text),
            "tier": classification["tier"],
            "label": classification["label"],
            "action": classification["action"],
            "urgency": classification["urgency"],
            "normal_price": classification["normal_price"],
        })
        # Mark as seen
        seen_deals[link] = {
            "last_seen": datetime.now().isoformat(),
            "destination": destination,
            "price": price,
            "tier": classification["tier"],
        }


def scrape_secretflying() -> list:
    """secretflying disabled RSS sometime before Aug 2026 (every /feed/ URL
    now serves the site's HTML), but it's still the single best error-fare
    source and its pages are server-rendered — scrape post links + titles
    off the error-fares category page instead."""
    resp = requests.get(SECRETFLYING_ERROR_PAGE, timeout=20, headers=REQUEST_HEADERS)
    entries, seen_links = [], set()
    for url, title in re.findall(
            r'<a[^>]+href="(https://www\.secretflying\.com/posts/[^"]+)"[^>]*>'
            r'([^<]{10,200})</a>', resp.text):
        if url not in seen_links:
            seen_links.add(url)
            entries.append({"title": unescape(title.strip()), "link": url})
    return entries


def check_rss_feeds(seen_deals: dict) -> list:
    """Check RSS feeds + the secretflying scrape for Africa deals from the US."""
    deals = []

    for feed_url, source_name in RSS_FEEDS:
        try:
            # Fetch ourselves with a hard timeout — feedparser's own fetching
            # has no socket timeout, and one stalled feed hung a run for over
            # an hour on Aug 6, clogging the workflow queue behind it.
            resp = requests.get(feed_url, timeout=20, headers=REQUEST_HEADERS)
            feed = feedparser.parse(resp.content)

            for entry in feed.entries[:20]:  # Check last 20 entries
                consider_entry(entry.get('title', ''), entry.get('summary', ''),
                               entry.get('link', ''), source_name,
                               seen_deals, deals)

        except Exception as e:
            print(f"Error checking {feed_url}: {e}")

    try:
        for entry in scrape_secretflying()[:20]:
            consider_entry(entry["title"], "", entry["link"], "secretflying",
                           seen_deals, deals)
    except Exception as e:
        print(f"Error scraping secretflying: {e}")

    return deals


# ============================================================
# EMAIL
# ============================================================

def send_via_smtp(subject: str, body: str) -> bool:
    """Send email via Gmail SMTP."""
    if not SMTP_EMAIL or not SMTP_PASSWORD:
        return False

    msg = MIMEMultipart()
    msg["From"] = SMTP_EMAIL
    msg["To"] = NOTIFY_EMAIL
    msg["Subject"] = subject
    msg.attach(MIMEText(body, "plain"))

    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
            server.login(SMTP_EMAIL, SMTP_PASSWORD)
            server.sendmail(SMTP_EMAIL, NOTIFY_EMAIL, msg.as_string())
        print(f"🚨 Mistake fare alert sent via SMTP to {NOTIFY_EMAIL}")
        return True
    except Exception as e:
        print(f"❌ SMTP failed: {e}")
        return False


def format_label_action(label: str, action: str) -> str:
    """Join label + action without doubling punctuation ("OMO!." bug)."""
    sep = "" if label.endswith(("!", ".", "?")) else "."
    return f"{label}{sep} {action}"


def build_deal_card_html(deal: dict) -> str:
    """Build HTML card for a single deal."""
    tier = deal.get("tier", "good")
    label = deal.get("label", "Deal")
    action = deal.get("action", "Book soon.")
    normal_price = deal.get("normal_price")
    normal_html = (f'<span style="font-size:14px;text-decoration:line-through;color:#909090;">${normal_price}</span>'
                   if normal_price else "")

    # Color coding by tier
    colors = {
        "mistake": {"bg": "#F3E8FF", "border": "#7C3AED", "badge_bg": "#7C3AED", "badge_text": "#FFF"},  # Purple
        "wow": {"bg": "#FEE2E2", "border": "#E31C25", "badge_bg": "#E31C25", "badge_text": "#FFF"},
        "great": {"bg": "#FFFDE7", "border": "#FCD116", "badge_bg": "#FCD116", "badge_text": "#000"},
        "good": {"bg": "#F0FDF4", "border": "#009639", "badge_bg": "#009639", "badge_text": "#FFF"},
    }
    c = colors.get(tier, colors["good"])

    title_truncated = deal['title'][:100] + "..." if len(deal['title']) > 100 else deal['title']

    return f'''
    <div style="background:{c['bg']};border:2px solid {c['border']};border-radius:12px;padding:20px;margin-bottom:16px;">
        <div style="margin-bottom:12px;">
            <span style="background:{c['badge_bg']};color:{c['badge_text']};padding:4px 12px;border-radius:50px;font-size:12px;font-weight:700;">{format_label_action(label, action)}</span>
        </div>
        <div style="font-size:24px;font-weight:800;color:#0D0D0D;margin-bottom:4px;">
            ${deal['price']} <span style="font-size:14px;font-weight:400;color:#525252;">to {deal['destination'].title()}</span>
            {normal_html}
        </div>
        <div style="font-size:14px;color:#525252;margin-bottom:8px;">
            From: {deal.get('origin', 'US').upper()} | Source: {deal['source']}
        </div>
        <div style="font-size:14px;color:#0D0D0D;margin-bottom:16px;">
            {title_truncated}
        </div>
        <a href="{deal['url']}" style="display:inline-block;background:{c['border']};color:#FFF;padding:12px 24px;border-radius:50px;text-decoration:none;font-weight:600;font-size:14px;">Book NOW →</a>
    </div>
    '''


def build_deals_html(deals: list) -> str:
    """Build HTML email for deal alerts."""
    # Sort by tier priority (mistake > wow > great > good)
    tier_priority = {"mistake": 0, "wow": 1, "great": 2, "good": 3}
    sorted_deals = sorted(deals, key=lambda d: (tier_priority.get(d.get("tier", "good"), 3), d["price"]))

    # Build cards
    deals_html = ""
    for deal in sorted_deals:
        deals_html += build_deal_card_html(deal)

    # Determine header style based on best deal
    best_tier = sorted_deals[0].get("tier", "good") if sorted_deals else "good"

    if best_tier == "mistake":
        header_bg = "#7C3AED"  # Purple for mistake fares
        header_title = "🚨 OMO! Mistake Fare"
        header_sub = "Book NOW — airline may fix this anytime!"
    elif best_tier == "wow":
        header_bg = "#E31C25"
        header_title = "🚨 WOW Deals Found"
        header_sub = "Book immediately — these won't last!"
    elif best_tier == "great":
        header_bg = "#FCD116"
        header_title = "🔥 Great deals found"
        header_sub = "Book soon — prices this good don't last long"
    else:
        header_bg = "#009639"
        header_title = "✈️ Deals found"
        header_sub = "Good deals worth booking"

    header_text_color = "#000" if best_tier == "great" else "#FFF"

    return f'''<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1.0">
</head>
<body style="margin:0;padding:0;background:#F5F5F5;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;">
    <div style="max-width:600px;margin:0 auto;padding:20px;">

        <!-- Header -->
        <div style="text-align:center;padding:24px 0;margin-bottom:24px;background:{header_bg};border-radius:12px;">
            <div style="font-size:24px;font-weight:800;color:{header_text_color};margin-bottom:8px;">
                {header_title}
            </div>
            <div style="font-size:14px;color:{header_text_color};opacity:0.9;">
                {header_sub}
            </div>
        </div>

        <!-- Deals -->
        {deals_html}

        <!-- Fine print for mistake fares -->
        {'<div style="background:#F5F5F5;border-radius:8px;padding:12px;margin-top:8px;font-size:12px;color:#666;text-align:center;">⚠️ Mistake fares may not be honored by the airline. Book at your own risk.</div>' if best_tier == "mistake" else ''}

        <!-- Feedback -->
        <div style="background:#FFF;border:1px solid #E5E5E5;border-radius:12px;padding:20px;margin-top:16px;text-align:center;">
            <div style="font-size:16px;font-weight:700;color:#0D0D0D;margin-bottom:12px;">
                Booked this deal? Let us know!
            </div>
            <a href="https://docs.google.com/forms/d/1jUBvPUjgBkoXMnaFldfkFjaJuVjA8aR0yAvXAfcmSzE/viewform" style="display:inline-block;background:#009639;color:#FFF;padding:10px 20px;border-radius:50px;text-decoration:none;font-weight:600;font-size:13px;">I booked!</a>
            <a href="mailto:?subject=Check%20out%20this%20Africa%20flight%20deal&body=Found%20this%20on%20Detty%20Flight%20Deals!" style="display:inline-block;background:#FFF;color:#0D0D0D;border:2px solid #0D0D0D;padding:10px 20px;border-radius:50px;text-decoration:none;font-weight:600;font-size:13px;margin-left:8px;">Share with friend</a>
        </div>

        <!-- Footer -->
        <div style="text-align:center;padding:24px 0;border-top:1px solid #E5E5E5;margin-top:24px;">
            <div style="font-size:12px;color:#909090;">
                Detty Flight Deals<br>
                <a href="mailto:dettyflightdeals@gmail.com?subject=Unsubscribe" style="color:#909090;">Unsubscribe</a>
            </div>
        </div>

    </div>
</body>
</html>'''


def send_to_gsheet_subscribers(subject: str, html_body: str, plain_body: str) -> int:
    """Send to all Google Sheet subscribers. Returns count of successful sends."""
    if not HAS_GSHEET_SUPPORT:
        print("⚠️ Google Sheets support not available")
        return 0

    # Check if we're in email test mode (only send to NOTIFY_EMAIL)
    if TEST_EMAIL_ONLY_UNTIL:
        today = datetime.now().strftime("%Y-%m-%d")
        if today <= TEST_EMAIL_ONLY_UNTIL:
            print(f"🧪 TEST MODE: Only sending to {NOTIFY_EMAIL} (until {TEST_EMAIL_ONLY_UNTIL})")
            if send_to_subscriber(NOTIFY_EMAIL, subject, html_body, plain_body):
                print(f"  ✓ {NOTIFY_EMAIL}")
                return 1
            else:
                print(f"  ✗ {NOTIFY_EMAIL}")
                return 0

    subscribers = get_subscribers()
    if not subscribers:
        print("⚠️ No Google Sheet subscribers found")
        return 0

    print(f"📧 Sending to {len(subscribers)} Google Sheet subscribers...")
    success_count = 0

    for i, email in enumerate(subscribers):
        if send_to_subscriber(email, subject, html_body, plain_body):
            success_count += 1
        # Rate limit: 1 email per second
        if i < len(subscribers) - 1:
            time.sleep(1)

    print(f"✓ Sent to {success_count}/{len(subscribers)} subscribers")
    return success_count


def send_alert(deals: list):
    """Send email alert for deals to all channels."""
    if not deals:
        return

    # Sort by tier priority
    tier_priority = {"mistake": 0, "wow": 1, "great": 2, "good": 3}
    sorted_deals = sorted(deals, key=lambda d: (tier_priority.get(d.get("tier", "good"), 3), d["price"]))
    best_deal = sorted_deals[0]
    best_tier = best_deal.get("tier", "good")

    # Build subject line based on best deal
    dest = best_deal['destination'].title()
    price = best_deal['price']

    if best_tier == "mistake":
        subject = f"🚨 OMO! {dest} from ${price} — MISTAKE FARE"
    elif best_tier == "wow":
        subject = f"🚨 WOW: {dest} from ${price}!"
    elif best_tier == "great":
        subject = f"🔥 Great deal: {dest} from ${price}!"
    else:
        subject = f"✈️ Deal found: {dest} from ${price}"

    # Plain text version
    plain_body = "DETTY FLIGHT DEALS\n\n"

    for deal in sorted_deals:
        label = deal.get("label", "Deal")
        action = deal.get("action", "Book soon.")
        normal = deal.get("normal_price")
        plain_body += f"{format_label_action(label, action)}\n"
        usually = f" (usually ${normal})" if normal else ""
        plain_body += f"✈️ {deal['destination'].upper()}: ${deal['price']}{usually}\n"
        plain_body += f"   {deal['title']}\n"
        plain_body += f"   Source: {deal['source']}\n"
        plain_body += f"   Link: {deal['url']}\n\n"

    plain_body += "\n—\nDetty Flight Deals"

    # HTML version
    html_body = build_deals_html(deals)

    sent = False

    # 1. Send via Google Sheets subscribers
    if HAS_GSHEET_SUPPORT:
        gsheet_count = send_to_gsheet_subscribers(subject, html_body, plain_body)
        if gsheet_count > 0:
            sent = True

    # 2. Fallback to single SMTP recipient
    if not sent and SMTP_EMAIL and SMTP_PASSWORD:
        if send_via_smtp(subject, plain_body):
            sent = True

    # No email configured - print to console
    if not sent:
        print("\n🚨 MISTAKE FARES FOUND (email not configured):")
        for deal in deals:
            print(f"  💰 {deal['destination']}: ${deal['price']}")
            print(f"     {deal['title']}")
            print(f"     {deal['url']}")


# ============================================================
# MAIN
# ============================================================

def main():
    print(f"{'='*60}")
    print(f"Deal Monitor - {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    print(f"{'='*60}")
    print(f"Checking {len(RSS_FEEDS)} RSS feeds + secretflying scrape...")
    print(f"Origins: US only | Destinations: anywhere in Africa")
    print(f"Looking for labeled error fares, or unlabeled fares ≤35% of a researched normal\n")

    # Load persistent state
    seen_deals = load_seen_deals()
    initial_count = len(seen_deals)

    deals = check_rss_feeds(seen_deals)

    # Save updated state
    save_seen_deals(seen_deals)
    print(f"State: {initial_count} -> {len(seen_deals)} tracked deals")

    # Count by tier
    wow_deals = [d for d in deals if d.get("tier") == "wow"]
    great_deals = [d for d in deals if d.get("tier") == "great"]
    good_deals = [d for d in deals if d.get("tier") == "good"]

    print(f"\nFound {len(deals)} deals ({len(wow_deals)} rare, {len(great_deals)} great, {len(good_deals)} good)")

    if deals:
        for deal in deals:
            tier = deal.get("tier", "good")
            emoji = {"wow": "🚨", "great": "🔥", "good": "✈️"}.get(tier, "✈️")
            label = deal.get("label", "Deal")
            print(f"  {emoji} [{label}] {deal['destination']} ${deal['price']} from {deal.get('origin', 'unknown')} ({deal['source']})")
        send_alert(deals)
    else:
        print("No deals found this scan. Will check again next run.")


if __name__ == "__main__":
    main()
