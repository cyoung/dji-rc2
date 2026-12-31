"""Read and rewrite the single-wayline DJI Fly KMZ format."""

import io
import math
import zipfile
from copy import deepcopy
from dataclasses import dataclass
from xml.etree import ElementTree as ET

from .missions import check_kmz

KML = "http://www.opengis.net/kml/2.2"
WPML = "http://www.dji.com/wpmz/1.0.2"
NS = {"": KML, "w": WPML}
ET.register_namespace("", KML)
ET.register_namespace("wpml", WPML)
WAYLINES = "wpmz/waylines.wpml"
TEMPLATE = "wpmz/template.kml"
MARKER = b"rc2-terrain-v1"
HEADING = "w:waypointHeadingParam/w:waypointHeadingAngle"
TURN = "w:waypointTurnParam/w:waypointTurnMode"
PASS = "toPointAndPassWithContinuityCurvature"
STOP = "toPointAndStopWithContinuityCurvature"
REFERENCES = ("w:actionGroupStartIndex", "w:actionGroupEndIndex")


def field(node, path):
    matches = node.findall(path, NS)
    if len(matches) != 1 or not matches[0].text:
        raise ValueError(f"Missing or duplicated {path}")
    return matches[0]


def number(node, path):
    value = float(field(node, path).text)
    if not math.isfinite(value):
        raise ValueError(f"Invalid {path}")
    return value


def coordinates(lon, lat):
    if not (-180 <= lon < 180 and -90 < lat < 90):
        raise ValueError("Invalid longitude or latitude")
    return lon, lat


@dataclass(frozen=True)
class Waypoint:
    xy: tuple[float, float]
    height: float
    speed: float
    heading: float


def parse_point(node, index, count):
    if int(field(node, "w:index").text) != index:
        raise ValueError("Expected consecutive zero-based waypoint indices")
    xy = field(node, "Point/coordinates").text.split(",")
    if len(xy) != 2:
        raise ValueError("Expected longitude,latitude coordinates")
    if field(node, TURN).text not in (PASS, STOP):
        raise ValueError("Unsupported waypoint turn mode")
    if field(node, "w:waypointHeadingParam/w:waypointHeadingMode").text != "smoothTransition":
        raise ValueError("Unsupported waypoint heading mode")
    for group in node.findall("w:actionGroup", NS):
        start, end = (int(field(group, key).text) for key in REFERENCES)
        if not 0 <= start <= end < count:
            raise ValueError("Invalid action group range")
    speed = number(node, "w:waypointSpeed")
    if speed <= 0:
        raise ValueError("Expected positive waypoint speed")
    return Waypoint(coordinates(*map(float, xy)), number(node, "w:executeHeight"),
                    speed, number(node, HEADING))


class Mission:
    def __init__(self, data):
        check_kmz(data)
        self.data = data
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if archive.comment.endswith(MARKER):
                raise ValueError("Already terrain-corrected. Use the original KMZ")
            names = archive.namelist()
            if len(set(names)) != len(names) or TEMPLATE not in names:
                raise ValueError("Expected unique KMZ entries and a DJI template")
            template = ET.fromstring(archive.read(TEMPLATE))
            if template.findall(".//Folder", NS) or template.findall(".//Placemark", NS):
                raise ValueError("Templates containing a separate route are unsupported")
            self.root = ET.fromstring(archive.read(WAYLINES))
        folders = self.root.findall(".//Folder", NS)
        if len(folders) != 1:
            raise ValueError("Expected one wayline per KMZ")
        self.folder = folders[0]
        if field(self.folder, "w:executeHeightMode").text != "relativeToStartPoint":
            raise ValueError("Only relativeToStartPoint heights are supported")
        self.nodes = self.folder.findall("Placemark", NS)
        if len(self.nodes) < 2 or len(self.root.findall(".//Placemark", NS)) != len(self.nodes):
            raise ValueError("Expected at least two waypoints in one folder")
        self.points = [parse_point(node, i, len(self.nodes)) for i, node in enumerate(self.nodes)]
        self.curved = any(n.findtext("w:useStraightLine", namespaces=NS) != "1"
                          for n in self.nodes)

    def _insert(self, sample):
        a, b = self.points[sample.leg:sample.leg + 2]
        node = deepcopy(self.nodes[sample.leg])
        allowed = {"Point", "index", "executeHeight", "waypointSpeed", "waypointHeadingParam",
                   "waypointTurnParam", "useStraightLine", "actionGroup"}
        for child in list(node):
            if child.tag == f"{{{WPML}}}actionGroup":
                node.remove(child)
            elif child.tag.split("}")[-1] not in allowed:
                raise ValueError(f"Cannot safely insert a waypoint with {child.tag}")
        lon, lat = sample.xy
        field(node, "Point/coordinates").text = f"{lon:.12f},{lat:.12f}"
        field(node, TURN).text = PASS
        field(node, "w:waypointTurnParam/w:waypointTurnDampingDist").text = "0"
        delta = (b.heading - a.heading + 180) % 360 - 180
        if delta == -180 and b.heading > a.heading:
            delta = 180
        heading = (a.heading + sample.fraction * delta + 180) % 360 - 180
        field(node, HEADING).text = f"{heading:.6f}"
        return node

    def encode(self, route):
        root = deepcopy(self.root)
        folder = root.find(".//Folder", NS)
        offset = list(folder).index(folder.find("Placemark", NS))
        for node in folder.findall("Placemark", NS):
            folder.remove(node)
        indices = {s.original: i for i, s in enumerate(route) if s.original is not None}
        if list(indices) != list(range(len(self.points))):
            raise ValueError("Original waypoint order changed")
        for i, sample in enumerate(route):
            if sample.original is None:
                node = self._insert(sample)
            else:
                node = deepcopy(self.nodes[sample.original])
                for group in node.findall("w:actionGroup", NS):
                    for path in REFERENCES:
                        ref = field(group, path)
                        ref.text = str(indices[int(ref.text)])
            field(node, "w:index").text = str(i)
            field(node, "w:executeHeight").text = str(sample.corrected)
            folder.insert(offset + i, node)

        xml = ET.tostring(root, encoding="utf-8", xml_declaration=True)
        out = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(self.data)) as src, zipfile.ZipFile(out, "w") as dst:
            dst.comment = src.comment + MARKER
            for entry in src.infolist():
                dst.writestr(entry, xml if entry.filename == WAYLINES else src.read(entry))
        check_kmz(out.getvalue())
        return out.getvalue()
