"""
google_maps_explorer.py
-----------------------

100% Free, Keyless Area Explorer Engine using Google Maps:
- Uses headless Chrome (Selenium / maps_bot) to query Google Maps search feeds.
- Auto-scrolls results panels (div[role='feed']) to extract all place cards.
- Uses Google's public autocomplete suggestions to sweep numbered sectors/blocks/pockets.
- Applies strict POI filtering to eliminate individual businesses and keep localities/sectors/neighborhoods.
- Formats output to the standard Area Explorer schema for seamless export to Excel/KML and Boundary Validator.
"""

from __future__ import annotations

import math
import os
import re
import sys
import time
from typing import Callable, Optional
import requests
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.common.exceptions import TimeoutException

from automation.maps_bot import setup_driver
from utils.amenity_finder import _HARVEST_JS, _extract_coords, _strip_leading_rating

# Blocklist of commercial businesses/amenities that should NOT be treated as areas
POI_BLOCKLIST = {
    "restaurant", "cafe", "coffee shop", "bar", "pub", "bakery", "fast food",
    "store", "shop", "supermarket", "grocery", "mall", "clothing store",
    "pharmacy", "chemist", "hospital", "clinic", "dental clinic", "doctor",
    "dentist", "veterinary", "physiotherapist", "diagnostic center",
    "bank", "atm", "insurance",
    "school", "high school", "primary school", "college", "university",
    "coaching center", "kindergarten", "preschool",
    "gym", "fitness center", "yoga studio", "salon", "beauty salon", "spa",
    "hotel", "motel", "guest house", "lodge", "resort",
    "gas station", "petrol pump", "cng station", "car wash", "auto repair",
    "car dealer", "motorcycle dealer", "parking",
    # Government / civic offices are buildings, not areas
    "government office", "city government office", "local government office",
    "district office", "district government office", "police", "post office",
    "courthouse", "municipal corporation", "registry office",
    "corporate office", "embassy", "consulate",
    # Short-stay accommodation and property businesses
    "service apartment", "serviced apartment", "serviced accommodation",
    "extended stay", "holiday home", "hostel", "paying guest", "real estate",
    "property management", "estate agent", "travel agency",
    # Misc businesses
    "printing", "workshop", "factory", "manufacturer", "wholesaler", "supplier",
    "temple", "gurudwara", "mosque", "church", "stadium", "metro station",
    "bus stop", "railway station", "transit station", "driving test", "rto",
}

# Categories that are blocked only on an exact match (substring would hit "business park" etc.)
POI_EXACT_BLOCKLIST = {"park", "office", "court", "garden", "playground"}

# Names that describe a building / office / web-search phrase rather than an area
NAME_BLOCKLIST_RE = re.compile(
    r"\b("
    r"office|offices|magistrate|dcp|sdm|police station|thana|chowki|special staff|"
    r"post office|sub office|head office|zonal office|nagar nigam|municipal corporation|"
    r"school|college|university|hospital|clinic|rto|test track|"
    r"service apartments?|serviced apartments?|suites|hotel|guest ?house|hostel|pg|"
    r"rent|rental|for sale|printing|workshop|calculator|template|photos|reviews|"
    r"capcut|kaise|banaen|near me|places to visit|places near|areas near|sectors near|"
    r"list of|pin ?code|census|video|today|location|pocket money|pocket books?"
    r")\b",
    re.I,
)

# Exact names that carry no area identity at all
GENERIC_NAMES = {
    "home", "house", "location", "flat", "flats", "apartment", "apartments",
    "new apartment", "residential flats", "residential apartments", "residential complex",
    "residential complexes", "society flat", "rental flats", "govt flats", "housing society",
    "housing society ltd", "delhi apartments", "new delhi apartments", "quarter", "sda",
}

_PLUS_CODE_RE = re.compile(r"^[23456789CFGHJMPQRVWX]{2,8}\+[23456789CFGHJMPQRVWX]{2,3}\b", re.I)
_PINCODE_RE = re.compile(r"^\d{6}$")

# Major Indian cities that commonly leak into search suggestions for a different city
_KNOWN_CITIES = (
    "delhi", "new delhi", "gurgaon", "gurugram", "noida", "greater noida", "ghaziabad",
    "faridabad", "chandigarh", "mohali", "panchkula", "mumbai", "navi mumbai", "thane",
    "pune", "hinjewadi", "bangalore", "bengaluru", "hyderabad", "secunderabad", "chennai",
    "kolkata", "salt lake", "jaipur", "lucknow", "ahmedabad", "surat", "indore", "bhopal",
    "nagpur", "patna", "kanpur", "agra", "meerut", "dehradun", "ludhiana", "amritsar",
    "kochi", "vizag", "visakhapatnam", "bhubaneswar", "guwahati", "ranchi", "raipur",
)


def mentions_other_city(text: str, city: str) -> bool:
    """True if `text` names a known city other than the one being searched."""
    t = f" {str(text or '').lower()} "
    own = display_city_name(city).lower()
    own_set = {own}
    if own in ("delhi", "new delhi"):
        own_set |= {"delhi", "new delhi"}
    for c in _KNOWN_CITIES:
        if c in own_set or (own and (c in own or own in c)):
            continue
        if re.search(rf"\b{re.escape(c)}\b", t):
            return True
    return False

# Whitelist of terms that indicate genuine geographic areas, neighborhoods, and residential communities
AREA_WHITELIST = {
    "locality", "sub-locality", "sublocality", "neighbourhood", "neighborhood",
    "suburb", "quarter", "district", "borough", "ward", "sector", "block",
    "housing society", "housing complex", "apartment building", "apartment complex",
    "condominium complex", "residential area", "gated community", "township",
    "colony", "nagar", "vihar", "enclave", "village", "hamlet", "town",
    "industrial area", "industrial estate", "business park", "tech park",
    "market", "bazaar", "administrative area",
}


def _is_area_category(category: str, name: str) -> bool:
    """Determine whether a place card represents an area rather than an individual business."""
    cat_lower = str(category or "").strip().lower()
    name_lower = str(name or "").strip().lower()

    # Reject generic or non-area names regardless of category
    if not name_lower or name_lower in GENERIC_NAMES:
        return False
    if NAME_BLOCKLIST_RE.search(name_lower):
        return False

    # If category explicitly matches a blocked commercial POI
    if cat_lower in POI_EXACT_BLOCKLIST:
        return False
    for blocked in POI_BLOCKLIST:
        if re.search(rf"\b{re.escape(blocked)}\b", cat_lower):
            return False

    # Check if category contains any positive area indicator
    for allowed in AREA_WHITELIST:
        if allowed in cat_lower:
            return True

    # Check name heuristics if category is vague
    area_name_keywords = [
        "sector", "block", "pocket", "phase", "enclave", "colony", "vihar",
        "nagar", "kunj", "puri", "puram", "bagh", "heights", "towers", "tower",
        "apartments", "apartment", "appartments", "appartment", "flats", "residency",
        "cghs", "society",
        "village", "basti", "extension", "extn", "layout", "hills", "gardens",
        "district", "borough", "quarter", "subdivision", "ward"
    ]
    if any(re.search(rf"\b{kw}\b", name_lower) for kw in area_name_keywords):
        return True

    # No category and no area-like word in the name: not enough evidence that it is an area
    return False


def _clean_place_name(raw_name: str) -> str:
    """Normalize and clean place name."""
    name = str(raw_name or "").strip()
    name = re.sub(r"^(?:Sponsored|Ad)\s*·?\s*", "", name, flags=re.I).strip()
    # Lost typographic apostrophes / dashes arrive as U+FFFD
    name = name.replace("\ufffd", "'")
    name = re.sub(r"\s+", " ", name).strip(" ,.-")
    return name


def display_city_name(city: str) -> str:
    """'delhi, DL' -> 'Delhi'. Drops trailing state codes and tidies the case."""
    parts = [p.strip() for p in str(city or "").split(",") if p.strip()]
    if len(parts) > 1 and re.fullmatch(r"[A-Za-z]{2}", parts[-1]):
        parts = parts[:-1]
    if not parts:
        return ""
    first = parts[0]
    return first.title() if first.islower() or first.isupper() else first


def clean_parent_area(address: str, name: str, city: str) -> str:
    """
    Picks a usable parent locality out of a Google Maps card address line.
    Skips plus codes, house / plot numbers, PIN codes and the place's own name.
    Returns '' when nothing usable is found.
    """
    if not address:
        return ""
    city_disp = display_city_name(city).lower()
    name_l = str(name or "").strip().lower()
    city_words = {"delhi", "new delhi", city_disp} if city_disp else {"delhi", "new delhi"}

    for raw_part in str(address).split(","):
        part = raw_part.strip()
        if not part:
            continue
        # Split words glued together by textContent: "Mayur ViharDelhi" -> "Mayur Vihar Delhi"
        part = re.sub(r"([a-z])([A-Z])", r"\1 \2", part)
        if part.lower() in city_words:
            continue
        # Drop a trailing city name: "Mayur Vihar Delhi" -> "Mayur Vihar" (longest first,
        # so "Naraina New Delhi" loses "New Delhi", not just "Delhi")
        for cw in sorted(city_words, key=len, reverse=True):
            if cw and part.lower().endswith(" " + cw):
                part = part[: -len(cw) - 1].strip()
                break
        pl = part.lower()
        if _PLUS_CODE_RE.match(part) or _PINCODE_RE.match(part):
            continue
        # Landmarks / buildings are not parent localities; need a real word (3+ letters)
        if NAME_BLOCKLIST_RE.search(pl) or re.search(r"\b(metro|station|building|gate no)\b", pl):
            continue
        if not re.search(r"[A-Za-z]{3,}", part):
            continue
        if re.search(r"\b(regd|off\.|plot|house no|h\.?no|flat no|shop no)\b", pl):
            continue
        # House / plot numbers: "14", "B1/04", "217B/430", "45-47", "L-1", "200 D"
        if re.fullmatch(r"[A-Za-z]{0,3}[\s\-/]*\d+[A-Za-z0-9\s\-/]*", part) and len(part) <= 12:
            continue
        if sum(ch.isdigit() for ch in part) >= max(2, len(part) // 2):
            continue
        if len(part) < 3 or pl in city_words or pl == name_l:
            continue
        if pl in name_l or name_l in pl:
            continue
        return part
    return ""


def _infer_area_type(category: str, name: str) -> str:
    """Map Google Maps category / name to normalized Area Explorer type (word-boundary matching)."""
    cat = (category or "").lower()
    nm = (name or "").lower()

    def has(word: str, text: str) -> bool:
        return re.search(rf"\b{word}\b", text) is not None

    if has("industrial", cat) or has("industrial", nm):
        return "Industrial Area"
    if re.search(r"\bsec(?:tor)?[\s\-]*\d", nm) or has("sector", cat):
        return "Sector"
    if (re.search(r"\b(society|apartments?|appartments?|flats|residency|heights|towers?|cghs)\b", nm)
            or any(k in cat for k in ("society", "apartment", "condominium", "housing complex"))):
        return "Society"
    if re.search(r"\b(block|pocket|pkt)\b", nm) or has("block", cat):
        return "Block"
    if re.search(r"\bphase[\s\-]*[0-9ivx]+\b", nm):
        return "Phase"
    if any(k in cat for k in ("market", "bazaar", "commercial", "shopping")) or re.search(r"\b(market|bazaar|bazar|mandi)\b", nm):
        return "Commercial / Market"
    if has("colony", nm) or has("colony", cat):
        return "Colony"
    if re.search(r"\b(nagar|vihar|enclave|kunj|puri|puram|bagh)\b", nm):
        return "Nagar / Vihar"
    if "neighbourhood" in cat or "neighborhood" in cat:
        return "Neighbourhood"
    if any(k in cat for k in ("suburb", "borough", "quarter")):
        return "Suburb"
    if re.search(r"\bward[\s\-]*\d", nm) or has("ward", cat):
        return "Ward"
    if has("village", cat) or has("village", nm):
        return "Village"
    if has("township", cat) or has("township", nm):
        return "Township"

    return "Locality"


_SUBAREA_SEED_WORDS = {
    "area", "areas", "locality", "localities", "nagar", "colony", "colonies", "sector", "sectors",
    "vihar", "enclave", "layout", "peth", "puram", "block", "pocket", "phase",
}
_SUBAREA_JUNK_WORDS = {
    "name", "names", "aqi", "address", "demolition", "regularization", "regularisation", "rich",
    "top", "best", "safe", "live", "visit", "affected", "protest", "rate", "rates", "price",
    "prices", "rent", "property", "flood", "crime", "near", "list", "map",
    "of", "length", "parts", "different", "lounge", "chaat", "chat", "station", "airport", "dps",
}


def fetch_dynamic_indian_subareas(city: str, max_items: int = 25) -> list[str]:
    """
    Dynamically discover authentic sub-localities, wards, and zones for ANY city, district,
    or town across India (Mumbai, Bengaluru, Kolkata, Chennai, Hyderabad, Pune, Jaipur,
    Lucknow, Ahmedabad, Kanpur, Patna, Indore, Bhopal, Chandigarh, etc.) using real-time
    Google Autocomplete RPC. Completely free, no API keys, zero hardcoding.
    """
    clean_city = city.split(",")[0].strip()
    if clean_city.lower() in ("india", "all india", "whole india", "bharat", "pan india"):
        return [
            "Delhi NCR", "Mumbai MMR", "Bengaluru", "Kolkata", "Chennai", "Hyderabad",
            "Pune", "Ahmedabad", "Jaipur", "Lucknow", "Surat", "Kanpur", "Nagpur",
            "Indore", "Thane", "Bhopal", "Visakhapatnam", "Patna", "Vadodara", "Ghaziabad",
            "Ludhiana", "Agra", "Nashik", "Faridabad", "Meerut", "Rajkot", "Varanasi"
        ]

    seed_patterns = [
        f"{clean_city} areas ",
        f"{clean_city} localities ",
        f"{clean_city} nagar ",
        f"{clean_city} colony ",
        f"{clean_city} sector ",
        f"{clean_city} vihar ",
        f"{clean_city} enclave ",
        f"{clean_city} layout ",
        f"{clean_city} peth ",
        f"{clean_city} puram ",
    ]
    discovered = []
    seen = set()
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0.0.0"}

    junk_words = {
        "list", "map", "pdf", "weather", "news", "temperature", "timing", "pincode",
        "pin code", "famous", "posh", "cheap", "costly", "distance", "metro", "bus",
        "train", "flight", "hotels", "restaurant", "school", "hospital", "mall",
        "election", "chunav", "budget", "nigam", "palika", "lyrics", "complaint",
        "water", "house tax", "complaint number", "helpline", "area code", "sq km",
        "square", "acres", "size", "population", "route"
    }

    for q in seed_patterns:
        try:
            url = "https://suggestqueries.google.com/complete/search"
            resp = requests.get(
                url,
                params={"client": "chrome", "q": q, "hl": "en"},
                headers=headers,
                timeout=4,
            )
            if resp.status_code == 200:
                data = resp.json()
                suggestions = data[1] if len(data) > 1 else []
                for s in suggestions:
                    s_lower = s.lower().strip()
                    if any(j in s_lower for j in junk_words):
                        continue
                    cand = s
                    for pfx in [clean_city.lower() + " ", clean_city.lower()]:
                        if cand.lower().startswith(pfx):
                            cand = cand[len(pfx):].strip()
                    cand = re.sub(r"\s+", " ", cand).strip(" ,.-")
                    # Only short place-like phrases; no web-search phrasing or other cities
                    if (NAME_BLOCKLIST_RE.search(cand) or len(cand.split()) > 4
                            or mentions_other_city(cand, clean_city)):
                        continue
                    words = cand.lower().split()
                    # "<seed word> <something>" is the search phrase echoed back
                    # ("Areas Aqi", "Colony Demolition", "Sector 62"), not a sub-area name.
                    if not words or words[0] in _SUBAREA_SEED_WORDS or any(w in _SUBAREA_JUNK_WORDS for w in words):
                        continue
                    # Must be a completed place name containing a locality word ("Rk Puram",
                    # "Mahavir Enclave"), not a prefix match like "Petha" from the "peth" seed.
                    if not any(w in _SUBAREA_SEED_WORDS for w in words[1:]):
                        continue
                    if len(cand) >= 3 and cand.lower() not in seen and cand.lower() != clean_city.lower():
                        seen.add(cand.lower())
                        discovered.append(cand.title())
                        if len(discovered) >= max_items:
                            break
        except Exception:
            continue
        if len(discovered) >= max_items:
            break

    return discovered


def fetch_google_autocomplete_sectors(city: str, sub_areas: list[str] = None, max_sectors: int = 100) -> list[str]:
    """
    Discover candidate numbered sectors / phases / pockets / blocks for a city via Google Suggest.

    Returns canonical *search terms* such as "Sector 12" or "Mayur Vihar Pocket 1". These are
    NOT areas: suggestions are free-text web searches ("Delhi Pocket Calculator", "Places to
    visit near Sector 62 Noida"), so callers must look each term up on Google Maps and keep
    it only if a real place with coordinates comes back.
    """
    clean_city = city.split(",")[0].strip()
    city_l = clean_city.lower()
    allowed_prefixes = [city_l] + [str(sa).strip().lower() for sa in (sub_areas or [])[:8] if sa]
    unit_re = re.compile(r"^(sector|pocket|phase|block)\s*[-]?\s*([0-9]{1,3}[a-z]?|[a-z]|[ivx]{1,4})$", re.I)
    queries = [
        f"{clean_city} sector ",
        f"{clean_city} phase ",
        f"{clean_city} block ",
        f"{clean_city} pocket ",
    ]
    if sub_areas:
        for sa in sub_areas[:8]:
            queries.append(f"{sa} sector ")
            queries.append(f"{sa} phase ")

    discovered = set()
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0.0.0"}

    for q in queries:
        try:
            url = "https://suggestqueries.google.com/complete/search"
            resp = requests.get(
                url,
                params={"client": "chrome", "q": q, "hl": "en"},
                headers=headers,
                timeout=4,
            )
            if resp.status_code == 200:
                data = resp.json()
                suggestions = data[1] if len(data) > 1 else []
                for s in suggestions:
                    s_clean = re.sub(r"\s+", " ", s.strip().lower())
                    if any(bad in s_clean for bad in ["route", "distance", "metro", "bus", "weather", "news", "timing", "price", "hotel", "school"]):
                        continue
                    if NAME_BLOCKLIST_RE.search(s_clean) or mentions_other_city(s_clean, clean_city):
                        continue
                    # Must be "<city or sub-area> <unit> <id>" and nothing else
                    prefix = next((p for p in sorted(allowed_prefixes, key=len, reverse=True)
                                   if s_clean.startswith(p + " ")), None)
                    if not prefix:
                        continue
                    rest = s_clean[len(prefix):].strip()
                    m = unit_re.match(rest)
                    if not m:
                        continue
                    unit = f"{m.group(1).title()} {m.group(2).upper() if len(m.group(2)) <= 2 and m.group(2).isalpha() else m.group(2)}"
                    term = unit if prefix == city_l else f"{prefix.title()} {unit}"
                    discovered.add(term)
                    if len(discovered) >= max_sectors:
                        break
        except Exception:
            pass
        if len(discovered) >= max_sectors:
            break

    return sorted(list(discovered))


class GoogleMapsWebExplorer:
    """Headless browser explorer for Google Maps search feeds."""

    def __init__(self, headless: bool = True, log_callback: Optional[Callable] = None):
        self.headless = headless
        self.log_callback = log_callback

    def log(self, message: str, tag: str = "normal"):
        if self.log_callback:
            self.log_callback(f"{message}\n", tag)
        else:
            print(message)

    def explore(
        self,
        city: str,
        area_types: list[str] | str = None,
        limit: int = 2000,
        stop_check: Optional[Callable[[], bool]] = None,
    ) -> list[dict]:
        """
        Search and extract all areas for ANY city or region across India from Google Maps.
        Universal across all 28 states & union territories without city-specific hardcoding.
        """
        city = str(city or "").strip()
        if not city:
            return []

        if isinstance(area_types, (list, tuple, set)):
            target_types = [str(t).strip().lower() for t in area_types if t]
        elif area_types:
            target_types = [str(area_types).strip().lower()]
        else:
            target_types = ["locality", "sector", "neighbourhood", "colony", "society"]

        # Accept both the UI-style keys and area_explorer's canonical keys
        # (e.g. "commercial_market" and "market_mandi" both mean markets).
        _key_aliases = {
            "market_mandi": "commercial_market", "market": "commercial_market",
            "nagar": "nagar_vihar", "vihar": "nagar_vihar", "enclave": "nagar_vihar",
            "industrial": "industrial_area", "tehsil": "tehsil_taluk", "taluk": "tehsil_taluk",
            "neighborhood": "neighbourhood", "basti": "basti_mohalla", "hamlet_basti": "basti_mohalla",
            "institutional_area": "institutional", "zone": "zone_circle", "pincode_area": "pincode_zone",
        }
        target_types = list({_key_aliases.get(t, t) for t in target_types})
        parent_fallback = display_city_name(city) or city

        is_max = limit is None or (isinstance(limit, (int, float)) and limit <= 0)
        target_limit = 3500 if is_max else max(10, int(limit))

        self.log(f"🌐 Initializing Google Maps Universal Explorer for '{city}'...", "info")
        driver = setup_driver(headless=self.headless)

        all_results = []
        seen_keys = set()

        is_pan_india = city.lower() in ("india", "all india", "whole india", "bharat", "pan india", "entire india")

        # Dynamically discover sub-localities across India with zero hardcoding
        sub_localities = fetch_dynamic_indian_subareas(city, max_items=20)
        if sub_localities:
            self.log(f"📍 Discovered {len(sub_localities)} dynamic zones/sub-areas across {city}", "info")

        zones = ["North", "South", "East", "West", "Central", "Old", "New", "Extension"]

        queries = []

        if is_pan_india:
            self.log("🇮🇳 Generating Pan-India deep-crawl query matrix across all regions...", "info")
            queries.extend([
                "major cities in North India",
                "major cities in South India",
                "major cities in West India",
                "major cities in East India",
                "major cities in Central India",
                "cities in Maharashtra",
                "cities in Uttar Pradesh",
                "cities in Karnataka",
                "cities in Tamil Nadu",
                "cities in Gujarat",
                "cities in Rajasthan",
                "cities in West Bengal",
                "cities in Madhya Pradesh",
                "cities in Punjab",
                "cities in Haryana",
                "cities in Bihar",
                "cities in Telangana",
                "cities in Andhra Pradesh",
                "cities in Kerala",
            ])
        else:
            # Build comprehensive multi-zone queries so Google Maps yields thousands of areas
            if any(t in target_types for t in ["sector", "phase", "block", "all"]):
                queries.append(f"sectors in {city}")
                queries.append(f"phases in {city}")
                for z in zones[:5]:
                    queries.append(f"sectors in {z} {city}")
                for sl in sub_localities[:8]:
                    queries.append(f"sectors in {sl}, {city}")

            if any(t in target_types for t in ["locality", "suburb", "neighbourhood", "all"]):
                queries.append(f"localities in {city}")
                queries.append(f"neighbourhoods in {city}")
                for z in zones[:5]:
                    queries.append(f"areas in {z} {city}")
                    queries.append(f"localities in {z} {city}")

            if any(t in target_types for t in ["colony", "nagar_vihar", "all"]):
                queries.append(f"residential colonies in {city}")
                queries.append(f"nagars in {city}")
                queries.append(f"vihars in {city}")
                queries.append(f"enclaves in {city}")
                for z in ["North", "South", "West", "East"]:
                    queries.append(f"colonies in {z} {city}")

            if any(t in target_types for t in ["society", "all"]):
                queries.append(f"residential societies in {city}")
                queries.append(f"apartments in {city}")
                for sl in sub_localities[:6]:
                    queries.append(f"societies in {sl}, {city}")

            if any(t in target_types for t in ["commercial_market", "all"]):
                queries.append(f"commercial markets in {city}")
                queries.append(f"bazaars in {city}")

            if any(t in target_types for t in ["industrial_area", "all"]):
                queries.append(f"industrial areas in {city}")
                queries.append(f"tech parks in {city}")

            if any(t in target_types for t in ["ward", "all"]):
                queries.append(f"wards in {city}")
                queries.append(f"municipal wards in {city}")

            if any(t in target_types for t in ["village", "all"]):
                queries.append(f"villages in {city}")

            if any(t in target_types for t in ["tehsil_taluk", "all"]):
                queries.append(f"tehsils in {city}")
                queries.append(f"taluks in {city}")

            if any(t in target_types for t in ["town", "all"]):
                queries.append(f"towns in {city}")

            if any(t in target_types for t in ["zone_circle", "all"]):
                queries.append(f"zones in {city}")

            if any(t in target_types for t in ["basti_mohalla", "all"]):
                queries.append(f"bastis in {city}")
                queries.append(f"mohallas in {city}")

            if any(t in target_types for t in ["institutional", "all"]):
                queries.append(f"institutional areas in {city}")

            if any(t in target_types for t in ["township", "all"]):
                queries.append(f"townships in {city}")

            if any(t in target_types for t in ["block", "phase", "all"]):
                queries.append(f"blocks in {city}")
                queries.append(f"pockets in {city}")

            # Also add direct queries for discovered dynamic sub-localities
            for sl in sub_localities[:6]:
                queries.append(f"areas in {sl}, {city}")

            if not queries:
                queries.append(f"areas in {city}")
                for z in zones[:4]:
                    queries.append(f"areas in {z} {city}")

        try:
            # ── PASS 1: Sector Autocomplete Discovery ──────────────────────
            # Suggestions are only search *terms*. Each one is looked up on Google Maps in
            # PASS 2, and kept only if a real place with coordinates comes back.
            if any(t in target_types for t in ["sector", "block", "phase", "all"]) and not is_pan_india:
                self.log(f"⚡ Discovering numbered sectors & pockets in {city} via Google Autocomplete...", "info")
                quick_sectors = fetch_google_autocomplete_sectors(city, sub_localities[:8])
                if quick_sectors:
                    self.log(f"   {len(quick_sectors)} sector/pocket names to verify on Google Maps", "info")
                    existing_q = {q.lower() for q in queries}
                    for q_sec in quick_sectors:
                        q = f"{q_sec}, {parent_fallback}"
                        if q.lower() not in existing_q:
                            existing_q.add(q.lower())
                            queries.append(q)

            # ── PASS 2: Search Feed Crawler ────────────────────────────────
            for q_idx, query in enumerate(queries, start=1):
                if stop_check and stop_check():
                    self.log("🛑 Area search stopped by user", "warn")
                    break

                if len(all_results) >= target_limit:
                    break

                self.log(f"🔍 [{q_idx}/{len(queries)}] Querying Google Maps: '{query}'...", "info")
                search_url = f"https://www.google.com/maps/search/{requests.utils.quote(query)}"

                try:
                    driver.get(search_url)
                except Exception as exc:
                    self.log(f"⚠️ Page load error: {exc}", "warn")
                    continue

                # Wait for feed container or direct place title
                try:
                    WebDriverWait(driver, 12).until(
                        lambda d: bool(d.find_elements(By.CSS_SELECTOR, "div[role='feed'], div.m6QErb, h1.DUwDvf"))
                    )
                except TimeoutException:
                    self.log(f"⚠️ Feed timed out for '{query}'", "warn")
                    continue

                time.sleep(2.0)

                # Locate scroll panel
                panel = None
                for sel in ["div[role='feed']", "div.m6QErb.DxyBCb", "div.m6QErb"]:
                    try:
                        p_candidate = driver.find_element(By.CSS_SELECTOR, sel)
                        if p_candidate.is_displayed():
                            panel = p_candidate
                            break
                    except Exception:
                        pass

                # If no feed panel found, check if it redirected to a single place directly
                if not panel:
                    try:
                        title_el = driver.find_elements(By.CSS_SELECTOR, "h1.DUwDvf, h1.fontHeadlineLarge")
                        if title_el:
                            direct_name = _clean_place_name(title_el[0].text)
                            direct_cat = ""
                            try:
                                cat_el = driver.find_elements(By.CSS_SELECTOR, "button.DkEaL, span.DkEaL")
                                if cat_el:
                                    direct_cat = cat_el[0].text.strip()
                            except Exception:
                                pass
                            # Only a real place pin, never the map viewport centre
                            lat, lng, _ = _extract_coords(driver.current_url, allow_viewport_fallback=False)
                            if (direct_name and lat is not None and lng is not None
                                    and _is_area_category(direct_cat, direct_name)
                                    and not mentions_other_city(direct_name, city)):
                                key = (direct_name.lower(), round(lat, 4), round(lng, 4))
                                if key not in seen_keys:
                                    seen_keys.add(key)
                                    all_results.append({
                                        "name": direct_name,
                                        "parent_area": parent_fallback,
                                        "type": _infer_area_type(direct_cat, direct_name),
                                        "latitude": lat,
                                        "longitude": lng,
                                        "google_maps_url": driver.current_url,
                                    })
                                    self.log(f"   ✅ Captured single place: {direct_name}", "normal")
                    except Exception:
                        pass
                    continue

                # Feed scroll loop
                prev_count = 0
                no_change_count = 0
                max_scrolls = 35 if is_max else min(25, max(8, (target_limit - len(all_results)) // 5))

                for scroll_num in range(max_scrolls):
                    if stop_check and stop_check():
                        break

                    # Harvest visible cards
                    try:
                        raw_cards = driver.execute_script(_HARVEST_JS) or []
                    except Exception:
                        raw_cards = []

                    for card in raw_cards:
                        name = _clean_place_name(card.get("name"))
                        category = card.get("category", "")
                        href = card.get("href", "")

                        if not name or len(name) < 2:
                            continue

                        # Apply POI Filter
                        if not _is_area_category(category, name):
                            continue
                        if mentions_other_city(name, city):
                            continue

                        # Extract the place's own pin from its link. Never fall back to the
                        # map viewport: that would stamp the same wrong point on many rows.
                        lat, lng, _ = _extract_coords(href, allow_viewport_fallback=False)
                        if lat is None or lng is None:
                            continue

                        key = (name.lower(), round(lat, 4), round(lng, 4))
                        if key in seen_keys:
                            continue

                        seen_keys.add(key)
                        area_type = _infer_area_type(category, name)
                        parent = clean_parent_area(card.get("address", ""), name, city) or parent_fallback

                        all_results.append({
                            "name": name,
                            "parent_area": parent,
                            "type": area_type,
                            "latitude": lat,
                            "longitude": lng,
                            "google_maps_url": href or f"https://www.google.com/maps/search/?api=1&query={lat},{lng}",
                        })

                    current_count = len(all_results)
                    self.log(f"   Collected {current_count} areas (scroll {scroll_num + 1}/{max_scrolls})...", "normal")

                    if current_count >= target_limit:
                        break

                    if current_count == prev_count:
                        no_change_count += 1
                        if no_change_count >= 3:
                            break
                    else:
                        no_change_count = 0

                    prev_count = current_count

                    # Check for end of list text
                    page_src = driver.page_source
                    if "You've reached the end of the list" in page_src or "सभी नतीजे दिखाए गए" in page_src:
                        break

                    # Scroll down panel
                    try:
                        driver.execute_script("arguments[0].scrollTop += 1400", panel)
                    except Exception:
                        pass
                    time.sleep(1.4)

            self.log(f"✅ Google Maps search finished. Total {len(all_results)} areas extracted.", "success")

        finally:
            try:
                driver.quit()
            except Exception:
                pass

        return all_results
