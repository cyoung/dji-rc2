"""Construct a DJI Fly waypoint mission for the example aircraft profile."""

import io
import time
import zipfile
from xml.etree import ElementTree as ET

from .waylines import KML, PASS, STOP, TEMPLATE, WAYLINES, WPML, Mission

TRANSITION_SPEED = 2.5


def node(parent, name, value=None, ns=WPML):
    child = ET.SubElement(parent, f"{{{ns}}}{name}")
    if value is not None:
        child.text = str(value)
    return child


def fields(parent, **values):
    for key, value in values.items():
        node(parent, key, value)


def document(template=False):
    root = ET.Element(f"{{{KML}}}kml")
    doc = node(root, "Document", ns=KML)
    if template:
        now = int(time.time() * 1000)
        fields(doc, author="fly", createTime=now, updateTime=now)
    config = node(doc, "missionConfig")
    fields(
        config,
        flyToWaylineMode="safely",
        finishAction="noAction",
        exitOnRCLost="executeLostAction",
        executeRCLostAction="hover",
        globalTransitionalSpeed=TRANSITION_SPEED,
    )
    fields(node(config, "droneInfo"), droneEnumValue=68, droneSubEnumValue=0)
    return root, doc


def gimbal_action(point, index, pitch, initial=False):
    group = node(point, "actionGroup")
    action_id = 1 if initial else index + 2
    fields(
        group,
        actionGroupId=action_id,
        actionGroupStartIndex=index,
        actionGroupEndIndex=1 if index == 0 and not initial else index,
        actionGroupMode="parallel",
    )
    fields(node(group, "actionTrigger"), actionTriggerType="reachPoint")
    action = node(group, "action")
    fields(
        action,
        actionId=action_id,
        actionActuatorFunc="gimbalRotate" if initial else "gimbalEvenlyRotate",
    )
    params = node(action, "actionActuatorFuncParam")
    if initial:
        fields(
            params,
            gimbalHeadingYawBase="aircraft",
            gimbalRotateMode="absoluteAngle",
            gimbalPitchRotateEnable=1,
        )
    fields(params, gimbalPitchRotateAngle=pitch)
    if initial:
        fields(
            params,
            gimbalRollRotateEnable=0,
            gimbalRollRotateAngle=0,
            gimbalYawRotateEnable=0,
            gimbalYawRotateAngle=0,
            gimbalRotateTimeEnable=0,
            gimbalRotateTime=0,
        )
    fields(params, payloadPositionIndex=0)


def build_mission(points, pitch):
    """Build the base route. Mission.encode applies the terrain profile once."""
    template, _ = document(True)
    root, doc = document()
    folder = node(doc, "Folder", ns=KML)
    fields(
        folder,
        templateId=0,
        executeHeightMode="relativeToStartPoint",
        waylineId=0,
        distance=0,
        duration=0,
        autoFlightSpeed=points[0].speed,
    )
    for i, wp in enumerate(points):
        pm = node(folder, "Placemark", ns=KML)
        node(node(pm, "Point", ns=KML), "coordinates", ",".join(map(str, wp.xy)), KML)
        fields(pm, index=i, executeHeight=wp.height, waypointSpeed=wp.speed)
        fields(
            node(pm, "waypointHeadingParam"),
            waypointHeadingMode="smoothTransition",
            waypointHeadingAngle=round(wp.heading, 6),
            waypointPoiPoint="0,0,0",
            waypointHeadingAngleEnable=int(i == 0),
            waypointHeadingPathMode="followBadArc",
        )
        fields(
            node(pm, "waypointTurnParam"),
            waypointTurnMode=PASS if i else STOP,
            waypointTurnDampingDist=0,
        )
        fields(pm, useStraightLine=0)
        if not i:
            gimbal_action(pm, i, pitch, initial=True)
        gimbal_action(pm, i, pitch)
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, tree in ((TEMPLATE, template), (WAYLINES, root)):
            archive.writestr(name, ET.tostring(tree, encoding="utf-8", xml_declaration=True))
    return Mission(data.getvalue())
