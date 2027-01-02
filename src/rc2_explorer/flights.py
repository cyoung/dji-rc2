"""Partition the ordered survey before building independent DJI missions."""

from dataclasses import replace

from .elevation import GEOD
from .mission_builder import TRANSITION_SPEED
from .survey import Survey

MAX_FLIGHTS = 4000


def travel_seconds(approach, distance, speed):
    return approach / TRANSITION_SPEED + distance / speed


def split_flights(survey, takeoff, speed, seconds):
    """Prefer whole passes, sharing one endpoint across consecutive flights."""
    points = list(survey.points)
    passes = set(survey.legs)
    start = 0
    flights = []
    while start < len(points) - 1:
        number = len(flights) + 1
        approach = GEOD.inv(*takeoff, *points[start].xy)[2]
        remaining = seconds - approach / TRANSITION_SPEED
        if remaining <= 0:
            raise ValueError(
                f"Flight {number}: approach uses the entire time budget. "
                "Increase max flight time or move takeoff closer."
            )
        if number > MAX_FLIGHTS:
            raise ValueError("Too many flights. Increase max flight time or reduce the area.")

        distance = 0
        end = start
        legs = []
        flight_points = [points[start]]
        while end < len(points) - 1:
            a, b = points[end], points[end + 1]
            bearing, _, length = GEOD.inv(*a.xy, *b.xy)
            if travel_seconds(approach, distance + length, speed) > seconds:
                if legs:
                    # Keep a complete connector with the preceding pass if it fits.
                    if end not in passes:
                        end = start + legs[-1] + 1
                        flight_points = flight_points[:end - start + 1]
                    break

                # No pass completed. Leave a micron for geodesic round-trip error.
                offset = remaining * speed - distance - 1e-6
                if offset <= 0:
                    if end == start:
                        raise ValueError(
                            f"Flight {number}: no usable survey time after approach. "
                            "Increase max flight time or move takeoff closer."
                        )
                    break
                cut = replace(a, xy=GEOD.fwd(*a.xy, bearing, offset)[:2])
                if end in passes:
                    legs.append(end - start)
                flight_points.append(cut)
                # The next flight resumes on the same original leg.
                points[end] = cut
                break

            if end in passes:
                legs.append(end - start)
            flight_points.append(b)
            distance += length
            end += 1

        flights.append(Survey(survey.area, len(legs), flight_points, legs))
        start = end
    return flights
