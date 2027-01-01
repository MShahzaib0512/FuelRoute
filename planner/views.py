import json
from decimal import Decimal
from threading import Lock
from time import monotonic
from urllib.parse import urlencode

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import RequestDataTooBig
from django.http import JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_http_methods

from .locations import PlanError, get_coordinates, load_stations
from .routing import (
    TANK_CAPACITY_GALLONS,
    STATION_SEARCH_RADIUS_MILES,
    MILES_PER_GALLON,
    FULL_TANK_RANGE_MILES,
    choose_fuel_stops,
    choose_up_to_two_stops,
    find_nearby_stations,
    get_route,
)

EXAMPLE_TRIP = {"start": "Dallas, TX", "finish": "Chicago, IL"}
_trip_locks = [Lock() for _ in range(32)]


def plan_trip(route, example=False, two_stops=False):
    """
    Build a fuel plan for a driving route.

    Parameters
    ----------
    route : Route
        Road coordinates and driving distances from get_route.
    example : bool, optional
        Use True for the saved Dallas to Chicago trip. Defaults to False.
    two_stops : bool, optional
        Limit purchases to at most two stations.

    Returns
    -------
    dict
        Route geometry, stops, fuel quantities and total cost.

    Raises
    ------
    PlanError
        The route is unavailable or the truck cannot reach the next stop.

    Examples
    --------
    >>> road = get_route((-96.766513, 32.793333), (-87.684939, 41.837045), True)
    >>> plan = plan_trip(road, example=True)
    >>> plan["distance_miles"]
    963.227

    >>> len(plan["stops"])
    4

    >>> plan["total_cost_usd"]
    133.7
    """
    trip_miles = Decimal(str(route.total_miles))

    # Short trips need no stops because the truck starts with a full tank.
    nearby_stations = []
    if trip_miles > FULL_TANK_RANGE_MILES and not (
        two_stops and trip_miles > 3 * FULL_TANK_RANGE_MILES
    ):
        nearby_stations = find_nearby_stations(route, load_stations())

    if two_stops:
        purchases, gallons_left = choose_up_to_two_stops(nearby_stations, trip_miles)
    else:
        purchases, gallons_left = choose_fuel_stops(nearby_stations, trip_miles)

    # Send the map and the list of purchases together.
    stops = []
    gallons_purchased = Decimal(0)
    total_cost = Decimal(0)

    for stop, gallons_bought, purchase_cost, gallons_on_arrival in purchases:
        gallons_purchased += gallons_bought
        total_cost += purchase_cost
        station = stop.station

        # First saved receipt, showing only a few fields from the list.
        # [{"opis_id": 68213, "mile": 42.398, "gallons": 4.23978, "cost_usd": 11.87, ...}]
        stops.append(
            {
                "opis_id": station.id,
                "name": station.name,
                "city": station.city,
                "state": station.state,
                "address": station.address,
                "mile": round(float(stop.mile), 3),
                "route_point": list(stop.coordinates),
                "station_point": list(station.coordinates),
                "location_source": station.source,
                "offset_miles": round(stop.distance_from_road_miles, 2),
                "price_per_gallon": float(station.price_per_gallon),
                "gallons": round(float(gallons_bought), 6),
                "arrival_gallons": round(float(gallons_on_arrival), 6),
                "cost_usd": float(purchase_cost),
            }
        )

    return {
        "distance_miles": round(route.total_miles, 3),
        "mpg": int(MILES_PER_GALLON),
        "range_miles": int(FULL_TANK_RANGE_MILES),
        "initial_gallons": int(TANK_CAPACITY_GALLONS),
        "remaining_gallons": round(float(gallons_left), 6),
        "consumed_gallons": round(float(trip_miles / MILES_PER_GALLON), 6),
        "purchased_gallons": round(float(gallons_purchased), 6),
        "total_cost_usd": float(total_cost),
        "stops": stops,
        "geometry": {"type": "LineString", "coordinates": route.coordinates.tolist()},
        "source": "recorded_osrm" if example else "live_osrm",
        "assumptions": {
            "corridor_miles": STATION_SEARCH_RADIUS_MILES,
            "cost": "En-route purchases only. Starts with a full tank.",
            "locations": "Estimated from city or postal area unless coordinates supplied. Stops are projected onto the route. Access detours excluded.",
        },
    }


@require_GET
def home(request):
    """
    Display the trip planner.

    Parameters
    ----------
    request : HttpRequest
        GET /

    Returns
    -------
    HttpResponse
        HTML page with the trip form and map.

    Examples
    --------
    GET /?example=1 opens the planner with the recorded trip.
    """
    return render(request, "index.html")


def trip_response(request, data, example=False, two_stops=False):
    """
    Validate the locations and reuse a cached plan when available.

    Parameters
    ----------
    request : HttpRequest
        Incoming request used to build the map link.
    data : dict
        Exactly two fields, start and finish.
    example : bool, optional
        Set to True for the recorded trip only.
    two_stops : bool, optional
        Select the limited plan and its matching map link.

    Returns
    -------
    JsonResponse
        A trip plan with map_url, or an error code and message.

    Examples
    --------
    Input
        {"start": "Dallas, TX", "finish": "Dallas, TX"}

    HTTP 400
        {
            "error": "same_location",
            "message": "Start and finish must be different."
        }
    """
    try:
        if not isinstance(data, dict) or set(data) != {"start", "finish"}:
            raise PlanError(
                "invalid_input", "Enter only the start and finish locations."
            )

        start = get_coordinates(data["start"])
        finish = get_coordinates(data["finish"])
        if start == finish:
            raise PlanError("same_location", "Start and finish must be different.")

        # Share one road between both plans, with the same expiry time.
        cache_key = f"road:{example}:{start}:{finish}".replace(" ", "")
        lock_index = hash(cache_key) % len(_trip_locks)
        with _trip_locks[lock_index]:
            trip = cache.get(cache_key)
            if trip is None:
                trip = {
                    "road": get_route(start, finish, example),
                    "expires": monotonic() + settings.CACHE_SECONDS,
                }
            mode = "two_stops" if two_stops else "unlimited"
            if mode not in trip:
                try:
                    trip[mode] = plan_trip(trip["road"], example, two_stops)
                finally:
                    # A failed stop limit still leaves a usable road for /api/route/.
                    cache.set(cache_key, trip, trip["expires"] - monotonic())
            trip_plan = trip[mode]

        # {"start": "Dallas, TX", "finish": "Chicago, IL"} becomes
        # start=Dallas%2C+TX&finish=Chicago%2C+IL.
        query_string = urlencode(
            {
                field: value
                if isinstance(value, str)
                else json.dumps(value, separators=(",", ":"))
                for field, value in data.items()
            }
        )
        map_path = reverse("home") + ("?example=1" if example else "?" + query_string)
        if two_stops:
            map_path += "&max_stops=2"
        return JsonResponse(
            {"map_url": request.build_absolute_uri(map_path), **trip_plan},
            json_dumps_params={"separators": (",", ":")},
        )

    except PlanError as error:
        return JsonResponse(
            {"error": error.code, "message": str(error)}, status=error.status
        )


@require_http_methods(["GET", "POST"])
def route(request, two_stops=False):
    """
    Plan a live trip at /api/route/ or /api/route/two-stops/.

    Parameters
    ----------
    request : HttpRequest
        Supply start and finish as GET parameters or a JSON POST body.
        Each can be a city and state, ZIP string or coordinate object.
        Encode coordinate objects as JSON in GET requests.
    two_stops : bool, optional
        Set by the URL. Both endpoints accept the same request body.

    Returns
    -------
    JsonResponse
        HTTP 200 includes the map link, route, stops and fuel totals.
        HTTP 400, 413 or 415 indicates invalid input, size or content type.
        HTTP 422 means the trip is impossible.
        HTTP 502 to 504 indicates a routing service error.

    Examples
    --------
    GET request
        GET /api/route/?start=Dallas,TX&finish=Chicago,IL

    POST request
        POST /api/route/
        Content-Type: application/json

        {"start": "Dallas, TX", "finish": "Chicago, IL"}

    Selected response fields for a 100-mile trip
        {
            "distance_miles": 100.0,
            "stops": [],
            "total_cost_usd": 0.0
        }
    """
    try:
        if request.method == "POST":
            if request.content_type != "application/json":
                return JsonResponse(
                    {"error": "content_type", "message": "Use application/json."},
                    status=415,
                )
            data = json.loads(request.body)
        else:
            # A coordinate query value becomes a dictionary such as {"lat": 32.78, "lon": -96.8}.
            data = {
                field: json.loads(value) if value.startswith("{") else value
                for field, value in request.GET.items()
            }

    except (ValueError, RecursionError, UnicodeError):
        return JsonResponse(
            {"error": "invalid_json", "message": "Invalid JSON input."}, status=400
        )
    except RequestDataTooBig:
        return JsonResponse(
            {"error": "too_large", "message": "Request exceeds 8 KiB."}, status=413
        )

    return trip_response(request, data, two_stops=two_stops)


@require_GET
def example(request):
    """
    Replay the saved Dallas to Chicago trip without calling OSRM.

    Parameters
    ----------
    request : HttpRequest
        GET /api/example/ with no parameters.

    Returns
    -------
    JsonResponse
        The same fields as a live trip, using recorded road data.

    Examples
    --------
    Selected response fields
        {
            "source": "recorded_osrm",
            "distance_miles": 963.227,
            "total_cost_usd": 133.70
        }
    """
    return trip_response(request, EXAMPLE_TRIP, True)
