# FuelRoute

FuelRoute helps a driver decide where to stop, how many gallons to buy and how much the trip will cost in fuel purchases. The truck starts with 50 gallons and travels 10 miles per gallon. That gives it 500 miles before it needs fuel.

## How to explain the code

Start with [plan_trip in views.py](planner/views.py). Read the first few lines down to the call to `choose_fuel_stops`. They show the whole trip in order.

1. **Find the route.** The driver enters a start and finish. [locations.py](planner/locations.py) finds their coordinates. In [routing.py](planner/routing.py), `get_route` asks OSRM for the roads and driving distances.
2. **Find stations.** For trips over 500 miles, `find_nearby_stations` checks which stations are within about five miles of the route. It puts them in driving order.
3. **Choose what to buy.** In `choose_fuel_stops`, the truck looks for a cheaper station ahead. If it is 120 miles away, the truck needs 12 gallons. With 8 gallons left, it buys just 4. If no cheaper station is in range, it fills up or buys enough to finish.
4. **Show the result.** Back in `plan_trip`, the app adds up the receipts and sends the stops and route to the map.

## Run locally

Use Python 3.12 on a 64-bit machine. From the folder containing manage.py, run the following in a terminal.

```sh
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python manage.py test
python manage.py runserver --noreload
```

On Windows, use `.venv\Scripts\activate.bat` in Command Prompt for the activation step. No database, migrations or API keys are required. The server loads the local lookup tables once on startup.

Open [the planner](http://127.0.0.1:8000/). It initially displays a recorded Dallas–Chicago route. Press **Plan route** to run a live request. Click a purchase to zoom to its approximate route position. Use **Fit route** to reset the view.

For Docker, run `docker build -t fuelroute .` followed by `docker run --rm -p 127.0.0.1:8000:8000 fuelroute`.

## API

Import [the Postman collection](docs/FuelRoute.postman_collection.json) or send this request.

```sh
curl -X POST http://127.0.0.1:8000/api/route/ \
  -H 'Content-Type: application/json' \
  -d '{"start":"Dallas, TX","finish":"Chicago, IL"}'
```

| Method | URL | Purpose |
| --- | --- | --- |
| POST | /api/route/ | Two required fields, start and finish |
| GET | [/api/route/?start=Dallas,TX&finish=Chicago,IL](http://127.0.0.1:8000/api/route/?start=Dallas,TX&finish=Chicago,IL) | Same operation with query parameters |
| GET, POST | [/api/route/two-stops/](http://127.0.0.1:8000/api/route/two-stops/?start=Dallas,TX&finish=Chicago,IL) | Same inputs, at most two fuel purchases |
| GET | [/api/example/](http://127.0.0.1:8000/api/example/) | Recorded OSRM response passed through the same optimizer |
| GET | / | Interactive planner and numbered stop list |

Use a city with a two-letter state, a five-digit ZIP string, or a coordinate object such as `{"lat":32.78,"lon":-96.8}`. Endpoint coordinates are checked against a simplified US boundary. The route itself may cross an international border. Street address search is outside this implementation.

**Up to two stops** - Send the same start and finish to `/api/route/two-stops/` (Postman request 07). The planner checks every reachable single station and pair of stations. It uses unrounded fuel costs, favoring fewer purchases on a tie. The starting tank covers trips up to 500 miles. If the route needs more than two stops, the API returns HTTP 422 with `error: "stop_limit"`. Try `/api/route/` for the unrestricted plan. The two APIs share a cached road and return separate map links.

On the saved Dallas to Chicago road, the limited plan buys fuel in Hooks, TX and Marion, IL for $133.85. That is 15 cents more than the four-stop plan. Live results may differ.

**Recorded example** — 963.227 miles, 96.322663 gallons consumed, 46.322663 purchased, four stops, $133.70 spent. The initial 50 gallons were already in the tank. A trip of 500 miles or less requires zero purchases. Live routing may change.

- `map_url` opens the interactive plan. `geometry.coordinates`, `station_point` and `route_point` use longitude then latitude.
- Each stop includes the source OPIS ID, name, address, price per gallon, arrival fuel, quantity purchased, receipt cost, mileage from origin and location provenance.
- `total_cost_usd` sums receipts rounded half-up to cents. Optimization uses unrounded prices. Quantities are rounded only for display.
- Errors have `error` and `message`. Bad input returns 400, excessive request bodies 413, unsupported POST formats 415, route or fuel coverage gaps 422, and upstream errors 502, 503 or 504.

## Where the numbers come from

- The app loads 6,626 US stations once at startup. If a station appears more than once, it keeps the lowest listed price.
- The file has no pump coordinates. We use Census locations for 6,280 stations and ZIP code areas for 346. To use verified positions, add `data/station_coordinates.csv` with columns `id,lat,lon` and restart.
- Shapely finds the closest road section to each nearby station. We use OSRM driving distances to work out the mile along the trip. At the same mile, we keep the lowest price.
- The code checks prices from the finish back to the start so each stop knows where the next cheaper one is. It then follows the trip forward to calculate purchases. Tests compare the cost with an independent calculation on 250 random trips.
- Each server process saves up to 100 plans for one hour. A new live trip sends only the start and finish coordinates to OSRM. The example, map and station data are local.

The calculation assumes the driver can reach each stop directly and use the whole tank. It leaves out detours, tolls, truck restrictions, time and reserve fuel. Prices can change. Use the map for planning only.

## Configuration

| Variable | Default |
| --- | --- |
| OSRM_URL | https://router.project-osrm.org |
| OSRM_TIMEOUT | 15 seconds |
| ALLOWED_HOSTS | localhost, 127.0.0.1, [::1] |
| DJANGO_SECRET_KEY | Random per process |
| DEBUG | Off unless set to 1 |

Use the public routing demo for light interactive testing only. Point OSRM_URL to a dedicated deployment for sustained traffic. Configure a stable secret, allowed hosts, HTTPS and request limits before public deployment. The map is a geographic overview with selected interstate roads. Zooming does not load additional street data.

## Data and attribution

- The assessment CSV is included for private evaluation. Confirm redistribution rights before publishing it.
- [OSRM route service](https://project-osrm.org/docs/v5.24.0/api/#route-service) and © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright), ODbL. The bundled Dallas–Chicago response was obtained for endpoints (-96.766513, 32.793333) and (-87.684939, 41.837045). No station data was sent.
- US Census Bureau [2025 Gazetteer places](https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2025_Gazetteer/2025_Gaz_place_national.zip), [2024 state boundaries](https://www2.census.gov/geo/tiger/GENZ2024/shp/cb_2024_us_state_500k.zip) and [2025 primary roads](https://www2.census.gov/geo/tiger/TIGER2025/PRIMARYROADS/tl_2025_us_primaryroads.zip). The local atlas contains generalized boundaries, interstate segments and selected city points. State polygons for endpoint checks were dissolved and simplified at 0.001 degrees.
- [zipcodes](https://pypi.org/project/zipcodes/) supplies postal coordinates. [Leaflet 1.9.4](https://leafletjs.com/) is included with its [license](planner/static/vendor/LICENSE.txt).
