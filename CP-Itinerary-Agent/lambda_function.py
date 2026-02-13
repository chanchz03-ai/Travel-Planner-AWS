"""
Smart Itinerary Planning Agent – AI-Driven Travel Planning Assistant (ENHANCED + FALLBACK)
================================================================================
Changes (2026):
- Validates Foursquare v3 /places/search (still active)
- Automatic fallback to GeoNames findNearbyWikipedia when Foursquare fails
- GeoNames returns Wikipedia entries near location (often attractions/landmarks)
- Weather still via Open-Meteo (free & reliable)
- Requires two env vars:
  FOURSQUARE_API_KEY     → from developer.foursquare.com
  GEONAMES_USERNAME      → free signup at geonames.org
"""

import datetime
import json
import urllib.request
import urllib.parse
import os
import math
import logging
import traceback
from typing import Optional, Dict, List, Any

# ---------------------------------------------------------------------------
# LOGGING CONFIGURATION
# ---------------------------------------------------------------------------
logger = logging.getLogger()
logger.setLevel(logging.INFO)

formatter = logging.Formatter(
    '%(asctime)s - %(name)s - %(levelname)s - [%(funcName)s:%(lineno)d] - %(message)s'
)

console_handler = logging.StreamHandler()
console_handler.setFormatter(formatter)
logger.addHandler(console_handler)

# ---------------------------------------------------------------------------
# Environment variables
# ---------------------------------------------------------------------------
FOURSQUARE_KEY = os.environ.get("FOURSQUARE_API_KEY", "").strip()
GEONAMES_USERNAME = os.environ.get("GEONAMES_USERNAME", "").strip()

FOURSQUARE_BASE = "https://places-api.foursquare.com/places/search"
GEONAMES_BASE = "http://api.geonames.org"

OPEN_METEO_BASE = "https://api.open-meteo.com/v1/forecast"
OPEN_METEO_GEO = "https://geocoding-api.open-meteo.com/v1/search"

# ---------------------------------------------------------------------------
# Logging helpers (unchanged)
# ---------------------------------------------------------------------------
def log_request(event: Dict[str, Any], parameters: Dict[str, Any]) -> None:
    logger.info(f"{'='*80}")
    logger.info(f"INCOMING REQUEST")
    logger.info(f"{'='*80}")
    logger.info(f"API Path: {event.get('apiPath', 'UNKNOWN')}")
    logger.info(f"HTTP Method: {event.get('httpMethod', 'UNKNOWN')}")
    logger.info(f"Action Group: {event.get('actionGroup', 'UNKNOWN')}")
    logger.info(f"Parameters: {json.dumps(parameters, indent=2)}")

def log_response(status_code: int, response_data: Dict[str, Any]) -> None:
    logger.info(f"{'='*80}")
    logger.info(f"OUTGOING RESPONSE - Status: {status_code}")
    logger.info(f"{'='*80}")
    logger.info(f"Response Data: {json.dumps(response_data, indent=2)[:500]}...")

def log_api_call(api_name: str, endpoint: str, status: str = "START") -> None:
    logger.info(f"[{api_name}] {status}: {endpoint}")

def log_error(error_type: str, error_msg: str, context: str = "", exc: Exception = None) -> None:
    logger.error(f"{'*'*80}")
    logger.error(f"ERROR TYPE: {error_type}")
    logger.error(f"MESSAGE: {error_msg}")
    if context: logger.error(f"CONTEXT: {context}")
    if exc:
        logger.error(f"EXCEPTION: {type(exc).__name__}: {str(exc)}")
        logger.error(f"TRACEBACK:\n{traceback.format_exc()}")
    logger.error(f"{'*'*80}")

def log_step(step_name: str, details: str = "") -> None:
    logger.info(f"[STEP] {step_name}")
    if details: logger.debug(f"  Details: {details}")

# ---------------------------------------------------------------------------
# HTTP helper
# ---------------------------------------------------------------------------
def _http_get(url: str, headers: dict = None, timeout: int = 15) -> Optional[dict]:
    api_name = url.split('/')[2].split('.')[0]
    log_api_call(api_name, url, "START")
    
    try:
        req = urllib.request.Request(url, headers=headers or {})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            log_api_call(api_name, url, "SUCCESS")
            return data
    except urllib.error.HTTPError as e:
        log_error("HTTP_ERROR", f"HTTP {e.code}", f"URL: {url}", e)
        return None
    except Exception as e:
        log_error("REQUEST_FAILED", str(e), f"URL: {url}", e)
        return None

# ---------------------------------------------------------------------------
# Geocoding (Open-Meteo)
# ---------------------------------------------------------------------------
def _geocode_city(city: str) -> Optional[dict]:
    log_step("GEOCODING_CITY", city)
    params = urllib.parse.urlencode({"name": city, "count": 1, "language": "en", "format": "json"})
    url = f"{OPEN_METEO_GEO}?{params}"
    data = _http_get(url)
    if not data or not data.get("results"):
        log_error("GEOCODING_FAILED", f"No result for {city}")
        return None
    result = data["results"][0]
    logger.info(f"✓ Geocoded '{city}' → {result['latitude']}, {result['longitude']}")
    return result

# ---------------------------------------------------------------------------
# Weather (Open-Meteo)
# ---------------------------------------------------------------------------
WMO_CODES = {
    0: "Clear sky", 1: "Mainly clear", 2: "Partly cloudy", 3: "Overcast",
    45: "Foggy", 61: "Rain", 63: "Moderate rain", 65: "Heavy rain",
    71: "Snow", 95: "Thunderstorm", # ... add more if needed
}

def _fetch_weather(lat: float, lon: float, start_date: str, end_date: str) -> Optional[List[dict]]:
    log_step("FETCH_WEATHER", f"{lat},{lon} {start_date} → {end_date}")
    params = urllib.parse.urlencode({
        "latitude": lat, "longitude": lon,
        "start_date": start_date, "end_date": end_date,
        "daily": "temperature_2m_max,temperature_2m_min,weathercode,precipitation_sum",
        "timezone": "auto"
    })
    url = f"{OPEN_METEO_BASE}?{params}"
    data = _http_get(url)
    if not data or "daily" not in data:
        return None

    daily = data["daily"]
    weather_days = []
    for i, date in enumerate(daily["time"]):
        code = daily["weathercode"][i]
        weather_days.append({
            "date": date,
            "temp_max_c": daily["temperature_2m_max"][i],
            "temp_min_c": daily["temperature_2m_min"][i],
            "condition": WMO_CODES.get(code, f"Weather code {code}"),
            "precipitation_mm": daily["precipitation_sum"][i],
            "indoor_recommended": code in [63, 65, 81, 82, 95, 96, 99]
        })
    return weather_days

# ---------------------------------------------------------------------------
# Foursquare Places Search (preferred)
# ---------------------------------------------------------------------------
INTEREST_CATEGORIES = {
    "culture": "10000,12000,14000",
    "food": "13000",
    "nature": "16000",
    "shopping": "17000",
    "nightlife": "13065,13003",
    "museums": "10027",
}

def _search_foursquare_places(lat: float, lon: float, categories: str = None, limit: int = 20) -> Optional[List[dict]]:
    if not FOURSQUARE_KEY:
        logger.warning("No FOURSQUARE_API_KEY set → skipping Foursquare")
        return None

    log_step("FOURSQUARE_SEARCH", f"{lat},{lon} limit={limit}")
    params = {
        "ll": f"{lat},{lon}",
        "radius": 5000,
        "limit": limit,
        "sort": "RELEVANCE",
        "fields": "fsq_id,name,categories,location,distance,rating"
    }
    if categories:
        params["categories"] = categories

    query = urllib.parse.urlencode(params)
    url = f"{FOURSQUARE_BASE}/search?{query}"
    headers = {"Authorization": FOURSQUARE_KEY, "Accept": "application/json"}

    data = _http_get(url, headers)
    if not data or "results" not in data:
        logger.warning("Foursquare failed or empty")
        return None

    places = []
    for r in data["results"]:
        loc = r.get("location", {})
        places.append({
            "name": r.get("name", "Unknown"),
            "categories": [c.get("name") for c in r.get("categories", [])],
            "address": loc.get("formatted_address", ""),
            "distance_m": r.get("distance", 0),
            "rating": r.get("rating"),
            "lat": loc.get("latitude"),
            "lon": loc.get("longitude"),
            "source": "foursquare"
        })
    logger.info(f"Foursquare returned {len(places)} places")
    return places if places else None

# ---------------------------------------------------------------------------
# GeoNames Wikipedia fallback (attractions via Wikipedia pages)
# ---------------------------------------------------------------------------
def _search_geonames_wikipedia(lat: float, lon: float, radius_km: int = 5, max_rows: int = 20) -> List[dict]:
    if not GEONAMES_USERNAME:
        logger.error("No GEONAMES_USERNAME set → cannot use fallback")
        return []

    log_step("GEONAMES_FALLBACK", f"{lat},{lon} radius={radius_km}km")
    params = urllib.parse.urlencode({
        "lat": lat,
        "lng": lon,
        "radius": radius_km,
        "maxRows": max_rows,
        "username": GEONAMES_USERNAME,
        "lang": "en",
        "type": "json"
    })
    url = f"{GEONAMES_BASE}/findNearbyWikipediaJSON?{params}"
    data = _http_get(url)
    if not data or "geonames" not in data:
        return []

    places = []
    for entry in data["geonames"]:
        if not entry.get("title"):
            continue
        places.append({
            "name": entry.get("title", ""),
            "categories": ["Landmark", "Wikipedia", entry.get("feature", "")],
            "address": entry.get("wikipediaUrl", f"https://{entry.get('lang','en')}.wikipedia.org/wiki/{entry.get('title','')}"),
            "distance_m": float(entry.get("distance", 0)) * 1000,
            "rating": None,
            "lat": float(entry.get("lat", 0)),
            "lon": float(entry.get("lng", 0)),
            "source": "geonames-wikipedia"
        })
    logger.info(f"GeoNames fallback returned {len(places)} items")
    return places

# ---------------------------------------------------------------------------
# Unified POI search with fallback
# ---------------------------------------------------------------------------
def _search_pois(lat: float, lon: float, interests: str = "", limit: int = 20) -> List[dict]:
    interest_list = [i.strip().lower() for i in interests.split(",") if i.strip()]
    category_ids = [INTEREST_CATEGORIES.get(i, "") for i in interest_list]
    categories = ",".join(filter(None, category_ids)) or None

    # Try Foursquare first
    places = _search_foursquare_places(lat, lon, categories, limit)
    if places:
        return places[:limit]

    # Fallback to GeoNames Wikipedia
    logger.info("Falling back to GeoNames Wikipedia for attractions")
    places = _search_geonames_wikipedia(lat, lon, radius_km=10, max_rows=limit)
    return places[:limit]

# ---------------------------------------------------------------------------
# Simple clustering for daily itinerary
# ---------------------------------------------------------------------------
def _haversine_km(lat1, lon1, lat2, lon2) -> float:
    R = 6371
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = math.sin(dlat/2)**2 + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon/2)**2
    return 2 * R * math.asin(math.sqrt(a))

def _cluster_pois(pois: List[dict], max_per_day: int = 5, max_radius_km: float = 3.0) -> List[List[dict]]:
    if not pois:
        return []
    remaining = sorted(pois, key=lambda p: p.get("distance_m", 999999))
    clusters = []
    while remaining:
        seed = remaining.pop(0)
        cluster = [seed]
        still_remaining = []
        for poi in remaining:
            if len(cluster) >= max_per_day:
                still_remaining.append(poi)
                continue
            dist = _haversine_km(seed["lat"], seed["lon"], poi["lat"], poi["lon"])
            if dist <= max_radius_km:
                cluster.append(poi)
            else:
                still_remaining.append(poi)
        clusters.append(cluster)
        remaining = still_remaining
    return clusters

# ---------------------------------------------------------------------------
# Handlers
# ---------------------------------------------------------------------------
def handle_search_attractions(event, parameters):
    city = parameters.get("city", "").strip()
    interests = parameters.get("interests", "")
    limit = int(parameters.get("limit", "20"))

    if not city:
        return _build_response(event, 400, {"error": "city is required"})

    geo = _geocode_city(city)
    if not geo:
        return _build_response(event, 503, {"error": "Cannot geocode city", "city": city})

    pois = _search_pois(geo["latitude"], geo["longitude"], interests, limit)

    country = geo.get("country", "Unknown")
    if not pois:
        return _build_response(event, 200, {
            "status": "no_data",
            "city": city,
            "country": country,
            "attractions": [],
            "message": "No attractions found. Try again later or check API keys."
        })

    return _build_response(event, 200, {
        "status": "success",
        "city": geo.get("name", city),
        "country": country,
        "attractions_count": len(pois),
        "attractions": pois
    })


def handle_generate_itinerary(event, parameters):
    city = parameters.get("city", "").strip()
    start_date = parameters.get("start_date", "")
    end_date = parameters.get("end_date", "")
    interests = parameters.get("interests", "")

    if not all([city, start_date, end_date]):
        return _build_response(event, 400, {"error": "city, start_date, end_date required"})

    geo = _geocode_city(city)
    if not geo:
        return _build_response(event, 503, {"error": "Cannot geocode city"})

    weather = _fetch_weather(geo["latitude"], geo["longitude"], start_date, end_date)
    if not weather:
        return _build_response(event, 503, {"error": "Cannot fetch weather"})

    pois = _search_pois(geo["latitude"], geo["longitude"], interests, limit=60)

    clusters = _cluster_pois(pois)

    itinerary = []
    for i, day_weather in enumerate(weather):
        day_pois = clusters[i] if i < len(clusters) else []
        day = {
            "day": i + 1,
            "date": day_weather["date"],
            "weather": day_weather,
            "attractions": [{
                "name": p["name"],
                "categories": p["categories"],
                "address": p.get("address", ""),
                "rating": p.get("rating")
            } for p in day_pois]
        }
        if day_weather["indoor_recommended"]:
            day["note"] = "Heavy rain / bad weather expected – prefer indoor activities"
        itinerary.append(day)

    response = {
        "status": "itinerary_generated",
        "city": geo.get("name", city),
        "country": geo.get("country"),
        "start_date": start_date,
        "end_date": end_date,
        "total_days": len(itinerary),
        "attractions_found": len(pois),
        "itinerary": itinerary,
        "data_source": "foursquare+geonames" if pois else "geonames"
    }
    return _build_response(event, 200, response)


def handle_daily_weather(event, parameters):
    city = parameters.get("city", "")
    start_date = parameters.get("start_date", "")
    end_date = parameters.get("end_date", start_date)

    if not all([city, start_date]):
        return _build_response(event, 400, {"error": "city and start_date required"})

    geo = _geocode_city(city)
    if not geo:
        return _build_response(event, 503, {"error": "Cannot geocode city"})

    weather = _fetch_weather(geo["latitude"], geo["longitude"], start_date, end_date)
    if not weather:
        return _build_response(event, 503, {"error": "Cannot fetch weather"})

    return _build_response(event, 200, {
        "status": "success",
        "city": geo.get("name", city),
        "country": geo.get("country"),
        "weather_forecast": weather
    })


# ---------------------------------------------------------------------------
# Bedrock response builder
# ---------------------------------------------------------------------------
def _build_response(event, status_code: int, body_dict: dict):
    log_response(status_code, body_dict)
    return {
        "messageVersion": "1.0",
        "response": {
            "actionGroup": event["actionGroup"],
            "apiPath": event["apiPath"],
            "httpMethod": event["httpMethod"],
            "httpStatusCode": status_code,
            "responseBody": {"application/json": {"body": json.dumps(body_dict)}},
        },
        "sessionAttributes": event.get("sessionAttributes", {}),
        "promptSessionAttributes": event.get("promptSessionAttributes", {}),
    }


ROUTE_MAP = {
    "/search-attractions": handle_search_attractions,
    "/generate-itinerary": handle_generate_itinerary,
    "/get-daily-weather": handle_daily_weather,
}


def lambda_handler(event, context):
    logger.info(f"\n{'#'*80}\n# NEW REQUEST - {datetime.datetime.utcnow().isoformat()}\n{'#'*80}")
    
    api_path = event.get("apiPath", "")
    params = event.get("parameters", {})
    if isinstance(params, list):
        params = {p["name"]: p.get("value", "") for p in params}

    handler = ROUTE_MAP.get(api_path)
    if not handler:
        return _build_response(event, 404, {"error": f"Unknown path: {api_path}"})

    try:
        return handler(event, params)
    except Exception as exc:
        log_error("HANDLER_CRASH", str(exc), f"Path: {api_path}", exc)
        return _build_response(event, 500, {"error": "Internal error", "message": "Please check logs"})