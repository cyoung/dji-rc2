import base64
import csv
import io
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


def test_reject_and_block(site, tmp_path):
    site["limits"] = {"max_waypoints": 5}
    with TestClient(create_app(site, tmp_path), base_url="http://localhost") as client:
        for patch in (
            {"boundary": RECT[::2] + RECT[1::2]},
            {"boundary": RECT[:2]},
            {"spacing": 0},
            {"speed": -1},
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
            assert not errors
            browser.close()
        finally:
            server.should_exit = True
            thread.join(timeout=4)
