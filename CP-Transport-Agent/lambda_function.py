import json
import math
import urllib.request
import urllib.parse
import os
import time
import logging
import sys


# ---------------------------------------------------------------------------
# Logging setup
# ---------------------------------------------------------------------------
LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO").upper()

logging.basicConfig(
    level=LOG_LEVEL,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    stream=sys.stdout,
)

logger = logging.getLogger("transport-agent")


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
    logger.debug("HTTP GET start: url=%s", url)
    start = time.perf_counter()

    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            elapsed = (time.perf_counter() - start) * 1000
            logger.info("HTTP GET success: url=%s elapsed_ms=%.2f size=%d", url, elapsed, len(raw))
            return json.loads(raw)
    except Exception as exc:
        elapsed = (time.perf_counter() - start) * 1000
        logger.exception("HTTP GET failed: url=%s elapsed_ms=%.2f error=%s", url, elapsed, exc)
        raise


# ---------------------------------------------------------------------------
# Geocoder (Open-Meteo – free, no key)
# ---------------------------------------------------------------------------
OPEN_METEO_GEO = "https://geocoding-api.open-meteo.com/v1/search"


def _geocode(place: str) -> dict | None:
    logger.info("Geocoding start: place=%s", place)
    start = time.perf_counter()

    params = urllib.parse.urlencode({"name": place, "count": 1, "language": "en", "format": "json"})
    try:
        data = _http_get(f"{OPEN_METEO_GEO}?{params}")
        results = data.get("results", [])
        elapsed = (time.perf_counter() - start) * 1000

        if not results:
            logger.warning("Geocoding no results: place=%s elapsed_ms=%.2f", place, elapsed)
            return None

        logger.info("Geocoding success: place=%s elapsed_ms=%.2f", place, elapsed)
        logger.debug("Geocoding result: %s", results[0])
        return results[0]
    except Exception:
        elapsed = (time.perf_counter() - start) * 1000
        logger.exception("Geocoding failed: place=%s elapsed_ms=%.2f", place, elapsed)
        return None


# ---------------------------------------------------------------------------
# OSRM integration (no API key – demo server)
# ---------------------------------------------------------------------------
OSRM_BASE = "https://router.project-osrm.org/route/v1"


def _osrm_route(origin_lon: float, origin_lat: float,
                dest_lon: float, dest_lat: float, profile: str = "car") -> dict:
    logger.info(
        "OSRM route start: profile=%s origin=(%s,%s) dest=(%s,%s)",
        profile, origin_lat, origin_lon, dest_lat, dest_lon
    )
    start = time.perf_counter()

    coords = f"{origin_lon},{origin_lat};{dest_lon},{dest_lat}"
    params = urllib.parse.urlencode({
        "steps": "true",
        "overview": "simplified",
        "geometries": "polyline",
        "annotations": "distance,duration",
    })
    url = f"{OSRM_BASE}/{profile}/{coords}?{params}"

    try:
        data = _http_get(url)
        routes = data.get("routes", [])

        if not routes:
            elapsed = (time.perf_counter() - start) * 1000
            logger.warning("OSRM no route found: elapsed_ms=%.2f url=%s", elapsed, url)
            return {"error": "No route found."}

        route = routes[0]
        elapsed = (time.perf_counter() - start) * 1000

        logger.info(
            "OSRM route success: distance_m=%.1f duration_s=%.1f elapsed_ms=%.2f",
            route.get("distance", 0), route.get("duration", 0), elapsed
        )

        steps = []
        for step in route.get("legs", [{}])[0].get("steps", []):
            maneuver = step.get("maneuver", {})
            steps.append({
                "instruction": maneuver.get("instruction", ""),
                "type": maneuver.get("type", ""),
                "distance_m": round(step.get("distance", 0), 1),
                "duration_s": round(step.get("duration", 0), 1),
            })

        return {
            "profile": profile,
            "distance_m": round(route.get("distance", 0), 1),
            "duration_s": round(route.get("duration", 0), 1),
            "geometry": route.get("geometry", ""),
            "steps": steps,
            "timing_ms": round(elapsed, 2),
        }

    except Exception as exc:
        elapsed = (time.perf_counter() - start) * 1000
        logger.exception("OSRM routing failed: elapsed_ms=%.2f", elapsed)
        return {"error": str(exc)}


# ---------------------------------------------------------------------------
# OpenRouteService helpers (free tier – 1 500 req/day)
# ---------------------------------------------------------------------------
ORS_KEY = os.environ.get("ORS_API_KEY", "<YOUR_ORS_API_KEY>")
ORS_BASE = "https://api.openrouteservice.org/v2"

ORS_PROFILES = {
    "car": "driving-car",
    "bike": "cycling-regular",
    "walk": "foot-walking",
    "truck": "driving-hgv",
}


def _ors_route(origin_lon: float, origin_lat: float,
               dest_lon: float, dest_lat: float, mode: str = "car") -> dict:
    logger.info("ORS route start: mode=%s", mode)
    start = time.perf_counter()

    profile = ORS_PROFILES.get(mode, "driving-car")
    params = urllib.parse.urlencode({
        "api_key": ORS_KEY,
        "coordinates": f"{origin_lon},{origin_lat}|{dest_lon},{dest_lat}",
        "profile": profile,
        "format": "json",
    })
    url = f"{ORS_BASE}/directions/{profile}?{params}"

    try:
        data = _http_get(url)
        routes = data.get("routes", [])
        elapsed = (time.perf_counter() - start) * 1000

        if not routes:
            logger.warning("ORS no route found: elapsed_ms=%.2f", elapsed)
            return {"error": "No route from ORS."}

        r = routes[0]
        summary = r.get("summary", {})

        logger.info(
            "ORS route success: distance_m=%.1f duration_s=%.1f elapsed_ms=%.2f",
            summary.get("distance", 0), summary.get("duration", 0), elapsed
        )

        return {
            "profile": mode,
            "distance_m": round(summary.get("distance", 0), 1),
            "duration_s": round(summary.get("duration", 0), 1),
            "geometry": r.get("geometry", ""),
            "timing_ms": round(elapsed, 2),
        }
    except Exception:
        elapsed = (time.perf_counter() - start) * 1000
        logger.exception("ORS routing failed: elapsed_ms=%.2f", elapsed)
        return {"error": "ORS request failed"}


# ---------------------------------------------------------------------------
# Cost estimation
# ---------------------------------------------------------------------------
COST_PER_KM = {
    "car": 0.18,
    "taxi": 2.50,
    "bike": 0.00,
    "walk": 0.00,
    "bus": 0.12,
    "tram": 0.10,
    "metro": 0.08,
}


def _estimate_cost(distance_km: float, mode: str) -> float:
    return round(distance_km * COST_PER_KM.get(mode, 0.15), 2)


# ---------------------------------------------------------------------------
# Curated tips
# ---------------------------------------------------------------------------
TRANSPORT_TIPS = {
    "default": [
        "Download Google Maps offline for the city before you arrive.",
        "Public transport cards / day passes usually save money.",
        "Ride-sharing apps are widely available in most cities.",
        "Walking is free – use it for short distances and to explore neighbourhoods.",
    ],
}


def _get_tips(city: str) -> list[str]:
    return TRANSPORT_TIPS.get(city.lower(), TRANSPORT_TIPS["default"])


# ---------------------------------------------------------------------------
# Handlers
# ---------------------------------------------------------------------------
def handle_get_route(event, parameters):
    logger.info("handle_get_route start: parameters=%s", parameters)
    start = time.perf_counter()

    origin = parameters.get("origin", "")
    destination = parameters.get("destination", "")
    mode = parameters.get("mode", "car")

    if not origin or not destination:
        return _build_response(event, 400, {"error": "origin and destination are required."})

    def _resolve(place):
        if "," in place:
            parts = place.split(",")
            try:
                return float(parts[0]), float(parts[1])
            except ValueError:
                pass
        geo = _geocode(place)
        if geo:
            return geo["latitude"], geo["longitude"]
        return None, None

    o_lat, o_lon = _resolve(origin)
    d_lat, d_lon = _resolve(destination)

    if o_lat is None or d_lat is None:
        return _build_response(event, 404, {"error": "Could not resolve one or both locations."})

    osrm_profile_map = {"car": "car", "bike": "bike", "walk": "foot", "taxi": "car", "bus": "car"}
    osrm_profile = osrm_profile_map.get(mode, "car")

    route = _osrm_route(o_lon, o_lat, d_lon, d_lat, profile=osrm_profile)

    if "error" in route:
        return _build_response(event, 500, route)

    distance_km = route["distance_m"] / 1000
    route["cost_usd"] = _estimate_cost(distance_km, mode)
    route["distance_km"] = round(distance_km, 2)
    route["duration_min"] = round(route["duration_s"] / 60, 1)

    elapsed = (time.perf_counter() - start) * 1000
    logger.info("handle_get_route success: elapsed_ms=%.2f", elapsed)

    return _build_response(event, 200, {
        "status": "route_found",
        "origin": origin,
        "destination": destination,
        "mode": mode,
        "route": route,
        "timing_ms": round(elapsed, 2),
    })


def handle_transport_tips(event, parameters):
    city = parameters.get("city", "")
    if not city:
        return _build_response(event, 400, {"error": "city is required."})

    tips = _get_tips(city)
    return _build_response(event, 200, {"city": city, "tips": tips})


# ---------------------------------------------------------------------------
# Main entry-point
# ---------------------------------------------------------------------------
ROUTE_MAP = {
    "/get-route": handle_get_route,
    "/get-local-transport-tips": handle_transport_tips,
}


def lambda_handler(event, context):
    request_start = time.perf_counter()

    logger.info("Incoming request: apiPath=%s", event.get("apiPath"))
    logger.debug("Full event: %s", json.dumps(event))

    api_path = event.get("apiPath", "")
    parameters = event.get("parameters", {})

    if isinstance(parameters, list):
        parameters = {p["name"]: p.get("value", "") for p in parameters}

    handler = ROUTE_MAP.get(api_path)
    if handler is None:
        logger.error("Unknown API path: %s", api_path)
        return _build_response(event, 404, {"error": f"Unknown path: {api_path}"})

    try:
        result = handler(event, parameters)
        elapsed = (time.perf_counter() - request_start) * 1000
        logger.info("Request completed: apiPath=%s total_elapsed_ms=%.2f", api_path, elapsed)
        return result
    except Exception:
        elapsed = (time.perf_counter() - request_start) * 1000
        logger.exception("Unhandled exception: total_elapsed_ms=%.2f", elapsed)
        return _build_response(event, 500, {"error": "Internal server error"})
