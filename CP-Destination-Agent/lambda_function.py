"""
AWS Lambda Function — GeoNames City Lookup
-------------------------------------------
Invoked by Amazon Bedrock Agent via an Action Group.
Response structure mirrors the exact working reference pattern:
  {
      "messageVersion": "1.0",
      "response": {
          "actionGroup": ...,
          "apiPath": ...,
          "httpMethod": ...,
          "httpStatusCode": 200,
          "responseBody": {
              "application/json": {
                  "body": json.dumps(...)   <-- string, not dict
              }
          }
      },
      "sessionAttributes": ...,
      "promptSessionAttributes": ...
  }
"""

import json
import logging
import time
import urllib.request
import urllib.parse
import urllib.error
import traceback

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
logger = logging.getLogger()
logger.setLevel(logging.DEBUG)

handler = logging.StreamHandler()
handler.setLevel(logging.DEBUG)
formatter = logging.Formatter(
    "[%(asctime)s] %(levelname)s | %(funcName)s | %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%S"
)
handler.setFormatter(formatter)
if not logger.handlers:
    logger.addHandler(handler)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
GEONAMES_BASE_URL = "http://api.geonames.org/searchJSON"
GEONAMES_USERNAME = "<your-username-here>"   # <-- REPLACE with your GeoNames username
DEFAULT_MAX_ROWS  = 10
FEATURE_CLASS     = "P"
HTTP_TIMEOUT_SEC  = 15


# ---------------------------------------------------------------------------
# Extract city from Bedrock's nested properties list
# ---------------------------------------------------------------------------
def _extract_city(event: dict) -> str:
    """
    Bedrock sends parameters as:
        event["requestBody"]["content"]["application/json"]["properties"]
            -> [{"name": "city", "type": "string", "value": "Mumbai"}]

    Also supports flat {"city": "..."} for direct Lambda console testing.
    """
    logger.debug("Extracting city from event ...")

    # -- Path 1: Bedrock Agent envelope ---------------------------------------
    try:
        properties = (
            event
            .get("requestBody", {})
            .get("content", {})
            .get("application/json", {})
            .get("properties", [])
        )
        logger.debug("Properties list -> %s", json.dumps(properties))

        for prop in properties:
            if prop.get("name") == "city":
                city = prop.get("value", "").strip()
                logger.info("City extracted (Bedrock envelope) -> '%s'", city)
                return city

        logger.warning("'city' not found in properties list.")

    except Exception as e:
        logger.warning("Bedrock envelope parse error -> %s", e)

    # -- Path 2: flat key (direct Lambda console test) ------------------------
    city = event.get("city", "").strip()
    if city:
        logger.info("City extracted (flat key) -> '%s'", city)
        return city

    logger.warning("City could not be extracted from any path.")
    return ""


# ---------------------------------------------------------------------------
# Build GeoNames URL
# ---------------------------------------------------------------------------
def _build_url(city_name: str) -> str:
    params = {
        "q":            city_name,
        "maxRows":      str(DEFAULT_MAX_ROWS),
        "featureClass": FEATURE_CLASS,
        "username":     GEONAMES_USERNAME,
        "type":         "json",
    }
    url = f"{GEONAMES_BASE_URL}?{urllib.parse.urlencode(params)}"
    logger.debug("GeoNames URL -> %s", url)
    return url


# ---------------------------------------------------------------------------
# HTTP GET to GeoNames
# ---------------------------------------------------------------------------
def _call_geonames(url: str) -> dict:
    logger.info("Calling GeoNames API ...")
    start = time.time()

    try:
        req = urllib.request.Request(url, headers={"User-Agent": "AWSLambda/GeoNames"})
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_SEC) as resp:
            status   = resp.getcode()
            raw_body = resp.read().decode("utf-8")
            duration = round(time.time() - start, 3)

            logger.info("GeoNames response | status=%d | length=%d | duration=%.3fs",
                        status, len(raw_body), duration)
            logger.debug("Raw body:\n%s", raw_body)

            data = json.loads(raw_body)

            # GeoNames can return 200 with an error object inside
            if "status" in data:
                logger.error("GeoNames error object -> %s", json.dumps(data["status"]))

            return data

    except urllib.error.HTTPError as e:
        logger.error("HTTPError | code=%d | reason=%s", e.code, e.reason)
        raise
    except urllib.error.URLError as e:
        logger.error("URLError -> %s", e.reason)
        raise
    except json.JSONDecodeError as e:
        logger.error("JSON decode error -> %s", e)
        raise


# ---------------------------------------------------------------------------
# Format the hits into a clean list
# ---------------------------------------------------------------------------
def _format_results(geonames_data: dict) -> list:
    hits = geonames_data.get("geonames", [])
    logger.info("Total hits from GeoNames -> %d", len(hits))

    results = []
    for idx, place in enumerate(hits):
        entry = {
            "rank":            idx + 1,
            "name":            place.get("name"),
            "toponymName":     place.get("toponymName"),
            "countryName":     place.get("countryName"),
            "countryCode":     place.get("countryCode"),
            "adminName1":      place.get("adminName1"),
            "adminCode1":      place.get("adminCode1"),
            "population":      place.get("population"),
            "latitude":        place.get("lat"),
            "longitude":       place.get("lng"),
            "geonameId":       place.get("geonameId"),
            "featureClass":    place.get("fcl"),
            "featureCode":     place.get("fcode"),
            "featureCodeName": place.get("fcodeName"),
        }
        results.append(entry)
        logger.debug("Hit #%d -> %s, %s (pop=%s)",
                     idx + 1, entry["name"], entry["countryName"], entry["population"])

    return results


# ---------------------------------------------------------------------------
# Build the EXACT response envelope Bedrock expects
# ---------------------------------------------------------------------------
def _build_bedrock_response(event: dict, status_code: int, body_dict: dict) -> dict:
    """
    Mirrors the working reference structure exactly:

        {
            "messageVersion": "1.0",
            "response": {
                "actionGroup":      <echoed>,
                "apiPath":          <echoed>,
                "httpMethod":       <echoed>,
                "httpStatusCode":   <int>,
                "responseBody": {
                    "application/json": {
                        "body": <json.dumps(dict)>   <- must be a STRING
                    }
                }
            },
            "sessionAttributes":       <echoed>,
            "promptSessionAttributes": <echoed>
        }
    """
    response_body = {
        "application/json": {
            "body": json.dumps(body_dict)          # json.dumps -> STRING
        }
    }

    action_response = {
        "actionGroup":    event["actionGroup"],
        "apiPath":        event["apiPath"],
        "httpMethod":     event["httpMethod"],
        "httpStatusCode": status_code,
        "responseBody":   response_body,
    }

    session_attributes         = event.get("sessionAttributes", {})
    prompt_session_attributes  = event.get("promptSessionAttributes", {})

    final = {
        "messageVersion":          "1.0",
        "response":                action_response,
        "sessionAttributes":       session_attributes,
        "promptSessionAttributes": prompt_session_attributes,
    }

    logger.debug("Final Bedrock response:\n%s", json.dumps(final, indent=2))
    return final


# ---------------------------------------------------------------------------
# Lambda Handler
# ---------------------------------------------------------------------------
def lambda_handler(event, context):
    logger.info("========== Lambda Invocation START ==========")
    logger.info("Context | function=%s | memory_mb=%s | request_id=%s",
                context.function_name,
                context.memory_limit_in_mb,
                context.aws_request_id)
    logger.debug("Raw event:\n%s", json.dumps(event, indent=2))

    # ---- extract city -----------------------------------------------------
    city_name = _extract_city(event)

    if not city_name:
        logger.warning("City name is empty -- returning 400.")
        return _build_bedrock_response(event, 400, {
            "error": "city parameter is required. Please provide a city name."
        })

    # ---- call GeoNames ----------------------------------------------------
    try:
        url          = _build_url(city_name)
        geonames_raw = _call_geonames(url)
        results      = _format_results(geonames_raw)

        body = {
            "city":         city_name,
            "totalResults": len(results),
            "results":      results,
        }

        logger.info("Returning %d results for '%s'", len(results), city_name)
        logger.info("========== Lambda Invocation END (SUCCESS) ==========")
        return _build_bedrock_response(event, 200, body)

    # ---- error ------------------------------------------------------------
    except Exception as exc:
        logger.error("Unhandled exception -> %s", exc)
        logger.error("Traceback:\n%s", traceback.format_exc())
        logger.info("========== Lambda Invocation END (FAILURE) ==========")
        return _build_bedrock_response(event, 500, {
            "error":  "Failed to fetch data from GeoNames.",
            "detail": str(exc)
        })