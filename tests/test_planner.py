import base64
import csv
import io
import json
import os
import socket
import threading
import time
import zipfile
from xml.etree import ElementTree as ET

import numpy as np
import pytest
import rasterio
import uvicorn
from fastapi.testclient import TestClient
from rasterio.transform import from_origin
from shapely import LineString, Polygon

from rc2_explorer.cli import parse_args
from rc2_explorer.planner import Plan, create_app
from rc2_explorer.waylines import MARKER, NS, TEMPLATE, WAYLINES

RECT = [(3, 1), (3.001, 1), (3.001, 1.001), (3, 1.001)]
PARAMS = {
    "boundary": RECT,
    "takeoff": [3, 1],
    "spacing": 20,
    "speed": 2.3,
    "pitch": -61,
    "agl": 45,
    "tolerance": 1,
    "source": "configured",
}


@pytest.fixture
def site(tmp_path):
    path = tmp_path / "surface.tif"
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        dtype="float32",
        count=1,
        width=200,
        height=200,
        transform=from_origin(2.99, 1.01, 0.0001, 0.0001),
        crs=4326,
    ) as ds:
        data = np.full((200, 200), 100, dtype="float32")
        data[:, 105] = 110
        ds.write(data, 1)
    return {"takeoff": [1, 3], "elevation_source": str(path)}


def test_planner_map_key(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("MAPTILER_KEY", raising=False)

    def map_key():
        with TestClient(create_app({}, tmp_path), base_url="http://localhost") as client:
            return client.get("/api/config").json()["mapKey"]

    assert map_key() is None
    (tmp_path / ".env").write_text('MAPTILER_KEY="file-key"\n')
    assert map_key() == "file-key"
    monkeypatch.setenv("MAPTILER_KEY", "shell-key")
    assert map_key() == "shell-key"


def test_lawnmower():
    assert parse_args(["planner"]).port == 8765
    grid = Plan(**PARAMS).survey()
    assert grid.area == pytest.approx(12307, abs=5)
    assert grid.passes == 6
    assert grid.legs == [0, 2, 4, 6, 8, 10]
    assert [round(p.heading) for p in grid.points[::2]] == [90, -90] * 3
    north_south = Plan(**PARAMS, bearing=0).survey()
    assert [abs(round(north_south.points[i].heading)) for i in north_south.legs] == [0, 180] * 3
    other = Plan(**{**PARAMS, "takeoff": RECT[2]}).survey()
    assert grid.points[0].xy[1] < other.points[0].xy[1]
    assert other.points[0].heading == pytest.approx(-90, abs=0.01)


@pytest.mark.parametrize("bearing", [0, 45, 90, 127])
def test_concave_connections(bearing):
    # A U-shaped area with multiple disjoint spans in a single row.
    ring = [
        RECT[0],
        RECT[1],
        RECT[2],
        (3.0007, 1.001),
        (3.0007, 1.0002),
        (3.0003, 1.0002),
        (3.0003, 1.001),
        RECT[3],
    ]
    grid = Plan(**{**PARAMS, "boundary": ring, "bearing": bearing}).survey()
    assert Polygon(ring).buffer(1e-9).covers(LineString([wp.xy for wp in grid.points]))
    if bearing == 90:
        assert grid.passes > 6 and len(grid.points) > 2 * grid.passes


def test_corrected_exports_match_preview(site, tmp_path):
    with TestClient(create_app(site, tmp_path), base_url="http://localhost") as client:
        assert client.get("/").status_code == 200
        assert client.get("/api/config").json()["configured"] == "surface.tif"
        preview = client.post("/api/plan", json=PARAMS).json()
        assert preview["maxError"] <= 1 and not preview["errors"]
        route = preview["route"]
        assert len(route) > len(preview["points"])
        assert len(list(csv.DictReader(io.StringIO(preview["csv"])))) == len(route)
        with zipfile.ZipFile(io.BytesIO(base64.b64decode(preview["kmz"]))) as z:
            assert not z.testzip() and z.comment == MARKER
            template = ET.fromstring(z.read(TEMPLATE))
            root = ET.fromstring(z.read(WAYLINES))
        for doc in (root, template):
            assert doc.findtext(".//w:finishAction", namespaces=NS) == "noAction"
            assert doc.findtext(".//w:executeRCLostAction", namespaces=NS) == "hover"
        nodes = root.findall(".//Placemark", NS)
        assert len(nodes) == len(route)
        for i, (pm, sample) in enumerate(zip(nodes, route)):
            assert int(pm.findtext("w:index", namespaces=NS)) == i
            assert float(pm.findtext("w:executeHeight", namespaces=NS)) == sample["height"]
            assert float(pm.findtext("w:waypointSpeed", namespaces=NS)) == 2.3
            coords = pm.findtext("Point/coordinates", namespaces=NS)
            assert tuple(map(float, coords.split(","))) == pytest.approx(sample["xy"], abs=1e-10)
            if sample["original"] is None:
                assert not pm.findall("w:actionGroup", NS)
            else:
                assert float(pm.findtext(".//w:gimbalPitchRotateAngle", namespaces=NS)) == -61
        index = next(i for i, r in enumerate(route) if r["original"] == 1)
        assert (
            int(
                nodes[0]
                .findall("w:actionGroup", NS)[1]
                .findtext("w:actionGroupEndIndex", namespaces=NS)
            )
            == index
        )


@pytest.mark.parametrize("settings, minutes", [({}, 35), ({"max_flight_minutes": 25}, 25)])
def test_time_budget(site, tmp_path, settings, minutes):
    with TestClient(create_app(site, tmp_path), base_url="http://localhost") as client:
        plan = {**PARAMS, "speed": 0.3, **settings}
        result = client.post("/api/plan", json=plan).json()
        assert not result["errors"] and len(result["segments"]) > 1
        assert all(s["kmz"] and s["duration"] <= minutes * 60 for s in result["segments"])


def test_split_exports(site, tmp_path):
    with TestClient(create_app(site, tmp_path), base_url="http://localhost") as client:
        full = client.post("/api/plan", json=PARAMS).json()
        assert Plan(**PARAMS).max_flight_minutes == 35
        assert len(full["segments"]) == 1 and full["segments"][0]["kmz"] == full["kmz"]
        plan = {**PARAMS, "max_flight_minutes": 2.5}
        result = client.post("/api/plan", json=plan).json()
        flights = result["segments"]
        assert len(flights) == 3 and not result["errors"] and not result["kmz"]
        assert result["duration"] == pytest.approx(sum(f["duration"] for f in flights))
        assert result["duration"] > full["duration"]
        assert result["distance"] == pytest.approx(full["distance"])
        joined = flights[0]["points"] + [p for f in flights[1:] for p in f["points"][1:]]
        assert joined == full["points"]
        for a, b in zip(flights, flights[1:]):
            assert a["route"][-1]["xy"] == b["route"][0]["xy"]
            assert a["route"][-1]["height"] == b["route"][0]["height"]
        bundle = {"name": "North Field", "files": [f["kmz"] for f in flights]}
        archive = client.post("/api/archive", json=bundle)
        with zipfile.ZipFile(io.BytesIO(archive.content)) as z:
            assert z.namelist() == [f"North Field - {i:02} of 03.kmz" for i in range(1, 4)]
            for name, flight in zip(z.namelist(), flights):
                assert flight["duration"] <= 150
                assert flight["duration"] == pytest.approx(
                    flight["approach"] / 2.5 + flight["distance"] / PARAMS["speed"]
                )
                assert flight["transit"]["chart"][-1][0] == flight["approach"]
                assert len(list(csv.DictReader(io.StringIO(flight["csv"])))) == len(flight["route"])
                assert z.read(name) == base64.b64decode(flight["kmz"])
                with zipfile.ZipFile(io.BytesIO(z.read(name))) as kmz:
                    assert kmz.comment == MARKER and not kmz.testzip()
                    nodes = ET.fromstring(kmz.read(WAYLINES)).findall(".//Placemark", NS)
                    assert len(nodes) == len(flight["route"])
                    assert len(nodes[0].findall("w:actionGroup", NS)) == 2
                    for i, pm in enumerate(nodes):
                        assert int(pm.findtext("w:index", namespaces=NS)) == i
                        height = float(pm.findtext("w:executeHeight", namespaces=NS))
                        assert height == flight["route"][i]["height"]
                        for group in pm.findall("w:actionGroup", NS):
                            assert int(group.findtext("w:actionGroupEndIndex", namespaces=NS)) < len(nodes)
        assert client.post("/api/archive", json={**bundle, "name": "../flight"}).status_code == 422


def test_flight_limits(site, tmp_path):
    plan = {**PARAMS, "max_flight_minutes": 2.5}
    for limit in [13, 12]:
        site["limits"] = {"max_waypoints": limit}
        with TestClient(create_app(site, tmp_path), base_url="http://localhost") as client:
            result = client.post("/api/plan", json=plan).json()
            if limit == 13:
                assert not result["errors"] and all(f["kmz"] for f in result["segments"])
            else:
                assert result["errors"][0].startswith("Flight 1: max_waypoints")
                assert not result["segments"][-1]["errors"]
                assert all(not f["kmz"] for f in result["segments"])
            too_short = client.post("/api/plan", json={**plan, "max_flight_minutes": 0.001})
            assert too_short.status_code == 422 and "Flight 1: approach" in too_short.json()["detail"]


def test_reject_and_block(site, tmp_path):
    site["limits"] = {"max_waypoints": 5}
    with TestClient(create_app(site, tmp_path), base_url="http://localhost") as client:
        for patch in (
            {"boundary": RECT[::2] + RECT[1::2]},
            {"boundary": RECT[:2]},
            {"spacing": 0},
            {"speed": -1},
            {"max_flight_minutes": 0},
            {"max_flight_minutes": -1},
            {"max_flight_minutes": "nan"},
            {"pitch": 1},
            {"source": "/unknown"},
            {"takeoff": [3.1, 1.1]},
        ):
            assert client.post("/api/plan", json={**PARAMS, **patch}).status_code == 422
        assert client.post("/api/dem", files={"file": ("wrong.tif", b"broken")}).status_code == 422
        assert (
            client.post(
                "/api/plan", json=PARAMS, headers={"origin": "https://example.com"}
            ).status_code
            == 403
        )
        file = (tmp_path / "surface.tif").read_bytes()
        token = client.post("/api/dem", files={"file": ("terrain.tif", file)}).json()["token"]
        preview = client.post("/api/plan", json={**PARAMS, "source": token}).json()
        assert preview["errors"] and not preview["kmz"] and preview["csv"]
        assert "terrain.tif" in preview["source"]


@pytest.mark.skipif(not os.getenv("RC2_BROWSER_TEST"), reason="requires Chrome")
def test_browser(site, tmp_path):
    from playwright.sync_api import sync_playwright

    with socket.socket() as sock, sync_playwright() as pw:
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(create_app(site, tmp_path), log_level="error"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.05)
            browser = pw.chromium.launch(channel="chrome")
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.set_default_timeout(5000)
            errors = []
            page.on("pageerror", lambda err: errors.append(str(err)))
            page.route("https://**", lambda route: route.abort())
            page.goto(f"http://127.0.0.1:{sock.getsockname()[1]}/")
            page.wait_for_selector(".home")
            page.click("#pin")
            page.mouse.click(820, 490)
            page.click("#draw")
            for x, y in [(710, 310), (850, 310), (850, 450), (710, 450)]:
                page.mouse.click(x, y)
            page.click("#finish")
            page.wait_for_selector("#export:enabled")
            page.click("#edit")
            page.wait_for_timeout(400)
            handle = page.locator(".marker-icon:not(.marker-icon-middle)").first.bounding_box()
            x, y = handle["x"] + handle["width"] / 2, handle["y"] + handle["height"] / 2
            page.mouse.move(x, y)
            page.mouse.down()
            page.mouse.move(x + 10, y + 10, steps=5)
            page.mouse.up()
            page.wait_for_selector("#undo:enabled")
            page.click("#edit")
            page.fill("#agl", "60")
            assert page.is_disabled("#export")
            page.wait_for_selector("#export:enabled")
            page.hover("#plot")
            assert "AGL" in page.inner_text("#readout")
            assert "above takeoff" in page.inner_text("#approachCard")
            page.click("#toggleApproach")
            assert "Approach" in page.inner_text("#profileTitle")
            assert page.locator("#plot circle").count() == 1
            page.click("#toggleApproach")
            assert "Survey" in page.inner_text("#profileTitle")
            before = page.inner_text("#metrics")
            with page.expect_download() as dl:
                page.click("#save")
            project = tmp_path / "test.geojson"
            dl.value.save_as(project)
            page.click("#clear")
            assert page.is_disabled("#export")
            page.set_input_files("#project", project)
            page.wait_for_selector("#export:enabled")
            assert page.inner_text("#metrics") == before
            page.click("#export")
            assert "above takeoff" in page.inner_text("#reviewApproach")
            with page.expect_download() as dl:
                page.click("#download")
            with zipfile.ZipFile(dl.value.path()) as z:
                assert z.testzip() is None and z.comment == MARKER
            page.select_option("#source", "upload")
            assert page.is_disabled("#export")
            page.set_input_files("#dem", site["elevation_source"])
            page.wait_for_selector("#export:enabled")
            with page.expect_download() as dl:
                page.click("#save")
            custom = tmp_path / "custom.geojson"
            dl.value.save_as(custom)
            page.set_input_files("#project", custom)
            page.get_by_text("Choose a GeoTIFF to run the terrain check.").wait_for()
            assert page.is_disabled("#export")
            page.set_input_files("#dem", site["elevation_source"])
            page.wait_for_selector("#export:enabled")
            with page.expect_download() as dl:
                page.click("#csv")
            assert "surface.tif" in dl.value.path().read_text()
            # Open an older project, then split, review and export its flights.
            legacy = json.loads(project.read_text())
            legacy["features"][0]["geometry"]["coordinates"] = [[*RECT, RECT[0]]]
            properties = legacy["features"][0]["properties"]
            del properties["max_flight_minutes"]
            properties.update(speed=2.3, spacing=20, agl=45, tolerance=1)
            legacy["features"][1]["geometry"]["coordinates"] = PARAMS["takeoff"]
            project.write_text(json.dumps(legacy))
            page.fill("#max_flight_minutes", "0")
            assert page.is_disabled("#export")
            page.set_input_files("#project", project)
            page.wait_for_selector("#export:enabled")
            assert page.input_value("#max_flight_minutes") == "35"
            east = page.get_by_role("button", name="East–West")
            north = page.get_by_role("button", name="North–South")
            assert east.get_attribute("aria-pressed") == "true"
            north.click()
            assert page.input_value("#bearing") == "0"
            page.wait_for_selector("#export:enabled")
            with page.expect_download() as dl:
                page.click("#save")
            north_project = tmp_path / "north.geojson"
            dl.value.save_as(north_project)
            page.fill("#bearing", "45")
            assert page.locator("#directions .active").count() == 0
            page.set_input_files("#project", north_project)
            page.wait_for_selector("#export:enabled")
            assert north.get_attribute("aria-pressed") == "true"
            east.click()
            assert page.input_value("#bearing") == "90"
            page.fill("#max_flight_minutes", "2.5")
            page.wait_for_selector("#flightList button")
            assert "3 flights" in page.inner_text("#total")
            page.locator("#flightList button").nth(1).click()
            assert page.input_value("#reviewFlight") == "1"
            with page.expect_download() as dl:
                page.click("#save")
            saved = json.loads(dl.value.path().read_text())
            assert saved["features"][0]["properties"]["max_flight_minutes"] == 2.5
            page.click("#export")
            page.fill("#name", "North Field")
            page.select_option("#reviewFlight", "2")
            with page.expect_download() as single:
                page.click("#download")
            assert single.value.suggested_filename == "North Field - 03 of 03.kmz"
            with page.expect_download() as bundle:
                page.click("#downloadAll")
            assert bundle.value.suggested_filename == "North Field.zip"
            with zipfile.ZipFile(bundle.value.path()) as z:
                assert len(z.namelist()) == 3
                assert z.read(single.value.suggested_filename) == single.value.path().read_bytes()
            assert not errors
            browser.close()
        finally:
            server.should_exit = True
            thread.join(timeout=4)
