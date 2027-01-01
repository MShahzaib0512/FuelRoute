"""Resolve US endpoints locally. Internal coordinate order is always (longitude, latitude)."""

import csv
import gzip
import math
import re
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache
from statistics import median

import shapely
import zipcodes
from django.conf import settings

US_STATE_CODES = set(
    "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS "
    "MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split()
)


class PlanError(Exception):
    def __init__(self, code, message, status=400):
        """
        Store the details of a trip error.

        Parameters
        ----------
        code : str
            Error name used by the API.
        message : str
            Explanation shown to the driver.
        status : int, optional
            HTTP status code. Defaults to 400.

        Returns
        -------
        None

        Examples
        --------
        >>> error = PlanError("no_route", "No road found.", 422)
        >>> error.status
        422
        """
        super().__init__(message)
        self.code = code
        self.status = status


def city_key(city):
    """
    Make city names consistent for dictionary lookups.

    Parameters
    ----------
    city : str
        City name without its state.

    Returns
    -------
    str
        Lowercase city key without spaces or punctuation.

    Examples
    --------
    >>> city_key("Fort Worth")
    'ftworth'

    >>> city_key("Ft. Worth")
    'ftworth'
    """
    city = re.sub(r"\bsaint\b", "st", city.casefold())
    city = re.sub(r"\bfort\b", "ft", city)
    city = re.sub(r"\bmount\b", "mt", city)
    return re.sub("[^a-z0-9]", "", city)


@lru_cache(maxsize=1)
def load_cities_and_zips():
    """
    Load city and ZIP code coordinates once.

    Parameters
    ----------
    None

    Returns
    -------
    cities : dict
        Maps (city key, state) to ((longitude, latitude), source).
    zip_codes : dict
        Maps a five-digit ZIP code to (longitude, latitude).

    Examples
    --------
    >>> cities, zip_codes = load_cities_and_zips()

    >>> cities[("dallas", "TX")]
    ((-96.766513, 32.793333), 'census_place')

    >>> zip_codes["75201"]
    (-96.8044, 32.7904)
    """
    cities = {}
    zip_codes = {}

    with gzip.open(
        settings.DATA / "places.csv.gz", "rt", encoding="utf-8", newline=""
    ) as places_file:
        for state, place_name, latitude, longitude in csv.reader(places_file):
            place_name = re.sub(
                r" (?:city|town|village|borough|CDP|municipality|unified government|urban county|metropolitan government|metro government)(?: \(balance\))?$",
                "",
                place_name,
            )
            # A city key includes the state. Each value holds a point and its source.
            # {("dallas", "TX"): ((-96.766513, 32.793333), "census_place")}
            cities[city_key(place_name), state] = (
                (float(longitude), float(latitude)),
                "census_place",
            )

    # If a town is missing, estimate its location from its ZIP codes.
    zip_points_by_city = defaultdict(list)
    for row in zipcodes.list_all():
        if (
            row["state"] not in US_STATE_CODES
            or not row["active"]
            or not (row["lat"] and row["long"])
        ):
            continue

        coordinates = float(row["long"]), float(row["lat"])
        # Keep ZIP codes as strings to preserve leading zeros, e.g. {"75201": (-96.8044, 32.7904)}.
        zip_codes[row["zip_code"]] = coordinates

        for city in [row["city"], *row["acceptable_cities"]]:
            city_and_state = city_key(city), row["state"]
            if city_and_state not in cities:
                # One town can have several ZIP points, e.g. {("town", "TX"): [(-97, 32), (-96, 33)]}.
                zip_points_by_city[city_and_state].append(coordinates)

    for city_and_state, points in zip_points_by_city.items():
        # The two sample points above give ((-96.5, 32.5), "postal_area").
        longitudes, latitudes = zip(*points)
        town_center = (median(longitudes), median(latitudes))
        cities[city_and_state] = (town_center, "postal_area")

    return cities, zip_codes


@lru_cache(maxsize=1)
def boundary():
    """
    Load the US boundary once.

    Parameters
    ----------
    None

    Returns
    -------
    Shapely geometry
        The outline used to check US coordinates.

    Examples
    --------
    >>> bool(shapely.intersects_xy(boundary(), -96.8, 32.78))
    True
    """
    with gzip.open(settings.DATA / "usa.wkb.gz", "rb") as boundary_file:
        us_boundary = shapely.from_wkb(boundary_file.read())

    shapely.prepare(us_boundary)
    return us_boundary


def get_coordinates(value):
    """
    Find a US location on the map.

    Parameters
    ----------
    value : str or dict
        City and state, five-digit ZIP code, or a pair of lat and lon values.

    Returns
    -------
    tuple
        Coordinates in (longitude, latitude) order.

    Raises
    ------
    PlanError
        The location is unknown or outside the supported area.

    Examples
    --------
    >>> get_coordinates("Dallas, TX")
    (-96.766513, 32.793333)

    >>> get_coordinates("75201")
    (-96.8044, 32.7904)

    >>> get_coordinates({"lat": 32.78, "lon": -96.8})
    (-96.8, 32.78)
    """
    if isinstance(value, dict) and set(value) == {"lat", "lon"}:
        longitude, latitude = value["lon"], value["lat"]
        valid_numbers = all(
            type(coordinate) in (float, int)
            and -180 <= coordinate <= 180
            and math.isfinite(coordinate)
            for coordinate in (longitude, latitude)
        )
        if valid_numbers and shapely.intersects_xy(boundary(), longitude, latitude):
            return (round(longitude, 6), round(latitude, 6))
        raise PlanError("invalid_coordinates", "Choose a location in a US state or DC.")

    if isinstance(value, str) and 0 < len(value.strip()) <= 100:
        cities, zip_codes = load_cities_and_zips()
        value = value.strip()

        if re.fullmatch(r"\d{5}", value):
            coordinates = zip_codes.get(value)
            if coordinates:
                return coordinates

        city_match = re.fullmatch(r"(.+?)[,\s]+([A-Za-z]{2})", value)
        if city_match:
            city, state = city_match.groups()
            location = cities.get((city_key(city), state.upper()))
            if location:
                coordinates, _ = location
                return coordinates
    raise PlanError(
        "invalid_location",
        'Use a US city and state such as "Dallas, TX", a ZIP code string or a {"lat": 32.78, "lon": -96.8} object.',
    )


@dataclass(frozen=True)
class Station:
    id: int
    name: str
    address: str
    city: str
    state: str
    price_per_gallon: Decimal
    coordinates: tuple
    source: str


@lru_cache(maxsize=1)
def load_stations():
    """
    Load US stations once and keep the lowest price for each ID.

    Parameters
    ----------
    None

    Returns
    -------
    tuple of Station
        Stations with a known location. Supplied coordinates take priority
        over city and ZIP estimates.

    Raises
    ------
    ValueError
        A price is zero, negative or nonfinite.

    Examples
    --------
    >>> stations = load_stations()
    >>> next(station.price_per_gallon for station in stations if station.id == 128)
    Decimal('3.349')
    """
    lowest_prices = {}
    prices_path = settings.DATA / "fuel-prices-for-be-assessment.csv"
    with prices_path.open(encoding="utf-8-sig", newline="") as prices_file:
        for row in csv.DictReader(prices_file):
            if row["State"].strip() not in US_STATE_CODES:
                continue

            station_id = int(row["OPIS Truckstop ID"])
            price_per_gallon = Decimal(row["Retail Price"])
            if not price_per_gallon.is_finite() or price_per_gallon <= 0:
                raise ValueError(f"Invalid price at OPIS {station_id}")

            # Each entry holds (price, original CSV row). A shortened example is
            # {128: (Decimal("3.349"), {"City": "Effingham", "Retail Price": "3.349", ...})}
            # lowest_prices[128][0] reads the price. The first row costs 3.399, so 3.349
            # replaces it. The later 3.549 row leaves the cheaper entry in place.
            existing_offer = lowest_prices.get(station_id)
            if existing_offer is None or price_per_gallon < existing_offer[0]:
                lowest_prices[station_id] = price_per_gallon, row

    cities, _ = load_cities_and_zips()
    provided_locations = {}
    coordinates_path = settings.DATA / "station_coordinates.csv"

    if coordinates_path.exists():
        with coordinates_path.open(encoding="utf-8-sig") as coordinates_file:
            for row in csv.DictReader(coordinates_file):
                coordinates = get_coordinates(
                    {"lat": float(row["lat"]), "lon": float(row["lon"])}
                )
                # Example only: {42: ((-96.8, 32.78), "provided_coordinates")}
                provided_locations[int(row["id"])] = (
                    coordinates,
                    "provided_coordinates",
                )

    stations = []
    for station_id, (price_per_gallon, row) in lowest_prices.items():
        city, state = row["City"].strip(), row["State"].strip()
        location = provided_locations.get(station_id) or cities.get(
            (city_key(city), state)
        )
        if location:
            coordinates, source = location
            # Each list item is a Station, so stations[0].price_per_gallon gives the first price.
            stations.append(
                Station(
                    station_id,
                    row["Truckstop Name"].strip(),
                    row["Address"].strip(),
                    city,
                    state,
                    price_per_gallon,
                    coordinates,
                    source,
                )
            )

    return tuple(stations)
