"""Local-only interactive survey planning API and browser launcher."""

import base64
import io
import itertools
import math
import os
import shutil
import webbrowser
import zipfile
from http.client import HTTPException as HTTPError
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from uuid import uuid4

import rasterio
import uvicorn
from dotenv import dotenv_values
from fastapi import FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, PositiveFloat
from pyproj.exceptions import ProjError
from shapely.errors import GEOSException
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import config
from .elevation import GEOD, Elevation
from .flights import MAX_FLIGHTS, split_flights, travel_seconds
from .mission_builder import build_mission
from .profile import analyze
from .survey import generate
from .terrain import review, validate_limits
from .terrain_report import csv_report

WEB = Path(__file__).with_name("web")
ERRORS = (ValueError, OSError, HTTPError, rasterio.errors.RasterioError, ProjError, GEOSException)


class Plan(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False, extra="forbid")
    boundary: list[tuple[float, float]] = Field(min_length=3, max_length=256)
    takeoff: tuple[float, float]
    spacing: PositiveFloat = 11
    bearing: float = Field(default=90, ge=0, le=360)
    agl: PositiveFloat = 50
    speed: PositiveFloat = 1.5
    max_flight_minutes: PositiveFloat = 35
    pitch: float = Field(default=-90, ge=-90, le=0)
    tolerance: float = Field(default=3, ge=0.000001)
    source: str = "copernicus"

    def survey(self):
        return generate(
            self.boundary, self.takeoff, self.spacing, self.bearing, self.agl, self.speed
        )


class Archive(BaseModel):
    name: str = Field(min_length=1, max_length=80, pattern=r"^[^/\\:\x00-\x1f]+$")
    files: list[str] = Field(min_length=2, max_length=MAX_FLIGHTS)


def geometry(survey):
    return {
        "area": survey.area,
        "passes": survey.passes,
        "legs": survey.legs,
        "points": [p.xy for p in survey.points],
    }


def approach_preview(p, limits):
    transit = p.transit
    if not transit.distance:
        return None
    bearing = GEOD.inv(*p.takeoff, *p.route[0].xy)[0]
    rows = []
    stride = math.ceil(len(p.approach) / 1500)
    for i, (d, elevation) in enumerate(p.approach):
        if i % stride == 0 or d in (transit.peak_distance, transit.distance):
            lon, lat, _ = GEOD.fwd(*p.takeoff, bearing, d)
            rows.append([d, elevation - p.launch, transit.waypoint_height, lon, lat])
    return {
        "chart": rows,
        "peak": transit.peak_distance,
        "rise": transit.rise,
        "required": transit.required,
        "target": transit.target,
        "clearance": transit.clearance,
        "overLimit": transit.required > limits.get("max_height_m", math.inf),
    }


def corrected(plan, survey, dem, limits):
    flights = split_flights(survey, plan.takeoff, plan.speed, plan.max_flight_minutes * 60)
    # Bound total work, including each fresh approach, before sampling the DEM.
    step = min(5, min(dem.resolution(*plan.takeoff)) / 2)
    distance = 0
    for flight in flights:
        route = [plan.takeoff, *(wp.xy for wp in flight.points)]
        distance += sum(GEOD.inv(*a, *b)[2] for a, b in itertools.pairwise(route))
    if distance / step > 1_000_000:
        raise ValueError("Over one million terrain samples. Split the area or use a coarser DEM.")

    segments = []
    errors = []
    for i, flight in enumerate(flights, 1):
        try:
            segment = correct_flight(plan, flight, dem, limits)
        except ERRORS as exc:
            raise ValueError(f"Flight {i}: {exc}") from exc
        segments.append(segment)
        errors.extend(f"Flight {i}: {error}" for error in segment["errors"])
    if len(segments) == 1:
        return dict(**segments[0], segments=segments)
    if errors:
        for segment in segments:
            segment["kmz"] = None
    return dict(
        **geometry(survey),
        segments=segments,
        duration=sum(s["duration"] for s in segments),
        distance=sum(s["distance"] for s in segments),
        errors=errors,
        kmz=None,
    )


def correct_flight(plan, survey, dem, limits):
    mission = build_mission(survey.points, plan.pitch)
    p = analyze(mission.points, dem, plan.takeoff, plan.agl, plan.tolerance)
    summary, warnings, errors = review(mission, p, dem, limits)
    metrics = p.metrics(mission.points)
    agls = [p.agl(s) for s in p.survey]
    approach = p.approach[-1][0]
    duration = travel_seconds(approach, p.survey[-1].distance, plan.speed)
    if duration > plan.max_flight_minutes * 60:
        errors.append("Estimated travel exceeds max flight time. Adjust the time limit.")
    # Limit chart payload only. Always include selected waypoints.
    stride = max(1, math.ceil(len(p.survey) / 2000))
    chart = [
        [s.distance, s.elevation, p.launch + s.corrected, *s.xy]
        for i, s in enumerate(p.survey)
        if i % stride == 0 or s.selected
    ]
    if max(metrics["max_climb_mps"], metrics["max_descent_mps"]) > plan.speed * 0.5:
        warnings.append("Steep segment over 50% grade. Check vertical speeds before flying.")
    return dict(
        **geometry(survey),
        route=[
            {"xy": s.xy, "original": s.original, "height": s.corrected, "agl": p.agl(s)}
            for s in p.route
        ],
        chart=chart,
        launch=p.launch,
        distance=p.survey[-1].distance,
        approach=approach,
        transit=approach_preview(p, limits),
        duration=duration,
        agl=[min(agls), max(agls)],
        maxError=p.max_error,
        metrics=metrics,
        source=summary[0],
        approachSummary=summary[2],
        warnings=warnings,
        errors=errors,
        csv=csv_report(p, dem).decode(),
        kmz=None if errors else base64.b64encode(mission.encode(p.route)).decode("ascii"),
    )


def create_app(settings, directory):
    map_key = os.getenv("MAPTILER_KEY") or dotenv_values(".env").get("MAPTILER_KEY")
    limits = validate_limits(settings.get("limits", {}))
    configured = settings.get("elevation_source", "copernicus")
    sources = {"copernicus": (None, "Copernicus GLO-30")}
    if configured != "copernicus":
        sources["configured"] = (Path(configured), Path(configured).name)
    # A browser may provide only an upload token, never a server file path.
    processing = Lock()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    @app.middleware("http")
    async def same_origin(request: Request, call_next):
        origin = request.headers.get("origin")
        if origin and origin != f"http://{request.headers['host']}":
            return JSONResponse({"detail": "Local requests only"}, status_code=403)
        return await call_next(request)

    @app.get("/api/config")
    def defaults():
        return {
            "takeoff": settings.get("takeoff"),
            "tolerance": settings.get("tolerance_m", 3),
            "configured": sources.get("configured", (None, None))[1],
            "mapKey": map_key,
        }

    @app.post("/api/dem")
    def upload(file: UploadFile):
        token = uuid4().hex
        path = directory / (token + ".tif")
        try:
            with path.open("xb") as dest:
                shutil.copyfileobj(file.file, dest)
            with rasterio.open(path, driver="GTiff") as ds:
                if ds.count != 1 or not ds.crs:
                    raise ValueError("Choose a single-band GeoTIFF with a CRS")
        except ERRORS as exc:
            path.unlink(missing_ok=True)
            raise HTTPException(422, f"Cannot read elevation file. {exc}") from exc
        sources[token] = (path, Path(file.filename or "terrain.tif").name)
        return {"token": token}

    @app.post("/api/route")
    def draft(plan: Plan):
        try:
            return geometry(plan.survey())
        except ERRORS as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/api/plan")
    def calculate(plan: Plan):
        if plan.source not in sources:
            raise HTTPException(422, "Select your terrain GeoTIFF again")
        local, name = sources[plan.source]
        try:
            survey = plan.survey()
            with processing, Elevation(local) as dem:
                if local:
                    dem.source = name
                return corrected(plan, survey, dem, limits)
        except ERRORS as exc:
            raise HTTPException(422, f"Terrain check failed. {exc}") from exc

    @app.post("/api/archive")
    def archive(bundle: Archive):
        # Package the exact reviewed bytes, even if the project was renamed.
        out = io.BytesIO()
        count = len(bundle.files)
        width = max(2, len(str(count)))
        with zipfile.ZipFile(out, "w") as z:
            for i, encoded in enumerate(bundle.files, 1):
                try:
                    data = base64.b64decode(encoded, validate=True)
                except ValueError as exc:
                    raise HTTPException(422, f"Invalid flight {i}") from exc
                z.writestr(f"{bundle.name} - {i:0{width}} of {count:0{width}}.kmz", data)
        return Response(out.getvalue(), media_type="application/zip")

    app.mount("/", StaticFiles(directory=WEB, html=True))
    return app


def serve(args):
    if not 1 <= args.port <= 65535:
        raise SystemExit("rc2 planner: choose a port from 1 to 65535")
    url = f"http://127.0.0.1:{args.port}/"

    class PlannerServer(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets)
            if self.started:
                print(f"Flight planner at {url}", flush=True)
                if not args.no_browser:
                    webbrowser.open(url)

    with TemporaryDirectory(prefix="rc2-planner-") as tmp:
        app = create_app(config.load(args.config).get("terrain", {}), Path(tmp))
        PlannerServer(uvicorn.Config(app, host="127.0.0.1", port=args.port, access_log=False)).run()
