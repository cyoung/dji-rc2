"""Offline-controller terrain command. Only the default DEM needs network access."""

import math
import sys
from http.client import HTTPException
from pathlib import Path
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from pyproj.exceptions import ProjError
from rasterio.errors import RasterioError

from . import config
from .elevation import Elevation
from .missions import MTPError
from .profile import analyze
from .terrain_report import csv_report, html_report
from .waylines import Mission, coordinates

LIMITS = {"max_waypoints", "min_spacing_m", "min_height_m", "max_height_m",
          "max_climb_mps", "max_descent_mps"}


def options(args):
    settings = config.load(args.config).get("terrain", {})
    raw = args.takeoff or settings.get("takeoff")
    if not isinstance(raw, (list, tuple)) or len(raw) != 2:
        raise ValueError("Specify --takeoff LAT LON or configure terrain.takeoff")
    takeoff = coordinates(float(raw[1]), float(raw[0]))
    tolerance = args.tolerance if args.tolerance is not None else settings.get("tolerance_m", 3)
    if not math.isfinite(tolerance) or tolerance < 0.000001:
        raise ValueError("Tolerance must be finite and at least 0.000001 m")
    if args.agl is not None and (not math.isfinite(args.agl) or args.agl <= 0):
        raise ValueError("AGL must be positive and finite")
    source = settings.get("elevation_source", "copernicus")
    local = args.dem or (None if source == "copernicus" else Path(source))
    limits = settings.get("limits", {})
    for key, value in limits.items():
        if key not in LIMITS or type(value) not in (int, float) or not math.isfinite(value):
            raise ValueError(f"Invalid terrain limit {key}")
        if key == "max_waypoints" and (type(value) != int or value < 2):
            raise ValueError("max_waypoints must be an integer of at least 2")
        if key not in ("min_height_m", "max_height_m") and value < 0:
            raise ValueError(f"Negative limit {key}")
    return takeoff, tolerance, local, limits


def review(mission, profile, dem, limits):
    p = profile
    approach = [z for _, z in p.approach]
    high = max(approach)
    clearance = p.launch + p.route[0].corrected - high
    old = [p.launch + s.before - s.elevation for s in p.survey]
    new = [p.agl(s) for s in p.survey]
    metrics = p.metrics(mission.points)
    dates = ", ".join(sorted(dem.dates)) or "unknown"
    dx, dy = p.resolution
    lon, lat = p.takeoff
    summary = [
        f"{dem.source} · {dx:.2f} × {dy:.2f} m grid at launch · acquisition {dates}",
        f"Launch {lat:.7f}, {lon:.7f} · elevation {p.launch:.2f} m",
        f"Approach {p.approach[-1][0]:.0f} m · terrain {min(approach):.2f}–{high:.2f} m · "
        f"minimum modeled clearance {clearance:.2f} m at constant first waypoint altitude",
        f"Survey {p.survey[-1].distance:.0f} m · {len(mission.points)} → {len(p.route)} waypoints",
        f"Modeled AGL {min(old):.2f}–{max(old):.2f} m → {min(new):.2f}–{max(new):.2f} m · "
        f"max sampled error {p.max_error:.3f} m (±{p.tolerance:g} m target tolerance)",
        f"Takeoff-relative heights {metrics['min_height_m']:.2f}–{metrics['max_height_m']:.2f} m · "
        f"minimum spacing {metrics['min_spacing_m']:.2f} m",
        f"Peak modeled climb {metrics['max_climb_mps']:.2f} m/s · "
        f"descent {metrics['max_descent_mps']:.2f} m/s at outbound waypoint speeds",
    ]
    for i, s in enumerate(p.route):
        if s.original is None:
            summary.append(f"Added #{i} on original leg {s.leg} → {s.leg + 1} "
                           f"at {s.xy[1]:.7f}, {s.xy[0]:.7f} · height {s.corrected:.2f} m")
    warnings = [
        "Sampled straight legs and linear heights only. Check obstacles, launch elevation, "
        "approach, return and aircraft settings independently. Tolerance excludes DEM and flight errors."
    ]
    if not dem.local:
        warnings.append("Copernicus is a surface model. Trees, structures and recent terrain "
                        "changes can bias AGL. Verify against a current survey.")
    if mission.curved:
        warnings.append("Curved flight enabled. DJI Fly may depart from the modeled lines.")
    if missing := sorted(LIMITS - limits.keys()):
        warnings.append("Aircraft limits unchecked — " + ", ".join(missing))
    if clearance < p.route[0].target - p.tolerance:
        warnings.append("Modeled approach clearance falls below the survey target band.")
    errors = []
    if p.max_error > p.tolerance or min(new) <= 0:
        errors.append("Survey fails the requested tolerance or crosses the modeled surface")
    if clearance <= 0:
        errors.append("Constant-altitude approach intersects the modeled surface")
    for key, limit in limits.items():
        actual = metrics[key]
        if (actual < limit if key.startswith("min_") else actual > limit):
            errors.append(f"{key} limit {limit} violated by modeled value {actual:.6g}")
    return summary, warnings, errors


def process(path, args, takeoff, tolerance, local, limits):
    if path.suffix.lower() != ".kmz":
        raise ValueError("Expected a .kmz file")
    mission = Mission(path.read_bytes())
    with Elevation(local) as dem:
        profile = analyze(mission.points, dem, takeoff, args.agl, tolerance)
        summary, warnings, errors = review(mission, profile, dem, limits)
        for line in summary:
            print(" ", line)
        for warning in warnings:
            print("  Warning —", warning)
        if args.report or args.write:
            folder = args.output_dir or path.parent / "corrected"
            outputs = {
                folder / f"{path.stem}.csv": csv_report(profile, dem),
                folder / f"{path.stem}.html": html_report(path.name, profile, summary,
                                                           warnings, errors),
            }
            if args.write and not errors:
                outputs[folder / path.name] = mission.encode(profile.route)
            folder.mkdir(parents=True, exist_ok=True)
            for dest, data in list(outputs.items()):
                if dest.exists() and dest.suffix in (".html", ".csv") and dest.read_bytes() == data:
                    del outputs[dest]
                elif dest.exists():
                    raise ValueError(f"{dest} exists. Choose a new --output-dir")
            for dest, data in outputs.items():
                with dest.open("xb") as stream:
                    stream.write(data)
                print("  Saved", dest)
        if errors:
            raise ValueError("Export blocked — " + ", ".join(errors))


def run(args):
    try:
        settings = options(args)
    except (OSError, ValueError, TypeError, AttributeError, OverflowError) as e:
        print(f"rc2 terrain: {e}", file=sys.stderr)
        return 1
    failed = False
    for path in args.plans:
        print(path, flush=True)
        try:
            process(path, args, *settings)
        except (MTPError, BadZipFile, HTTPException, OSError, ValueError, ParseError, RasterioError,
                ProjError, OverflowError) as e:
            print(f"rc2 terrain: {path}: {e}", file=sys.stderr)
            failed = True
    return int(failed)
