"""Get the driving route, find stations along it, then decide how much fuel to buy."""

import gzip
import json
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from http.client import HTTPException
from itertools import combinations
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import numpy as np
import shapely
from django.conf import settings

from .locations import PlanError, Station

# Exact conversion for driving distances from OSRM.
METERS_PER_MILE = 1609.344

# Approximate map distances for the station search.
EQUATOR_MILES_PER_DEGREE = 69.172
LATITUDE_MILES_PER_DEGREE = 69.0
STATION_SEARCH_RADIUS_MILES = 5.0

# The truck starts with a full tank.
MILES_PER_GALLON = Decimal(10)
FULL_TANK_RANGE_MILES = Decimal(500)
TANK_CAPACITY_GALLONS = FULL_TANK_RANGE_MILES / MILES_PER_GALLON
CENT = Decimal("0.01")


@dataclass(frozen=True)
class Route:
    coordinates: np.ndarray
    miles_from_start: np.ndarray

    @property
    def total_miles(self):
        """
        Get the total driving distance.

        Parameters
        ----------
        None

        Returns
        -------
        float
            Miles from the start to the last point.

        Examples
        --------
        >>> road = Route(np.array([[-96, 32], [-95, 33]]), np.array([0, 100]))
        >>> road.total_miles
        100.0
        """
        return float(self.miles_from_start[-1])


def read_route(osrm_response):
    """
    Convert the first OSRM route into points and mile markers.

    Parameters
    ----------
    osrm_response : dict
        OSRM response with road coordinates, total distance and
        distances for each section in meters.

    Returns
    -------
    Route
        The coordinates array stores the road points. The miles_from_start
        array stores the driving distance to each point.

    Raises
    ------
    PlanError
        No route exists or both locations meet at the same road point.
    ValueError
        The routing status, geometry or distances are invalid.

    Examples
    --------
    Section lengths in meters
        [1609.344, 3218.688]

    Mile markers for a total of 4828.032 meters
        [0.0, 1.0, 3.0]
    """
    if osrm_response.get("code") in {"NoRoute", "NoSegment", "NoMatch"}:
        raise PlanError("no_route", "No driving route connects those locations.", 422)
    if osrm_response.get("code") != "Ok":
        raise ValueError("Unexpected routing status")

    route = osrm_response["routes"][0]
    coordinates = np.asarray(route["geometry"]["coordinates"], dtype=float)
    section_lengths_meters = np.asarray(
        route["legs"][0]["annotation"]["distance"], dtype=float
    )
    total_meters = float(route["distance"])

    # Three points A, B, C must have two distances, AB and BC.
    expected_points = section_lengths_meters.size + 1
    if coordinates.shape != (expected_points, 2) or section_lengths_meters.ndim != 1:
        raise ValueError("Road points and section lengths do not match")
    if not np.isfinite(coordinates).all():
        raise ValueError("Invalid road coordinates")
    if not np.isfinite(section_lengths_meters).all() or np.any(
        section_lengths_meters < 0
    ):
        raise ValueError("Invalid section distance")
    if not np.isfinite(total_meters) or total_meters < 0:
        raise ValueError("Invalid trip distance")
    if total_meters == 0:
        raise PlanError(
            "same_location", "The two locations resolve to the same road point."
        )
    if section_lengths_meters.sum() <= 0:
        raise ValueError("Invalid annotations")

    # Match the sum of the rounded road sections to the total trip distance.
    # Sections of [100, 250] meters give distances [0, 100, 350] from the start.
    meters_from_start = np.r_[0.0, np.cumsum(section_lengths_meters)]
    fraction_of_trip = meters_from_start / meters_from_start[-1]
    total_miles = total_meters / METERS_PER_MILE
    miles_from_start = fraction_of_trip * total_miles
    return Route(coordinates, miles_from_start)


def get_route(start, finish, example=False):
    """
    Get the road and driving distances from OSRM or the saved trip.

    Parameters
    ----------
    start : tuple
        Starting point in (longitude, latitude) order.
    finish : tuple
        Destination in (longitude, latitude) order.
    example : bool, optional
        Use True for the saved Dallas to Chicago trip. Defaults to False.

    Returns
    -------
    Route
        Road points and their mile markers.

    Raises
    ------
    PlanError
        The trip is impossible or the routing service failed.

    Examples
    --------
    >>> road = get_route((-96.766513, 32.793333), (-87.684939, 41.837045), True)
    >>> round(road.total_miles, 3)
    963.227
    """
    try:
        if example:
            with gzip.open(
                settings.DATA / "dallas-chicago.json.gz", "rt", encoding="utf-8"
            ) as route_file:
                return read_route(json.load(route_file))

        endpoints = ";".join(
            f"{longitude:.6f},{latitude:.6f}" for longitude, latitude in (start, finish)
        )
        url = (
            f"{settings.OSRM_URL}/route/v1/driving/{endpoints}"
            "?overview=full&geometries=geojson&annotations=distance"
        )
        request = Request(url, headers={"User-Agent": "FuelRoute-Assessment/1.0"})
        with urlopen(request, timeout=settings.OSRM_TIMEOUT) as response:
            return read_route(json.load(response))

    except HTTPError as error:
        if error.code == 400:
            try:
                if json.load(error).get("code") in {"NoSegment", "NoRoute"}:
                    raise PlanError(
                        "no_route", "No drivable road found near the location.", 422
                    )
            except (ValueError, AttributeError):
                pass
        raise PlanError(
            "routing_unavailable", "Routing service unavailable. Try again later.", 503
        ) from error
    except TimeoutError as error:
        raise PlanError("routing_timeout", "Routing service timed out.", 504) from error
    except (OSError, HTTPException) as error:
        raise PlanError(
            "routing_unavailable", f"Could not reach the routing service: {error}", 503
        ) from error
    except (KeyError, ValueError, IndexError, TypeError, AttributeError) as error:
        raise PlanError(
            "bad_route", "Routing service returned invalid data.", 502
        ) from error


@dataclass(frozen=True)
class RouteStop:
    mile: Decimal
    station: Station
    distance_from_road_miles: float
    coordinates: tuple


def find_nearby_stations(route: Route, stations):
    """
    Find stations within about five miles of the road.

    Parameters
    ----------
    route : Route
        Road points and mile markers.
    stations : sequence of Station
        Stations to check against the route.

    Returns
    -------
    list of RouteStop
        Stops in driving order, or an empty list if none qualify.
        Only the cheapest station at each mile is kept.

    Examples
    --------
    Road section
        Mile 80 to mile 200

    Station halfway along that section, 0.69 miles from the road
        mile = 140
        distance_from_road_miles = 0.69
    """
    if not stations:
        return []

    # Estimate miles on the map to filter stations. Use road miles for fuel.
    latitudes = route.coordinates[:, 1]
    average_latitude = latitudes.mean()
    latitude_radians = np.radians(average_latitude)

    # Longitude lines get closer together as we move away from the equator.
    miles_per_degree_longitude = EQUATOR_MILES_PER_DEGREE * np.cos(latitude_radians)
    miles_per_degree = np.array([miles_per_degree_longitude, LATITUDE_MILES_PER_DEGREE])

    road_points = route.coordinates * miles_per_degree
    station_points = (
        np.array([station.coordinates for station in stations]) * miles_per_degree
    )

    # First skip stations outside the rectangle surrounding the route.
    lower_bound = road_points.min(axis=0) - STATION_SEARCH_RADIUS_MILES
    upper_bound = road_points.max(axis=0) + STATION_SEARCH_RADIUS_MILES
    inside_bounds = (station_points >= lower_bound) & (station_points <= upper_bound)
    candidate_indices = np.flatnonzero(inside_bounds.all(axis=1))
    if candidate_indices.size == 0:
        return []

    # Each pair of consecutive points forms one road section.
    road_sections = shapely.linestrings(
        np.stack([road_points[:-1], road_points[1:]], axis=1)
    )
    road_index = shapely.STRtree(road_sections)

    # Shapely skips stations beyond the search radius.
    nearby_points = shapely.points(station_points[candidate_indices])
    matches, distances = road_index.query_nearest(
        nearby_points,
        max_distance=STATION_SEARCH_RADIUS_MILES,
        return_distance=True,
        all_matches=False,
    )
    point_indices, section_indices = matches
    station_indices = candidate_indices[point_indices]

    # A fraction of 0 means the start of a section, 1 means the end.
    matched_sections = road_sections[section_indices]
    fractions = shapely.line_locate_point(
        matched_sections, nearby_points[point_indices], normalized=True
    )

    cheapest_by_mile = {}
    for station_index, section, fraction, distance in zip(
        station_indices, section_indices, fractions, distances
    ):
        # Halfway from mile 80 to mile 200 is mile 140.
        start_mile = route.miles_from_start[section]
        end_mile = route.miles_from_start[section + 1]
        mile = start_mile + fraction * (end_mile - start_mile)
        if not 0 < mile < route.total_miles:
            continue

        # Prefer a lower price. Break a tie with the smaller station ID.
        mile = Decimal(str(float(mile)))
        station = stations[station_index]
        if mile in cheapest_by_mile:
            previous = cheapest_by_mile[mile].station
            if (previous.price_per_gallon, previous.id) <= (
                station.price_per_gallon,
                station.id,
            ):
                continue

        start_point = road_points[section]
        end_point = road_points[section + 1]
        map_point = start_point + fraction * (end_point - start_point)
        coordinates = tuple(map_point / miles_per_degree)
        cheapest_by_mile[mile] = RouteStop(mile, station, float(distance), coordinates)

    return [cheapest_by_mile[mile] for mile in sorted(cheapest_by_mile)]


def choose_fuel_stops(stops, trip_miles):
    """
    Decide where to buy fuel and how much to buy.

    Parameters
    ----------
    stops : list of RouteStop
        Nearby stations in driving order.
    trip_miles : Decimal
        Total driving distance in miles.

    Returns
    -------
    purchases : list
        Each entry holds (stop, gallons bought, cost in USD, arrival gallons).
    gallons_left : Decimal
        Fuel in the tank at the destination.

    Raises
    ------
    PlanError
        The truck cannot reach the next station or the finish on a full tank.

    Examples
    --------
    >>> choose_fuel_stops([], Decimal(230))
    ([], Decimal('27'))

    For a 510-mile trip with one $3 stop at mile 500, buy 1 gallon
    for $3.00 and finish with 0 gallons.
    """
    next_cheaper_mile = find_next_cheaper_miles(stops, trip_miles)

    # Keep the tank in miles so we can subtract each leg directly.
    remaining_range = FULL_TANK_RANGE_MILES
    previous_mile = Decimal(0)
    purchases = []

    # None represents the finish. Subtract the final leg before returning.
    for index, stop in enumerate([*stops, None]):
        mile = trip_miles if stop is None else stop.mile
        miles_driven = mile - previous_mile
        remaining_range -= miles_driven

        if remaining_range < 0:
            raise PlanError(
                "coverage_gap",
                f"The gap from mile {previous_mile:.1f} to {mile:.1f} exceeds {FULL_TANK_RANGE_MILES} miles. "
                "There is no fuel stop in reach.",
                422,
            )

        if stop is None:
            break
        previous_mile = mile

        # If the cheaper stop and the finish are both out of reach, fill up.
        miles_to_target = next_cheaper_mile[index] - mile
        miles_needed = min(FULL_TANK_RANGE_MILES, miles_to_target)
        if remaining_range >= miles_needed:
            continue

        gallons_on_arrival = remaining_range / MILES_PER_GALLON
        gallons_to_buy = (miles_needed - remaining_range) / MILES_PER_GALLON
        cost = gallons_to_buy * stop.station.price_per_gallon
        receipt = cost.quantize(CENT, rounding=ROUND_HALF_UP)

        # One gallon at $3 with an empty tank gives (stop, 1, 3.00, 0).
        purchases.append((stop, gallons_to_buy, receipt, gallons_on_arrival))
        remaining_range = miles_needed

    return purchases, remaining_range / MILES_PER_GALLON


def choose_up_to_two_stops(stops, trip_miles):
    """
    Compare reachable one-stop and two-stop plans on the same road.

    Parameters
    ----------
    stops : list of RouteStop
        Nearby stations in driving order.
    trip_miles : Decimal
        Driving distance to the finish.

    Returns
    -------
    tuple
        Purchases and gallons left, in the same format as choose_fuel_stops.
        Equal fuel costs favor fewer purchases.

    Raises
    ------
    PlanError
        No plan can reach the finish within the two-stop limit.

    Examples
    --------
    >>> choose_up_to_two_stops([], Decimal(400))
    ([], Decimal('10'))
    """
    if trip_miles <= FULL_TANK_RANGE_MILES:
        return choose_fuel_stops([], trip_miles)

    best_plan = None
    best_score = None
    for stop_count in (1, 2):
        for plan in combinations(stops, stop_count):
            # A full tank must cover each leg, including the first and last.
            if plan[0].mile > FULL_TANK_RANGE_MILES:
                break
            if trip_miles - plan[-1].mile > FULL_TANK_RANGE_MILES:
                continue
            if plan[-1].mile - plan[0].mile > FULL_TANK_RANGE_MILES:
                continue

            purchases, gallons_left = choose_fuel_stops(plan, trip_miles)
            cost = sum(
                stop.station.price_per_gallon * gallons
                for stop, gallons, _, _ in purchases
            )
            score = (cost, len(purchases))
            if best_score is None or score < best_score:
                best_score = score
                best_plan = purchases, gallons_left

    if best_plan is None:
        raise PlanError(
            "stop_limit",
            "No plan can cover this route with at most two fuel stops. Try /api/route/.",
            422,
        )
    return best_plan


def find_next_cheaper_miles(stops, trip_miles):
    """
    Find the first cheaper station after each stop.

    Parameters
    ----------
    stops : list of RouteStop
        Stations in driving order.
    trip_miles : Decimal
        Finish mile, used when no cheaper station follows.

    Returns
    -------
    list of Decimal
        One target mile per stop. The caller handles the tank limit.

    Examples
    --------
    Prices of $4 at mile 300 and $2 at mile 550 on an 850-mile trip
    give targets [550, 850].
    """
    targets = [trip_miles] * len(stops)
    stations_ahead = []

    # Work backwards so we can reuse the comparisons for the next stop.
    for index in reversed(range(len(stops))):
        current = stops[index]

        # A driver coming from behind would reach the current station
        # first. More expensive or equally priced stations can be skipped.
        while stations_ahead:
            nearest = stations_ahead[-1]
            if nearest.station.price_per_gallon < current.station.price_per_gallon:
                break
            stations_ahead.pop()

        if stations_ahead:
            targets[index] = stations_ahead[-1].mile

        stations_ahead.append(current)

    return targets
