"""Parallel survey passes in a local metric frame, with in-polygon transfers."""

import heapq
import itertools
import math
from dataclasses import dataclass

from pyproj import Transformer
from shapely import LineString, Polygon, prepare

from .elevation import GEOD
from .waylines import Waypoint, coordinates


@dataclass
class Survey:
    area: float
    passes: int
    points: list[Waypoint]
    # Indices of straight survey legs, excluding transfers.
    legs: list[int]


class Connectors:
    """Lazy visibility graph. Shortest paths can bend at polygon vertices."""

    def __init__(self, polygon):
        self.vertices = list(polygon.exterior.coords)[:-1]
        # Allow floating point noise at clipped endpoints.
        self.inside = polygon.buffer(1e-6)
        prepare(self.inside)
        self.edges = {}

    def visible(self, a, b):
        return self.inside.covers(LineString([a, b]))

    def between(self, start, end):
        if self.visible(start, end):
            return []
        queue = [(0, start)]
        best = {start: 0}
        parent = {}
        while queue:
            cost, a = heapq.heappop(queue)
            if cost > best[a]:
                continue
            if a == end:
                path = []
                while parent[a] != start:
                    a = parent[a]
                    path.append(a)
                return path[::-1]
            if a not in self.edges:
                self.edges[a] = [b for b in self.vertices if a != b and self.visible(a, b)]
            neighbors = self.edges[a]
            if self.visible(a, end):
                neighbors = [*neighbors, end]
            for b in neighbors:
                new = cost + math.dist(a, b)
                if new < best.get(b, math.inf):
                    best[b], parent[b] = new, a
                    heapq.heappush(queue, (new, b))
        raise ValueError("Could not connect passes inside the boundary")


def scan_rows(poly, spacing):
    left, bottom, right, top = poly.bounds
    count = max(1, math.ceil((top - bottom) / spacing))
    if count > 1000:
        raise ValueError("Too many rows. Increase spacing or reduce the area.")
    margin = ((top - bottom) - (count - 1) * spacing) / 2
    rows = []
    for i in range(count):
        y = top - margin - i * spacing
        cut = poly.intersection(LineString([(left - 1, y), (right + 1, y)]))
        spans = sorted(
            (g.bounds[0], g.bounds[2])
            for g in getattr(cut, "geoms", [cut])
            if g.geom_type == "LineString" and g.length > 1e-6
        )
        row = []
        for x1, x2 in spans:
            if row and x1 - row[-1][1][0] < 1e-6:
                row[-1] = row[-1][0], (x2, y)
            else:
                row.append(((x1, y), (x2, y)))
        if row:
            rows.append(row)
    if not rows:
        raise ValueError("No survey passes fit the boundary")
    return rows


def generate(boundary, takeoff, spacing, bearing, agl, speed):
    """WGS84 (longitude, latitude) in and out. Bearing clockwise from north."""
    for xy in [takeoff, *boundary]:
        coordinates(*xy)
    if not math.isfinite(spacing) or spacing <= 0:
        raise ValueError("Spacing must be positive")
    lon, lat = boundary[0]
    projection = Transformer.from_crs(
        4326, f"+proj=aeqd +lon_0={lon} +lat_0={lat} +datum=WGS84 +units=m", always_xy=True
    )
    s, c = math.sin(math.radians(bearing)), math.cos(math.radians(bearing))

    def local(xy):
        east, north = projection.transform(*xy, errcheck=True)
        return s * east + c * north, -c * east + s * north

    def geographic(xy):
        x, y = xy
        return projection.transform(s * x - c * y, c * x + s * y, direction="INVERSE")

    poly = Polygon([local(x) for x in boundary])
    if not poly.is_valid or poly.area < 1:
        raise ValueError("Draw a simple polygon of at least 1 m² without crossed edges")
    rows = scan_rows(poly, spacing)
    # Start at the closest of the four possible sweep entries.
    _, reverse, west = min(
        (math.dist(local(takeoff), row[-1][-1] if backwards else row[0][0]), rev, backwards)
        for rev, row in [(False, rows[0]), (True, rows[-1])]
        for backwards in (False, True)
    )
    connectors = Connectors(poly)
    route, legs = [], []
    for row in reversed(rows) if reverse else rows:
        for a, b in reversed(row) if west else row:
            if west:
                a, b = b, a
            if route:
                route.extend(connectors.between(route[-1], a))
            legs.append(len(route))
            route.extend([a, b])
            if len(route) > 4000:
                raise ValueError("Reduce the area or increase pass spacing")
        west = not west
    coords = [geographic(x) for x in route]
    headings = [GEOD.inv(*a, *b)[0] for a, b in itertools.pairwise(coords)]
    headings.append(headings[-1])
    for i in legs:
        headings[i + 1] = headings[i]
    points = [Waypoint(xy, agl, speed, heading) for xy, heading in zip(coords, headings)]
    return Survey(poly.area, len(legs), points, legs)
