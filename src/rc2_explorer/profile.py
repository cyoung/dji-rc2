"""Terrain profiles along geodesic legs, in metres relative to the launch."""

import math
from dataclasses import dataclass

from .elevation import GEOD


@dataclass
class Sample:
    distance: float
    xy: tuple[float, float]
    elevation: float
    leg: int
    fraction: float
    original: int | None
    before: float
    target: float
    corrected: float = 0
    selected: bool = False


def interpolate(a, b, t):
    return a + (b - a) * t


def fit(samples, launch, tolerance):
    """Split the worst error in each interval. Keep every input endpoint."""
    stack = [(0, len(samples) - 1)]
    while stack:
        left, right = stack.pop()
        a, b = samples[left], samples[right]
        for point in (a, b):
            point.selected = True
            point.corrected = round(point.elevation - launch + point.target, 6)
        worst, split = tolerance, None
        for i in range(left + 1, right):
            point = samples[i]
            t = (point.distance - a.distance) / (b.distance - a.distance)
            point.corrected = interpolate(a.corrected, b.corrected, t)
            error = abs(launch + point.corrected - point.elevation - point.target)
            if error > worst:
                worst, split = error, i
        if split is not None:
            stack.extend([(left, split), (split, right)])


def along(start, end, step):
    bearing, _, distance = GEOD.inv(*start, *end)
    count = max(1, math.ceil(distance / step))
    for i in range(count + 1):
        t = i / count
        xy = GEOD.fwd(*start, bearing, distance * t)[:2] if 0 < i < count else (
            start if i == 0 else end)
        yield distance * t, t, xy


@dataclass(frozen=True)
class Approach:
    """Level transit after climbing vertically at the takeoff point."""

    distance: float
    peak_distance: float
    rise: float
    target: float
    waypoint_height: float

    @property
    def required(self):
        # Round upward for display, without adding a tenth for numeric noise.
        return math.ceil(round(self.rise + self.target, 8) * 10) / 10

    @property
    def clearance(self):
        return self.waypoint_height - self.rise

    def brief(self):
        if self.distance == 0:
            return "Approach · Waypoint 0 is at takeoff. No horizontal transit."
        return (
            f"Approach {self.distance:.0f} m · {self.required:.1f} m above takeoff "
            f"to maintain at least {self.target:g} m modeled AGL in level flight. "
            f"Highest terrain {self.rise:+.2f} m relative to launch at {self.peak_distance:.1f} m. "
            f"Flying level at waypoint 0 height ({self.waypoint_height:.2f} m) "
            f"gives {self.clearance:.2f} m minimum modeled clearance. "
            "Approach height is not programmed into the KMZ."
        )


@dataclass
class Profile:
    takeoff: tuple[float, float]
    resolution: tuple[float, float]
    tolerance: float
    approach: list[tuple[float, float]]
    survey: list[Sample]
    route: list[Sample]

    @property
    def launch(self):
        return self.approach[0][1]

    @property
    def transit(self):
        distance, high = max(self.approach, key=lambda point: point[1])
        first = self.route[0]
        return Approach(self.approach[-1][0], distance, high - self.launch,
                        first.target, first.corrected)

    def agl(self, point):
        return self.launch + point.corrected - point.elevation

    @property
    def max_error(self):
        return max(abs(self.agl(p) - p.target) for p in self.survey)

    def metrics(self, points):
        gaps, rates = [], []
        for a, b in zip(self.route, self.route[1:]):
            gap = b.distance - a.distance
            speed = points[b.leg].speed
            gaps.append(gap)
            rates.append((b.corrected - a.corrected) * speed / gap)
        return {
            "max_waypoints": len(self.route),
            "min_spacing_m": min(gaps),
            "min_height_m": min(p.corrected for p in self.route),
            "max_height_m": max(p.corrected for p in self.route),
            "max_climb_mps": max(0, max(rates)),
            "max_descent_mps": max(0, -min(rates)),
        }


def analyze(points, dem, takeoff, agl, tolerance):
    resolution = dem.resolution(*takeoff)
    step = min(5, min(resolution) / 2)
    approach = [(d, dem.height(*xy)) for d, _, xy in along(takeoff, points[0].xy, step)]
    survey = []
    for i, (a, b) in enumerate(zip(points, points[1:])):
        offset = survey[-1].distance if survey else 0
        leg = []
        for d, t, xy in along(a.xy, b.xy, step):
            before = interpolate(a.height, b.height, t)
            target = before if agl is None else agl
            if target <= 0:
                raise ValueError("Nonpositive AGL target. Supply --agl for this plan")
            original = i if t == 0 else i + 1 if t == 1 else None
            leg.append(Sample(offset + d, xy, dem.height(*xy), i, t, original, before, target))
        if leg[-1].distance <= offset:
            raise ValueError(f"Zero-length leg at waypoint {i}")
        fit(leg, approach[0][1], tolerance)
        survey.extend(leg[1:] if survey else leg)
    return Profile(takeoff, resolution, tolerance, approach, survey,
                   [s for s in survey if s.selected])
