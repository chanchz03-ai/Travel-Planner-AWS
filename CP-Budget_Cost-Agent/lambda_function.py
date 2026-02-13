import datetime
import json
import urllib.request
import urllib.parse
import os
import logging
import traceback

# ---------------------------------------------------------------------------
# Logging Configuration
# ---------------------------------------------------------------------------
logger = logging.getLogger()
logger.setLevel(logging.DEBUG)

if logger.handlers:
    for handler in logger.handlers:
        logger.removeHandler(handler)

handler = logging.StreamHandler()
handler.setLevel(logging.DEBUG)
formatter = logging.Formatter(
    "[%(asctime)s] %(levelname)s | %(funcName)s | %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%S"
)
handler.setFormatter(formatter)
logger.addHandler(handler)

# ---------------------------------------------------------------------------
# Config: FlightAPI.io
# ---------------------------------------------------------------------------
FLIGHTAPI_KEY = os.environ.get("FLIGHTAPI_KEY", "")
FLIGHTAPI_BASE = "https://api.flightapi.io"

logger.debug(f"FlightAPI Key configured: {'Yes' if FLIGHTAPI_KEY else 'No'}")
logger.debug(f"FlightAPI Base URL: {FLIGHTAPI_BASE}")

def _build_response(event, status_code, body_dict):
    """Build a properly formatted Bedrock Agent action group response."""
    logger.debug(
        f"Building Bedrock response | status_code={status_code} | body_keys={list(body_dict.keys())}"
    )
    
    response_body = {
        "application/json": {
            "body": json.dumps(body_dict)
        }
    }
    
    response = {
        "messageVersion": "1.0",
        "response": {
            "actionGroup": event.get("actionGroup"),
            "apiPath": event.get("apiPath"),
            "httpMethod": event.get("httpMethod"),
            "httpStatusCode": status_code,
            "responseBody": response_body,
        },
        "sessionAttributes": event.get("sessionAttributes", {}),
        "promptSessionAttributes": event.get("promptSessionAttributes", {}),
    }
    
    logger.debug(f"Response built successfully | statusCode={status_code}")
    return response

def _http_get(url: str) -> dict:
    """Execute HTTP GET request to FlightAPI.io endpoint."""
    logger.info(f"HTTP GET request | url={url[:100]}...")
    logger.debug(f"Full URL: {url}")
    
    try:
        req = urllib.request.Request(url)
        req.add_header("User-Agent", "AWS-Lambda-FlightSearch/1.0")
        
        logger.debug("Sending request with timeout=30s")
        with urllib.request.urlopen(req, timeout=30) as resp:
            http_status = resp.status
            logger.debug(f"HTTP response received | status_code={http_status}")
            
            raw = resp.read().decode("utf-8")
            logger.debug(f"Response size: {len(raw)} bytes")
            
            if len(raw) > 2000:
                logger.debug(f"Response preview (first 2000 chars): {raw[:2000]}")
            else:
                logger.debug(f"Full response: {raw}")
            
            parsed = json.loads(raw)
            logger.debug(f"JSON parsed successfully | root_keys={list(parsed.keys()) if isinstance(parsed, dict) else 'array'}")
            
            return parsed
            
    except urllib.error.HTTPError as http_err:
        logger.error(f"HTTP Error: {http_err.code} | {http_err.reason}")
        raise
    except json.JSONDecodeError as json_err:
        logger.error(f"JSON Parse Error: {str(json_err)}")
        raise
    except Exception as e:
        logger.error(f"HTTP GET failed | error={str(e)}")
        logger.error(f"Traceback: {traceback.format_exc()}")
        raise

def _search_flights_flightapi(origin: str, destination: str, departure_date: str,
                              return_date: str = None, passengers: int = 1,
                              cabin_class: str = "economy") -> dict:
    """Search for flights using FlightAPI.io."""
    logger.info(
        f"Flight search initiated | origin={origin} | destination={destination} | "
        f"departure={departure_date} | return={return_date} | passengers={passengers} | cabin={cabin_class}"
    )

    if not FLIGHTAPI_KEY:
        logger.error("FLIGHTAPI_KEY environment variable not configured")
        return {
            "error": "FLIGHTAPI_KEY not configured",
            "suggestion": "Set FLIGHTAPI_KEY in Lambda environment variables",
            "status": "configuration_error"
        }

    if not all([origin, destination, departure_date]):
        logger.error(f"Invalid parameters | origin={origin} | destination={destination} | departure={departure_date}")
        return {
            "error": "origin, destination, and departure_date are required",
            "status": "invalid_parameters"
        }

    try:
        datetime.datetime.strptime(departure_date, "%Y-%m-%d")
        logger.debug(f"Departure date validated: {departure_date}")
        
        if return_date:
            datetime.datetime.strptime(return_date, "%Y-%m-%d")
            logger.debug(f"Return date validated: {return_date}")
    except ValueError as ve:
        logger.error(f"Invalid date format | error={str(ve)}")
        return {
            "error": "Dates must be in YYYY-MM-DD format",
            "status": "invalid_date_format"
        }

    adults = passengers
    children = 0
    infants = 0
    currency = "USD"

    logger.debug(f"API parameters normalized | adults={adults} | children={children} | infants={infants} | currency={currency}")

    try:
        if return_date:
            logger.debug("Building round-trip endpoint URL")
            path = f"/roundtrip/{FLIGHTAPI_KEY}/{origin.upper()}/{destination.upper()}/{departure_date}/{return_date}/{adults}/{children}/{infants}/{cabin_class.lower()}/{currency}"
            trip_type = "roundtrip"
        else:
            logger.debug("Building one-way endpoint URL")
            path = f"/onewaytrip/{FLIGHTAPI_KEY}/{origin.upper()}/{destination.upper()}/{departure_date}/{adults}/{children}/{infants}/{cabin_class.lower()}/{currency}"
            trip_type = "oneway"

        url = FLIGHTAPI_BASE + path
        logger.info(f"Calling FlightAPI endpoint | type={trip_type} | url_masked={FLIGHTAPI_BASE}{path.replace(FLIGHTAPI_KEY, 'XXX')}")

        api_response = _http_get(url)
        logger.info(f"FlightAPI returned successfully | response_type={type(api_response).__name__}")

        if isinstance(api_response, dict):
            logger.debug(f"Response keys: {list(api_response.keys())}")

        # Extract itineraries
        itineraries = api_response.get("itineraries", [])
        legs = api_response.get("legs", [])
        segments = api_response.get("segments", [])
        places = api_response.get("places", [])
        carriers_data = api_response.get("carriers", [])
        
        logger.info(f"Itineraries extracted | count={len(itineraries)} | legs={len(legs)} | segments={len(segments)}")

        # Build lookup maps for legs and segments
        legs_map = {leg.get("id"): leg for leg in legs}
        segments_map = {seg.get("id"): seg for seg in segments}
        places_map = {place.get("id"): place for place in places}
        carriers_map = {carrier.get("id"): carrier for carrier in carriers_data}
        
        logger.debug(f"Built lookup maps | legs={len(legs_map)} | segments={len(segments_map)} | places={len(places_map)} | carriers={len(carriers_map)}")

        flights = []
        for idx, itinerary in enumerate(itineraries[:10]):
            try:
                logger.debug(f"Parsing itinerary {idx} | keys={list(itinerary.keys()) if isinstance(itinerary, dict) else 'N/A'}")
                
                # Extract price from pricing_options or cheapest_price
                price = 0
                if "pricing_options" in itinerary and isinstance(itinerary["pricing_options"], list):
                    if len(itinerary["pricing_options"]) > 0:
                        first_pricing = itinerary["pricing_options"][0]
                        if isinstance(first_pricing, dict):
                            price_obj = first_pricing.get("price", {})
                            if isinstance(price_obj, dict):
                                price = price_obj.get("amount", 0)
                            else:
                                price = price_obj
                
                # Fallback to cheapest_price if available
                if price == 0:
                    cheapest = itinerary.get("cheapest_price", {})
                    if isinstance(cheapest, dict):
                        price = cheapest.get("amount", 0)
                    else:
                        price = cheapest
                
                logger.debug(f"Itinerary {idx} price: {price}")

                # Extract leg information
                leg_ids = itinerary.get("leg_ids", [])
                outbound_leg = None
                inbound_leg = None
                
                if isinstance(leg_ids, list) and len(leg_ids) > 0:
                    outbound_leg = legs_map.get(leg_ids[0])
                    if len(leg_ids) > 1:
                        inbound_leg = legs_map.get(leg_ids[1])
                
                logger.debug(f"Itinerary {idx} legs | outbound={outbound_leg is not None} | inbound={inbound_leg is not None}")

                # Extract segment details from legs
                outbound_info = _extract_leg_info(outbound_leg, segments_map, places_map, carriers_map)
                inbound_info = _extract_leg_info(inbound_leg, segments_map, places_map, carriers_map) if inbound_leg else None

                flight_offer = {
                    "id": itinerary.get("id", f"offer_{idx}"),
                    "price": {
                        "total": price,
                        "currency": currency
                    },
                    "outbound": outbound_info,
                    "inbound": inbound_info if return_date else None,
                    "itinerary_token": itinerary.get("itinerary_token"),
                    "cheapest_price": itinerary.get("cheapest_price"),
                    "score": itinerary.get("score")
                }
                
                flights.append(flight_offer)
                logger.debug(f"Itinerary {idx} parsed successfully | price={price} | has_outbound={outbound_info is not None}")

            except Exception as parse_err:
                logger.warning(f"Error parsing itinerary {idx} | error={str(parse_err)}")
                logger.warning(f"Traceback: {traceback.format_exc()}")
                continue

        logger.info(f"Flight parsing complete | total_offers={len(flights)}")

        if not flights:
            logger.warning("No flights parsed from API response")

        return {
            "status": "success",
            "flights": flights,
            "count": len(flights),
            "search_params": {
                "origin": origin.upper(),
                "destination": destination.upper(),
                "departure_date": departure_date,
                "return_date": return_date,
                "passengers": passengers,
                "cabin_class": cabin_class,
                "trip_type": trip_type
            },
            "debug_info": {
                "total_itineraries_in_response": len(itineraries),
                "legs_count": len(legs),
                "segments_count": len(segments)
            }
        }

    except urllib.error.HTTPError as http_err:
        if http_err.code == 404:
            logger.warning(f"No flights found (404)")
            return {
                "error": "No flights found for the specified route and date",
                "status": "no_flights_found",
                "http_status": 404
            }
        elif http_err.code == 410:
            logger.warning(f"Request timeout (410) from FlightAPI")
            return {
                "error": "Request timeout from FlightAPI - please try again",
                "status": "api_timeout",
                "http_status": 410
            }
        elif http_err.code == 429:
            logger.error(f"Rate limit exceeded (429) from FlightAPI")
            return {
                "error": "API rate limit exceeded - please try again later",
                "status": "rate_limited",
                "http_status": 429
            }
        else:
            logger.error(f"FlightAPI HTTP error | code={http_err.code} | reason={http_err.reason}")
            return {
                "error": f"FlightAPI returned error {http_err.code}",
                "status": "api_error",
                "http_status": http_err.code
            }

    except Exception as exc:
        logger.error(f"Flight search failed | error={str(exc)}")
        logger.error(f"Traceback:\n{traceback.format_exc()}")
        return {
            "error": f"Flight search failed: {str(exc)}",
            "suggestion": "Check CloudWatch logs for detailed error information",
            "status": "internal_error"
        }

def _extract_leg_info(leg, segments_map, places_map, carriers_map):
    """Extract flight information from a leg object."""
    if not leg:
        return None
    
    try:
        segment_ids = leg.get("segment_ids", [])
        departure_id = leg.get("departure_place_id")
        arrival_id = leg.get("arrival_place_id")
        
        departure_place = places_map.get(departure_id, {}) if departure_id else {}
        arrival_place = places_map.get(arrival_id, {}) if arrival_id else {}
        
        # Get first segment for carrier and timing info
        first_segment = None
        if segment_ids and len(segment_ids) > 0:
            first_segment = segments_map.get(segment_ids[0])
        
        carrier_info = {}
        if first_segment:
            carrier_id = first_segment.get("operating_carrier_id")
            if carrier_id:
                carrier_data = carriers_map.get(carrier_id, {})
                carrier_info = {
                    "code": carrier_data.get("code"),
                    "name": carrier_data.get("name"),
                    "id": carrier_id
                }
        
        departure_time = leg.get("departure_time")
        arrival_time = leg.get("arrival_time")
        duration = leg.get("duration")
        stops = leg.get("stops", 0)
        
        return {
            "departure": departure_time,
            "arrival": arrival_time,
            "departure_place": {
                "id": departure_id,
                "name": departure_place.get("name"),
                "code": departure_place.get("code")
            },
            "arrival_place": {
                "id": arrival_id,
                "name": arrival_place.get("name"),
                "code": arrival_place.get("code")
            },
            "duration_minutes": duration,
            "stops": stops,
            "carrier": carrier_info,
            "segments_count": len(segment_ids)
        }
    except Exception as e:
        logger.warning(f"Error extracting leg info: {str(e)}")
        return None

def handle_search_flights(event, parameters):
    """Handle /search-flights action group request."""
    logger.info("=" * 80)
    logger.info("HANDLE_SEARCH_FLIGHTS: Entry point")
    logger.info("=" * 80)
    logger.debug(f"Raw parameters object: {json.dumps(parameters, indent=2)}")

    origin = parameters.get("origin", "").strip().upper()
    destination = parameters.get("destination", "").strip().upper()
    departure_date = parameters.get("departure_date", "").strip()
    return_date = parameters.get("return_date", "").strip() if parameters.get("return_date") else None
    
    try:
        passengers = int(parameters.get("passengers", "1"))
    except (ValueError, TypeError):
        passengers = 1
        logger.warning("Invalid passengers value, defaulting to 1")
    
    cabin_class = parameters.get("cabin_class", "economy").strip().lower()

    logger.info(
        f"Parameters extracted | origin={origin} | destination={destination} | "
        f"departure_date={departure_date} | return_date={return_date} | "
        f"passengers={passengers} | cabin_class={cabin_class}"
    )

    if not origin or not destination or not departure_date:
        logger.warning(
            f"Missing required parameters | origin_empty={not origin} | "
            f"destination_empty={not destination} | departure_empty={not departure_date}"
        )
        return _build_response(event, 400, {
            "error": "origin, destination, and departure_date are required",
            "status": "missing_parameters",
            "received": {
                "origin": origin or None,
                "destination": destination or None,
                "departure_date": departure_date or None
            }
        })

    logger.info("Calling _search_flights_flightapi function")
    result = _search_flights_flightapi(
        origin, destination, departure_date, return_date,
        passengers, cabin_class
    )

    if "error" in result:
        logger.error(f"Flight search returned error | error={result.get('error')} | status={result.get('status')}")
        http_status = result.get("http_status", 503)
        return _build_response(event, http_status, result)

    logger.info(f"Flight search successful | flights_found={result.get('count', 0)}")
    return _build_response(event, 200, result)

ROUTE_MAP = {
    "/search-flights": handle_search_flights,
}

def lambda_handler(event, context):
    """Main Lambda entry point for Bedrock agent action groups."""
    logger.info("=" * 80)
    logger.info("LAMBDA_HANDLER: Bedrock Agent invoked")
    logger.info("=" * 80)
    logger.debug(f"Event timestamp: {datetime.datetime.now().isoformat()}")
    logger.debug(f"Request ID: {context.aws_request_id if context else 'N/A'}")

    try:
        api_path = event.get("apiPath", "").strip()
        logger.info(f"API path requested: {api_path}")

        parameters = {}
        
        if "parameters" in event and isinstance(event["parameters"], list):
            logger.debug("Extracting parameters from 'parameters' array (legacy)")
            try:
                parameters = {p.get("name", ""): p.get("value", "") for p in event["parameters"]}
                logger.debug(f"Parameters from array: {parameters}")
            except Exception as e:
                logger.warning(f"Error parsing parameters array: {str(e)}")

        if not parameters or len(parameters) == 0:
            logger.debug("Attempting to extract from requestBody (Bedrock format)")
            try:
                request_body = event.get("requestBody", {})
                content = request_body.get("content", {})
                json_content = content.get("application/json", {})
                properties = json_content.get("properties", [])
                
                logger.debug(f"Found {len(properties)} properties in requestBody")
                
                if isinstance(properties, list):
                    parameters = {}
                    for prop in properties:
                        param_name = prop.get("name", "")
                        param_value = prop.get("value", "")
                        logger.debug(f"  Property: {param_name} = {param_value}")
                        parameters[param_name] = param_value
                
                logger.info(f"Extracted {len(parameters)} parameters from requestBody")
                
            except Exception as e:
                logger.warning(f"Error parsing requestBody: {str(e)}")

        logger.info(f"Final extracted parameters: {json.dumps(parameters, indent=2)}")

        handler = ROUTE_MAP.get(api_path)
        if handler is None:
            logger.error(f"Unknown API path: {api_path}")
            return _build_response(event, 404, {
                "error": f"Unknown API path: {api_path}",
                "available_paths": list(ROUTE_MAP.keys()),
                "status": "not_found"
            })

        logger.info(f"Routing to handler: {handler.__name__}")
        return handler(event, parameters)

    except Exception as exc:
        logger.error(f"Unhandled exception in lambda_handler: {str(exc)}")
        logger.error(f"Traceback:\n{traceback.format_exc()}")
        return _build_response(event, 500, {
            "error": f"Internal error: {str(exc)}",
            "suggestion": "Check CloudWatch logs for detailed stack trace",
            "status": "internal_error"
        })
    finally:
        logger.info("=" * 80)
        logger.info("LAMBDA_HANDLER: Execution complete")
        logger.info("=" * 80)