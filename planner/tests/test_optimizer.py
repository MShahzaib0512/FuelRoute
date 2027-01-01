from decimal import Decimal
from random import Random
from unittest import TestCase

from planner.locations import PlanError, Station
from planner.routing import (
    RouteStop,
    choose_fuel_stops,
    choose_up_to_two_stops,
    find_next_cheaper_miles,
)


def stop(mile, price_per_gallon):
    """Return a test RouteStop for a mile and price, e.g. stop(300, 4)."""
    station = Station(
        int(mile),
        "Pump",
        "Interstate",
        "Town",
        "IL",
        Decimal(price_per_gallon),
        (-89, 39),
        "test",
    )
    return RouteStop(Decimal(mile), station, 0, station.coordinates)


class OptimalityTests(TestCase):
    def test_up_to_two_stops(self):
        """Allow zero or one purchase and prefer one on a tie."""
        self.assertEqual(choose_up_to_two_stops([], Decimal(250)), ([], 25))
        purchases, left = choose_up_to_two_stops(
            [stop(200, 3), stop(500, 3)], Decimal(900)
        )
        self.assertEqual(len(purchases), 1)
        self.assertEqual(purchases[0][1], 40)
        self.assertEqual(left, 0)

    def test_two_stop_range(self):
        """Two full refills allow 1500 miles only when both stops are reachable."""
        purchases, left = choose_up_to_two_stops(
            [stop(500, 3), stop(1000, 4)], Decimal(1500)
        )
        self.assertEqual([purchase[1] for purchase in purchases], [50, 50])
        self.assertEqual(left, 0)
        with self.assertRaises(PlanError):
            choose_up_to_two_stops([stop(450, 3), stop(1000, 4)], Decimal(1500))

    def test_first_lower_price(self):
        """Skip an equal price and target the first cheaper stop before the lowest one."""
        stops = [stop(100, 4), stop(200, 4), stop(300, 3), stop(400, 2)]
        targets = find_next_cheaper_miles(stops, Decimal(600))
        self.assertEqual(targets, [300, 300, 400, 600])

    def test_full_tank_limit(self):
        """Expect no purchases through mile 500 and a gap error just beyond it."""
        self.assertEqual(choose_fuel_stops([], Decimal(500)), ([], 0))
        self.assertEqual(choose_fuel_stops([], Decimal(230)), ([], 27))
        with self.assertRaisesRegex(PlanError, "exceeds"):
            choose_fuel_stops([], Decimal("500.01"))

    def test_buy_only_to_cheaper_station(self):
        """Expect purchases of 5 and 30 gallons when the second stop costs less."""
        purchases, gallons_left = choose_fuel_stops(
            [stop(300, 4), stop(550, 2)], Decimal(850)
        )
        self.assertEqual([purchase[1] for purchase in purchases], [5, 30])
        self.assertEqual(gallons_left, 0)

    def test_full_before_expensive_region(self):
        """Expect 45 then 10 gallons when the middle station costs more."""
        purchases, _ = choose_fuel_stops(
            [stop(450, 2), stop(550, 5), stop(940, 3)], Decimal(1050)
        )
        self.assertEqual([purchase[1] for purchase in purchases], [45, 10])

    def test_pump_rounding(self):
        """Expect a one-gallon receipt at $3.005 to round up to $3.01."""
        purchases, _ = choose_fuel_stops([stop(500, "3.005")], Decimal(510))
        self.assertEqual(purchases[0][2], Decimal("3.01"))

    def test_interior_gap(self):
        """Expect a gap error for stations 501 miles apart."""
        with self.assertRaises(PlanError):
            choose_fuel_stops([stop(10, 3), stop(511, 1)], Decimal(600))

    def test_against_independent_dynamic_program(self):
        """Compare 250 random trips with all feasible fuel choices at each stop."""
        # Each unit in the reference solver is 100 miles / 10 gallons.
        # Enumerate every feasible whole-unit purchase at each station.
        random_generator = Random(487)
        for _ in range(250):
            finish = random_generator.randint(6, 35)
            positions = sorted(
                random_generator.sample(
                    range(1, finish), random_generator.randrange(finish)
                )
            )
            prices = [random_generator.randint(2, 7) for _ in positions]
            stops = [
                stop(position * 100, price)
                for position, price in zip(positions, prices)
            ]
            costs = {5: 0}
            previous_position = 0
            for position, price in zip(positions + [finish], prices + [0]):
                next_costs = {}
                for fuel, cost in costs.items():
                    arrival_fuel = fuel - (position - previous_position)
                    if arrival_fuel < 0:
                        continue
                    for departure_fuel in range(arrival_fuel, 6):
                        total_cost = cost + (departure_fuel - arrival_fuel) * 10 * price
                        # Example: {3: 40} means leaving with 30 gallons costs $40 so far.
                        next_costs[departure_fuel] = min(
                            total_cost, next_costs.get(departure_fuel, total_cost)
                        )
                costs = next_costs
                previous_position = position
            if not costs:
                with self.assertRaises(PlanError):
                    choose_fuel_stops(stops, Decimal(finish * 100))
            else:
                purchases, _ = choose_fuel_stops(stops, Decimal(finish * 100))
                self.assertEqual(
                    sum(purchase[2] for purchase in purchases), min(costs.values())
                )
