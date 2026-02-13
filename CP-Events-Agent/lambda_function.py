"""
Real-Time Events & Festival Agent – AI-Driven Travel Planning Assistant
------------------------------------------------------------------------
Responsibilities:
  - Fetches local events and festivals during a user's travel window
  - Filters events by location, date range, and user-interest categories
  - Highlights must-attend events vs. nice-to-have
  - Surfaces ticketing info where available

Free APIs used:
  - PredictHQ (free tier – 10 req/min, 100 results/month)
      → Register at https://www.predicthq.com  (free account → API key)
      → Set env var: PREDICTHQ_API_KEY
  - Eventbrite (public / OAuth free tier)
      → Register at https://www.eventbrite.com/platform  (free app → token)
      → Set env var: EVENTBRITE_TOKEN

Bedrock Action-Group Operations:
  POST /search-local-events      – Primary event-search endpoint
  GET  /get-festivals-by-region  – Region/country-specific festivals
  GET  /get-event-details        – Extended info for a single event
"""

import datetime
import json
import urllib.request
import urllib.parse
import os


# ---------------------------------------------------------------------------
# Helper: standard Bedrock response envelope
# ---------------------------------------------------------------------------
def _build_response(event, status_code, body_dict):
    response_body = {"application/json": {"body": json.dumps(body_dict)}}
    return {
        "messageVersion": "1.0",
        "response": {
            "actionGroup": event["actionGroup"],
            "apiPath": event["apiPath"],
            "httpMethod": event["httpMethod"],
            "httpStatusCode": status_code,
            "responseBody": response_body,
        },
        "sessionAttributes": event.get("sessionAttributes", {}),
        "promptSessionAttributes": event.get("promptSessionAttributes", {}),
    }


def _http_get(url: str, headers: dict | None = None) -> dict:
    req = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


# ---------------------------------------------------------------------------
# PredictHQ integration (free tier)
# ---------------------------------------------------------------------------
PREDICTHQ_TOKEN = os.environ.get("PREDICTHQ_API_KEY", "YOUR_PREDICTHQ_API_KEY")
PREDICTHQ_BASE  = "https://api.predicthq.com/v1/events"

# PredictHQ category → interest-tag mapping
PHQ_CATEGORIES = {
    "concert":    "music",
    "festival":   "culture",
    "sports":     "sports",
    "community":  "culture",
    "conferences": "business",
    "school":     "education",
    "expos":      "business",
    "airport":    "travel",
}

# Interest → PredictHQ categories
INTEREST_TO_PHQ = {
    "music":      ["concert", "festival"],
    "culture":    ["festival", "community", "expos"],
    "sports":     ["sports"],
    "nightlife":  ["concert", "festival"],
    "food":       ["festival", "community"],
    "art":        ["festival", "community"],
    "nature":     ["community"],
}


def _search_predicthq(lat: float, lon: float, start_date: str, end_date: str,
                       categories: list[str] | None = None, limit: int = 20) -> list[dict]:
    """
    Search events around a point within a date range.
    Returns normalised event dicts.  Falls back to [] on error.
    """
    cat_str = ",".join(categories) if categories else "concert,festival,community,sports,expos"
    params = urllib.parse.urlencode({
        "location__latitude": lat,
        "location__longitude": lon,
        "location__radius": "15km",
        "start__gte": start_date,
        "end__lte": end_date,
        "category": cat_str,
        "limit": limit,
        "sort": "-relevance",
    })
    headers = {
        "Authorization": f"Token {PREDICTHQ_TOKEN}",
        "Accept": "application/json",
    }
    try:
        data = _http_get(f"{PREDICTHQ_BASE}?{params}", headers=headers)
        results = data.get("results", [])
        events = []
        for ev in results:
            events.append({
                "id": ev.get("id", ""),
                "title": ev.get("title", ""),
                "category": ev.get("category", ""),
                "start": ev.get("start", ""),
                "end": ev.get("end", ""),
                "location": ev.get("location", {}),
                "relevance": ev.get("relevance", 0),
            })
        return events
    except Exception:
        return []


# ---------------------------------------------------------------------------
# Eventbrite integration (public / free tier)
# ---------------------------------------------------------------------------
EVENTBRITE_TOKEN = os.environ.get("EVENTBRITE_TOKEN", "YOUR_EVENTBRITE_TOKEN")
EVENTBRITE_BASE  = "https://www.eventbriteapi.com/v3"


def _search_eventbrite(location_slug: str, start_date: str, end_date: str,
                        categories: list[str] | None = None, limit: int = 20) -> list[dict]:
    """
    Search Eventbrite events by location slug (e.g. "london-gb").
    Returns normalised event dicts.  Falls back to [] on error.
    """
    params = urllib.parse.urlencode({
        "location.slug": location_slug,
        "date_filter": "upcoming",
        "start_date.keyword": start_date,
        "page_size": limit,
        "token": EVENTBRITE_TOKEN,
    })
    # Eventbrite category IDs (subset)
    # 1=Business, 3=Music, 7=Arts, 8=Culture, 102=Sports
    cat_ids = {"music": "3", "culture": "8", "arts": "7", "sports": "102", "food": "8", "nightlife": "3"}
    if categories:
        cat_id_list = list(set(cat_ids.get(c, "") for c in categories if c in cat_ids))
        if cat_id_list:
            params += "&" + urllib.parse.urlencode({"categories": ",".join(cat_id_list)})

    headers = {"Authorization": f"Bearer {EVENTBRITE_TOKEN}", "Accept": "application/json"}
    try:
        data = _http_get(f"{EVENTBRITE_BASE}/events/?{params}", headers=headers)
        events = []
        for ev in data.get("events", [])[:limit]:
            events.append({
                "id": ev.get("id", ""),
                "title": ev.get("name", {}).get("text", ""),
                "start": ev.get("start", {}).get("utc", ""),
                "end": ev.get("end", {}).get("utc", ""),
                "url": ev.get("url", ""),
                "venue": ev.get("venue", {}).get("name", ""),
                "category": ev.get("category", {}).get("name", ""),
                "is_free": ev.get("is_free", False),
            })
        return events
    except Exception:
        return []


# ---------------------------------------------------------------------------
# Curated festivals database (offline fallback – always available)
# ---------------------------------------------------------------------------
CURATED_FESTIVALS = [
    {"name": "Cherry Blossom Festival",  "city": "Tokyo",      "country": "Japan",      "month": 3,  "description": "Annual celebration of sakura across parks and temples.", "tags": ["culture", "nature"]},
    {"name": "La Tomatina",              "city": "Buñol",      "country": "Spain",      "month": 8,  "description": "World-famous tomato-throwing festival.", "tags": ["adventure", "culture"]},
    {"name": "Rio Carnival",             "city": "Rio",        "country": "Brazil",     "month": 2,  "description": "Iconic samba parade and street parties.", "tags": ["music", "culture", "nightlife"]},
    {"name": "Diwali",                   "city": "Mumbai",     "country": "India",      "month": 10, "description": "Festival of Lights celebrated nationwide.", "tags": ["culture", "food"]},
    {"name": "Edinburgh Fringe",         "city": "Edinburgh",  "country": "UK",         "month": 8,  "description": "World's largest arts festival.", "tags": ["culture", "art", "music"]},
    {"name": "Songkran",                 "city": "Chiang Mai", "country": "Thailand",   "month": 4,  "description": "Thai New Year water festival.", "tags": ["culture", "adventure"]},
    {"name": "Oktoberfest",              "city": "Munich",     "country": "Germany",    "month": 9,  "description": "World-famous beer and folk-music festival.", "tags": ["food", "culture", "music"]},
    {"name": "Holi",                     "city": "Vrindavan",  "country": "India",      "month": 3,  "description": "Colourful Hindu spring festival.", "tags": ["culture", "adventure"]},
    {"name": "Notting Hill Carnival",    "city": "London",     "country": "UK",         "month": 8,  "description": "Europe's second-largest street carnival.", "tags": ["music", "culture", "nightlife"]},
    {"name": "Sydney Opera House Shows", "city": "Sydney",     "country": "Australia",  "month": 1,  "description": "World-class performing arts year-round.", "tags": ["culture", "art"]},
    {"name": "Burning Man",              "city": "Black Rock", "country": "USA",        "month": 8,  "description": "Desert arts and self-expression gathering.", "tags": ["art", "culture", "music"]},
    {"name": "Running of the Bulls",     "city": "Pamplona",   "country": "Spain",      "month": 7,  "description": "Historic bull-running festival.", "tags": ["adventure", "culture"]},
]


def _get_curated_festivals(city: str = "", country: str = "", month: int = 0,
                            interests: list[str] | None = None) -> list[dict]:
    results = CURATED_FESTIVALS
    if city:
        results = [f for f in results if city.lower() in f["city"].lower()]
    if country:
        results = [f for f in results if country.lower() in f["country"].lower()]
    if month:
        results = [f for f in results if f["month"] == month]
    if interests:
        results = [f for f in results if set(interests) & set(f["tags"])]
    return results


# ---------------------------------------------------------------------------
# Open-Meteo geocoder (reuse pattern)
# ---------------------------------------------------------------------------
OPEN_METEO_GEO = "https://geocoding-api.open-meteo.com/v1/search"


def _geocode(city: str) -> dict | None:
    params = urllib.parse.urlencode({"name": city, "count": 1, "language": "en", "format": "json"})
    try:
        data = _http_get(f"{OPEN_METEO_GEO}?{params}")
        results = data.get("results", [])
        return results[0] if results else None
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Route-handler implementations
# ---------------------------------------------------------------------------
def handle_search_events(event, parameters):
    """POST /search-local-events"""
    city = parameters.get("city", "")
    start_date = parameters.get("start_date", "")
    end_date = parameters.get("end_date", "")
    interests = [i.strip().lower() for i in parameters.get("interests", "").split(",") if i.strip()]

    if not city or not start_date:
        return _build_response(event, 400, {"error": "city and start_date are required."})

    if not end_date:
        end_date = start_date

    # --- geocode for PredictHQ lat/lon ----------------------------------
    geo = _geocode(city)
    phq_events = []
    if geo:
        phq_cats = []
        for interest in interests:
            phq_cats.extend(INTEREST_TO_PHQ.get(interest, []))
        phq_cats = list(set(phq_cats)) if phq_cats else None
        phq_events = _search_predicthq(geo["latitude"], geo["longitude"],
                                        start_date, end_date, categories=phq_cats)

    # --- Eventbrite (best-effort; slug heuristic) ----------------------
    location_slug = city.lower().replace(" ", "-") + "-gb"   # simplified; extend per country
    eb_events = _search_eventbrite(location_slug, start_date, end_date,
                                    categories=interests)

    # --- curated festival overlay ---------------------------------------
    try:
        month = int(start_date.split("-")[1])
    except (IndexError, ValueError):
        month = 0
    curated = _get_curated_festivals(city=city, month=month, interests=interests)

    # --- merge & de-duplicate by title ----------------------------------
    seen_titles = set()
    merged = []
    for src in [phq_events, eb_events, curated]:
        for ev in src:
            title = ev.get("title", ev.get("name", ""))
            if title.lower() not in seen_titles:
                seen_titles.add(title.lower())
                merged.append(ev)

    # --- highlight top events (curated festivals + high-relevance PHQ) --
    for ev in merged:
        ev["highlight"] = ev.get("relevance", 0) > 50 or ev in curated

    return _build_response(event, 200, {
        "status": "events_found",
        "city": city,
        "start_date": start_date,
        "end_date": end_date,
        "total_events": len(merged),
        "events": merged,
    })


def handle_get_festivals(event, parameters):
    """GET /get-festivals-by-region"""
    country = parameters.get("country", "")
    city = parameters.get("city", "")
    month = parameters.get("month", "")
    interests = [i.strip().lower() for i in parameters.get("interests", "").split(",") if i.strip()]

    month_int = 0
    if month:
        try:
            month_int = int(month)
        except ValueError:
            pass

    festivals = _get_curated_festivals(city=city, country=country,
                                        month=month_int, interests=interests)

    return _build_response(event, 200, {
        "status": "festivals_found",
        "filters": {"country": country, "city": city, "month": month_int, "interests": interests},
        "festivals": festivals,
    })


def handle_get_event_details(event, parameters):
    """GET /get-event-details"""
    event_id = parameters.get("event_id", "")
    source = parameters.get("source", "predicthq")   # predicthq | eventbrite

    if not event_id:
        return _build_response(event, 400, {"error": "event_id is required."})

    details = {}
    if source == "predicthq":
        headers = {"Authorization": f"Token {PREDICTHQ_TOKEN}", "Accept": "application/json"}
        try:
            details = _http_get(f"{PREDICTHQ_BASE}/{event_id}/", headers=headers)
        except Exception as exc:
            details = {"error": str(exc)}
    elif source == "eventbrite":
        headers = {"Authorization": f"Bearer {EVENTBRITE_TOKEN}", "Accept": "application/json"}
        try:
            details = _http_get(f"{EVENTBRITE_BASE}/events/{event_id}/", headers=headers)
        except Exception as exc:
            details = {"error": str(exc)}
    else:
        details = {"error": f"Unknown source: {source}"}

    return _build_response(event, 200, {"status": "event_details", "source": source, "details": details})


# ---------------------------------------------------------------------------
# Main entry-point
# ---------------------------------------------------------------------------
ROUTE_MAP = {
    "/search-local-events": handle_search_events,
    "/get-festivals-by-region": handle_get_festivals,
    "/get-event-details": handle_get_event_details,
}


def lambda_handler(event, context):
    api_path = event.get("apiPath", "")
    parameters = event.get("parameters", {})
    if isinstance(parameters, list):
        parameters = {p["name"]: p.get("value", "") for p in parameters}

    handler = ROUTE_MAP.get(api_path)
    if handler is None:
        return _build_response(event, 404, {"error": f"Unknown path: {api_path}"})

    try:
        return handler(event, parameters)
    except Exception as exc:
        return _build_response(event, 500, {"error": str(exc)})