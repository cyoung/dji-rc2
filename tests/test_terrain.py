import csv
import io
import json
import zipfile
from xml.etree import ElementTree as ET

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from rc2_explorer import cli, elevation, terrain
from rc2_explorer.elevation import Elevation
from rc2_explorer.profile import analyze
from rc2_explorer.waylines import (
    HEADING, KML, NS, PASS, TEMPLATE, TURN, WAYLINES, WPML, Mission, field,
)

START = (3.0, 1.0)
STEP = 0.0001


def kmz(mode="relativeToStartPoint"):
    def point(i, heading):
        return f"""<Placemark>
          <Point><coordinates>{START[0] + (i+1)*10*STEP},{START[1]}</coordinates></Point>
          <w:index>{i}</w:index><w:executeHeight>50</w:executeHeight>
          <w:waypointSpeed>2</w:waypointSpeed>
          <w:waypointHeadingParam>
            <w:waypointHeadingMode>smoothTransition</w:waypointHeadingMode>
            <w:waypointHeadingAngle>{heading}</w:waypointHeadingAngle>
          </w:waypointHeadingParam>
          <w:waypointTurnParam>
            <w:waypointTurnMode>{PASS}</w:waypointTurnMode>
            <w:waypointTurnDampingDist>0</w:waypointTurnDampingDist>
          </w:waypointTurnParam><w:useStraightLine>0</w:useStraightLine>
          <w:actionGroup>
            <w:actionGroupStartIndex>{i}</w:actionGroupStartIndex>
            <w:actionGroupEndIndex>1</w:actionGroupEndIndex>
            <w:action><w:actionActuatorFunc>gimbalRotate</w:actionActuatorFunc></w:action>
          </w:actionGroup></Placemark>"""

    xml = f"""<kml xmlns="{KML}" xmlns:w="{WPML}"><Document>
        <w:missionConfig><w:finishAction>noAction</w:finishAction></w:missionConfig>
        <Folder><w:executeHeightMode>{mode}</w:executeHeightMode>
        {point(0, 170)}{point(1, -170)}</Folder></Document></kml>"""
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as z:
        z.writestr(TEMPLATE, f'<kml xmlns="{KML}"><Document/></kml>')
        z.writestr(WAYLINES, xml)
        z.writestr("other.txt", b"example")
    return output.getvalue()


def raster(tmp_path, heights):
    path = tmp_path / "site.tif"
    transform = from_origin(START[0] - STEP / 2, START[1] + 2.5 * STEP, STEP, STEP)
    with rasterio.open(path, "w", driver="GTiff", crs="EPSG:4326", transform=transform,
                       width=len(heights), height=5, count=1, dtype="float32", nodata=-9999) as ds:
        ds.write(np.tile(heights, (5, 1)).astype("float32"), 1)
        ds.update_tags(DATE_ACQUIRED="2025-10-04")
    return path


def analyze_dem(tmp_path, heights, agl=None):
    mission = Mission(kmz())
    with Elevation(raster(tmp_path, heights)) as dem:
        return analyze(mission.points, dem, START, agl, 3)


def hill(amplitude=12):
    return [100 + amplitude * max(0, 1 - abs(i - 15) / 5) for i in range(22)]


def test_flat_slope_and_override(tmp_path):
    flat = analyze_dem(tmp_path, [100] * 22)
    assert [s.corrected for s in flat.route] == [50, 50]
    slope = analyze_dem(tmp_path, list(range(100, 122)), agl=40)
    assert [s.corrected for s in slope.route] == [50, 60]
    assert slope.max_error < 0.001
    assert 110 < slope.approach[-1][0] < 112


@pytest.mark.parametrize("amplitude", [-12, 12])
def test_split_and_remap(tmp_path, amplitude):
    profile = analyze_dem(tmp_path, hill(amplitude))
    assert profile.max_error <= 3
    assert [p.original for p in profile.route] == [0, None, 1]
    assert profile.route[1].corrected == pytest.approx(50 + amplitude, abs=1)
    original = kmz()
    output = Mission(original).encode(profile.route)
    with zipfile.ZipFile(io.BytesIO(output)) as z, zipfile.ZipFile(io.BytesIO(original)) as src:
        assert z.testzip() is None
        for name in ("other.txt", TEMPLATE):
            assert z.read(name) == src.read(name)
        root = ET.fromstring(z.read(WAYLINES))
        nodes = root.findall(".//Placemark", NS)
        assert [field(n, "w:index").text for n in nodes] == ["0", "1", "2"]
        assert [field(n, "w:executeHeight").text for n in nodes] == [
            str(s.corrected) for s in profile.route]
        assert len(root.findall(".//w:action", NS)) == 2
        assert not nodes[1].findall("w:actionGroup", NS)
        assert [n.text for n in root.findall(".//w:actionGroupStartIndex", NS)] == ["0", "2"]
        assert [n.text for n in root.findall(".//w:actionGroupEndIndex", NS)] == ["2", "2"]
        assert abs(float(field(nodes[1], HEADING).text)) > 179
        assert field(nodes[1], TURN).text == PASS
        assert field(root, ".//w:finishAction").text == "noAction"
    with pytest.raises(ValueError, match="Already"):
        Mission(output)


def test_missing_data_and_bad_modes(tmp_path):
    with pytest.raises(ValueError, match="coverage"):
        analyze_dem(tmp_path, [100] * 17)
    with pytest.raises(ValueError, match="NoData"):
        analyze_dem(tmp_path, [100] * 15 + [-9999] + [100] * 6)
    with pytest.raises(ValueError, match="relativeToStartPoint"):
        Mission(kmz("EGM96"))


@pytest.mark.parametrize("start,epsg", [((3, 1), 32631), ((-9, -45), 32729)])
def test_projected_raster_bilinear(tmp_path, start, epsg):
    from pyproj import Transformer

    path = tmp_path / "utm.tif"
    x, y = Transformer.from_crs(4326, epsg, always_xy=True).transform(*start)
    with rasterio.open(path, "w", driver="GTiff", crs=f"EPSG:{epsg}",
                       transform=from_origin(x - 1, y + 1, 1, 1), width=2,
                       height=2, count=1, dtype="float32") as ds:
        ds.write(np.array([[10, 20], [30, 40]], dtype="float32"), 1)
    with Elevation(path) as dem:
        assert dem.resolution(*start) == pytest.approx((1, 1), abs=0.002)
        assert dem.height(*start) == pytest.approx(25)


@pytest.mark.parametrize("lon,lat,tile", [
    (12.5, 45.5, "N45_00_E012"),
    (-0.1, -0.1, "S01_00_W001"),
    (135.5, -25.5, "S26_00_E135"),
    (-123.5, 49.5, "N49_00_W124"),
])
def test_tile_name(lon, lat, tile):
    assert elevation.tile_name(lon, lat) == f"Copernicus_DSM_COG_10_{tile}_00_DEM"


def test_download_cache(tmp_path, monkeypatch):
    name = elevation.tile_name(*START)
    monkeypatch.setattr(elevation, "CACHE", tmp_path / "cache")
    urls = []
    data = raster(tmp_path, hill()).read_bytes()

    def fetch(url, timeout):
        urls.append(url)
        return io.BytesIO(data)

    monkeypatch.setattr(elevation, "urlopen", fetch)
    assert elevation.download(name).read_bytes() == data
    assert elevation.download(name).read_bytes() == data
    assert len(urls) == 1


def test_site_selection_and_overrides(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValueError, match="--takeoff"):
        terrain.options(cli.parse_args(["terrain", "survey.kmz"]))

    for name, location in [("rc2", [45, -90]), ("site", [-45, 120])]:
        settings = {"takeoff": location, "elevation_source": f"{name}.tif"}
        (tmp_path / f"{name}.json").write_text(json.dumps({"terrain": settings}))
    args = ["--config", "site.json", "terrain", "survey.kmz"]
    takeoff, _, dem, _ = terrain.options(cli.parse_args(args))
    assert takeoff == (120, -45) and dem.name == "site.tif"
    args += ["--takeoff", "10", "-20", "--dem", "override.tif"]
    takeoff, _, dem, _ = terrain.options(cli.parse_args(args))
    assert takeoff == (-20, 10) and dem.name == "override.tif"


def command(tmp_path, limits=None, heights=None):
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"terrain": {"takeoff": START[::-1], "limits": limits or {}}}))
    (tmp_path / "plan.kmz").write_bytes(kmz())
    dem = raster(tmp_path, heights or hill())
    return ["--config", str(cfg), "terrain", str(tmp_path / "plan.kmz"), "--dem", str(dem)]


def test_batch_cli(tmp_path, monkeypatch, capsys):
    args = command(tmp_path)
    folder = tmp_path / "corrected"
    source = (tmp_path / "plan.kmz").read_bytes()
    monkeypatch.setattr("sys.argv", ["rc2", *args])
    with pytest.raises(SystemExit) as status:
        cli.main()
    assert status.value.code == 0
    assert not folder.exists()
    second = tmp_path / "two.kmz"
    second.write_bytes(source)
    broken = tmp_path / "bad.kmz"
    broken.write_bytes(b"not a kmz")
    assert terrain.run(cli.parse_args([*args[:3], str(broken), str(second),
                                       *args[3:], "--write"])) == 1
    assert "bad.kmz" in capsys.readouterr().err
    for name in ("plan", "two"):
        assert (folder / f"{name}.kmz").exists()
        assert (tmp_path / f"{name}.kmz").read_bytes() == source
        with (folder / f"{name}.csv").open() as f:
            rows = list(csv.DictReader(f))
        assert len(rows) == 3 and rows[1]["inserted"] == "True"
        assert rows[1]["acquisition"] == "2025-10-04"
        html = (folder / f"{name}.html").read_text()
        assert "Curved" in html and "Approach" in html and "type=\"range\"" in html
    assert terrain.run(cli.parse_args([*args, "--write"])) == 1
    assert "exists" in capsys.readouterr().err


@pytest.mark.parametrize("limit", [
    {"max_waypoints": 2}, {"min_spacing_m": 80}, {"max_height_m": 55},
    {"min_height_m": 51}, {"max_climb_mps": 0.1}, {"max_descent_mps": 0.1},
])
def test_limit_blocks_export(tmp_path, limit):
    args = command(tmp_path, limit)
    assert terrain.run(cli.parse_args([*args, "--write"])) == 1
    assert not (tmp_path / "corrected/plan.kmz").exists()
    assert "EXPORT BLOCKED" in (tmp_path / "corrected/plan.html").read_text()


def test_approach_intersection(tmp_path):
    heights = hill()
    heights[5] = 180
    args = command(tmp_path, heights=heights)
    assert terrain.run(cli.parse_args([*args, "--write"])) == 1
    assert not (tmp_path / "corrected/plan.kmz").exists()


def test_level_approach_uses_peak_and_takeoff_datum(tmp_path):
    from rc2_explorer.planner import approach_preview

    heights = [100] * 22
    heights[4:7] = [112.04] * 3
    p = analyze_dem(tmp_path, heights, agl=40)
    a = p.transit
    assert a.required == 52.1
    assert a.clearance == pytest.approx(27.96, abs=.001)
    assert 40 < a.peak_distance < 70
    view = approach_preview(p, {"max_height_m": 50})
    assert view["overLimit"]
    assert max(row[1] for row in view["chart"]) == a.rise
    assert view["chart"][0][2] == 40
    p.approach = [(0, p.launch)]
    assert approach_preview(p, {}) is None
    assert "No horizontal transit" in p.transit.brief()


def test_downhill_approach_includes_launch(tmp_path):
    p = analyze_dem(tmp_path, list(range(122, 100, -1)))
    assert p.transit.required == 50
    assert p.transit.peak_distance == 0
    assert p.transit.clearance == 40


def test_report_then_write_and_reject_overwrite(tmp_path):
    args = command(tmp_path) + ["--agl", "42", "--tolerance", "1"]
    output = tmp_path / "corrected/plan.kmz"
    assert terrain.run(cli.parse_args([*args, "--report"])) == 0
    assert not output.exists()
    assert terrain.run(cli.parse_args([*args, "--write"])) == 0
    with zipfile.ZipFile(output) as z:
        root = ET.fromstring(z.read(WAYLINES))
        assert root.findtext(".//w:executeHeight", namespaces=NS) == "42.0"
    assert terrain.run(cli.parse_args([*args, "--write"])) == 1


def test_repeated_splits(tmp_path):
    heights = hill()
    heights[12], heights[18] = 90, 90
    profile = analyze_dem(tmp_path, heights)
    assert len(profile.route) >= 5
    assert profile.max_error <= 3
    assert all(a.distance < b.distance for a, b in zip(profile.route, profile.route[1:]))
