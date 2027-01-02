"use strict";

const $ = (id) => document.getElementById(id);
const latLng = ([lon, lat]) => [lat, lon];
const xy = (p) => [p.lng, p.lat];
const names = ["agl", "pitch", "speed", "spacing", "bearing", "tolerance", "max_flight_minutes"];
const map = L.map("map", { zoomControl: false, doubleClickZoom: false, maxZoom: 22 }).setView(
  [20, 0],
  2,
);
L.control.zoom({ position: "bottomright" }).addTo(map);
L.control.scale({ imperial: false }).addTo(map);
new ResizeObserver(() => map.invalidateSize()).observe($("map"));
const street = L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
  maxNativeZoom: 19,
  maxZoom: 22,
  attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
}).addTo(map);
let satellite,
  defaults,
  pin,
  polygon,
  mode = "",
  ring = [],
  historyStack = [];
let revision = 0,
  pending,
  timer,
  result,
  selected = 0,
  uploadToken,
  uploadName,
  uploadVersion = 0;
let zoomToSurvey = false;
const sketch = L.layerGroup().addTo(map),
  lines = L.layerGroup().addTo(map);
const fixed = { pmIgnore: true, interactive: false };
const boundaryStyle = { color: "#214991", weight: 2, fillColor: "#528ffa", fillOpacity: 0.11 };
const focus = L.circleMarker([0, 0], {
  ...fixed,
  radius: 6,
  color: "white",
  fillColor: "#112938",
  fillOpacity: 1,
});
const controls = [
  ["agl", "AGL", "m", 50, 1, 150, 1],
  ["pitch", "Gimbal", "°", -90, -90, 0, 1],
  ["speed", "Speed", "m/s", 1.5, 0.1, 15, 0.1],
];
for (const [id, title, unit, val, min, max, step] of controls) {
  $("primary").insertAdjacentHTML(
    "beforeend",
    `<div class="control"><label for="${id}">${title}</label>
  <input aria-label="${title} slider" type="range" id="${id}Slider" value="${val}" min="${min}" max="${max}" step="${step}">
  <span class="box"><input type="number" id="${id}" min="${min}" ${id === "pitch" ? 'max="0"' : ""} step="any" required value="${val}">${unit}</span></div>`,
  );
  $(id + "Slider").oninput = () => {
    $(id).value = $(id + "Slider").value;
    refresh();
  };
  $(id).oninput = () => {
    $(id + "Slider").value = $(id).value;
    refresh();
  };
}
$("advanced").innerHTML =
  `<label>Spacing (m)<input id="spacing" type="number" value="11" min="0.01" step="any" required></label>
<label>Bearing (°)<input id="bearing" type="number" value="90" min="0" max="360" step="any" required></label>`;
for (const id of names.slice(3)) $(id).oninput = refresh;
const directions = document.querySelectorAll("#directions button");
for (const button of directions) {
  button.onclick = () => {
    $("bearing").value = button.dataset.bearing;
    refresh();
  };
}
function syncDirection() {
  const bearing = $("bearing").valueAsNumber;
  for (const button of directions) {
    const active = $("bearing").validity.valid && bearing % 180 === Number(button.dataset.bearing);
    button.classList.toggle("active", active);
    button.setAttribute("aria-pressed", String(active));
  }
}
syncDirection();
function status(text, error = false) {
  $("status").textContent = text;
  $("status").classList.toggle("error", error);
}
function tip(text) {
  $("tip").textContent = text;
  $("tip").hidden = !text;
}
async function api(path, opts = {}) {
  const r = await fetch("/api/" + path, opts);
  const data = await r.json();
  if (!r.ok)
    throw Error(
      typeof data.detail === "string"
        ? data.detail
        : "Check the settings and boundary (3–256 vertices).",
    );
  return data;
}
async function boot() {
  defaults = await api("config");
  if (defaults.mapKey) {
    const url =
      "https://api.maptiler.com/tiles/satellite-v2/tiles.json?key=" +
      encodeURIComponent(defaults.mapKey);
    $("basemap").onchange = async () => {
      try {
        if ($("basemap").value === "street") {
          satellite?.remove();
          street.addTo(map);
          return;
        }
        if (!satellite) {
          const response = await fetch(url);
          if (!response.ok) throw Error("Satellite unavailable. Check MAPTILER_KEY.");
          const data = await response.json();
          satellite = L.tileLayer(data.tiles[0], {
            maxNativeZoom: data.maxzoom,
            maxZoom: 22,
            attribution:
              '<a href="https://www.maptiler.com/copyright/">© MapTiler</a> ' + (data.attribution || ""),
          });
        }
        if ($("basemap").value === "satellite") {
          street.remove();
          satellite.addTo(map);
        }
      } catch (e) {
        $("basemap").value = "street";
        alert(e.message);
      }
    };
  } else {
    $("basemap").options[1].disabled = true;
    $("basemap").title = "Set MAPTILER_KEY to enable satellite imagery";
  }
  $("tolerance").value = defaults.tolerance;
  if (defaults.configured) {
    $("source").add(new Option(defaults.configured, "configured", true, true));
  }
  if (defaults.takeoff) setPin(L.latLng(defaults.takeoff), true);
  else refresh();
}
function setPin(pos, center = false) {
  if (!pin) {
    pin = L.marker(pos, {
      draggable: true,
      pmIgnore: true,
      title: "Takeoff",
      icon: L.divIcon({
        className: "",
        html: '<div class="home"><span>H</span></div>',
        iconSize: [30, 30],
        iconAnchor: [15, 36],
      }),
    }).addTo(map);
    pin.on("dragstart", invalidate);
    pin.on("dragend", () => setPin(pin.getLatLng().wrap()));
  } else pin.setLatLng(pos);
  $("lat").value = pos.lat.toFixed(8);
  $("lon").value = pos.lng.toFixed(8);
  $("pinNote").textContent = "Drag the pin to change takeoff and route entry.";
  if (center) map.setView(pos, 16);
  refresh();
}
function validPin() {
  return ["lat", "lon"].every((id) => $(id).value !== "" && $(id).checkValidity());
}
for (const id of ["lat", "lon"]) {
  $(id).oninput = () => {
    invalidate();
    status("Finish entering takeoff coordinates.");
  };
  $(id).onchange = () => {
    if (validPin()) setPin(L.latLng(+$("lat").value, +$("lon").value), true);
    else {
      pin?.remove();
      pin = null;
      refresh();
    }
  };
}
function fit() {
  const pts = ring.map(latLng);
  if (pin) pts.push(pin.getLatLng());
  if (pts.length)
    map.fitBounds(pts, { paddingTopLeft: [40, 95], paddingBottomRight: [40, 65], maxZoom: 19 });
}
$("fit").onclick = fit;
function buttons() {
  const draw = mode === "draw",
    editing = mode === "edit";
  $("draw").textContent = draw ? "Cancel" : "Draw boundary";
  $("draw").disabled = !!polygon;
  $("finish").hidden = !draw;
  $("finish").disabled = ring.length < 3;
  $("edit").hidden = draw;
  $("edit").disabled = !polygon;
  $("edit").textContent = editing ? "Done" : "Edit";
  $("pin").classList.toggle("active", mode === "pin");
  $("pin").disabled = draw;
  $("lat").disabled = $("lon").disabled = draw;
  $("undo").disabled = draw ? !ring.length : !historyStack.length;
  $("clear").disabled = !ring.length;
  $("map").classList.toggle("placing", draw || mode === "pin");
  tip(
    {
      draw: "Click corners, then click the first point or Finish.",
      pin: "Click the map to place the takeoff pin.",
      edit: "Drag corners or midpoints. Right-click a corner to remove it.",
    }[mode],
  );
}
function changeMode(next) {
  if (mode === "edit") polygon?.pm.disable();
  mode = next;
  $("map").classList.toggle("editing", mode === "edit");
  if (mode === "edit")
    polygon.pm.enable({
      snappable: false,
      allowSelfIntersection: false,
      preventMarkerRemoval: false,
      removeLayerBelowMinVertexCount: false,
    });
  buttons();
}
function remember() {
  historyStack.push(ring);
  if (historyStack.length > 50) historyStack.shift();
}
function boundary(points) {
  zoomToSurvey = mode === "draw" && points.length >= 3;
  changeMode("");
  polygon?.remove();
  polygon = null;
  sketch.clearLayers();
  ring = points;
  if (ring.length) {
    polygon = L.polygon(ring.map(latLng), { ...boundaryStyle, pmIgnore: false }).addTo(map);
    polygon.on("pm:markerdragstart", invalidate);
    polygon.on("pm:edit pm:markerdragend", () => {
      const updated = polygon.getLatLngs()[0].map(xy);
      if (JSON.stringify(updated) !== JSON.stringify(ring)) {
        remember();
        ring = updated;
      }
      refresh();
    });
  }
  refresh();
}
function sketchPoints() {
  sketch.clearLayers();
  L.polyline(ring.map(latLng), { ...fixed, ...boundaryStyle }).addTo(sketch);
  ring.forEach((p, i) => {
    const dot = L.circleMarker(latLng(p), {
      pmIgnore: true,
      color: "#214991",
      radius: i ? 4 : 7,
      fillColor: "white",
      fillOpacity: 1,
      bubblingMouseEvents: false,
    }).addTo(sketch);
    if (!i)
      dot.on("click", () => {
        if (ring.length >= 3) boundary(ring);
      });
  });
  buttons();
}
map.on("click", (e) => {
  if (mode === "pin") {
    changeMode("");
    setPin(e.latlng.wrap(), !polygon && map.getZoom() < 12);
  } else if (mode === "draw") {
    const p = e.latlng.wrap();
    if (!ring.length || p.distanceTo(latLng(ring.at(-1))) > 0.1) {
      ring = [...ring, xy(p)];
      sketchPoints();
    }
  }
});
$("draw").onclick = () => {
  if (mode === "draw") boundary([]);
  else changeMode("draw");
};
$("finish").onclick = () => boundary(ring);
$("edit").onclick = () => changeMode(mode === "edit" ? "" : "edit");
$("pin").onclick = () => changeMode(mode === "pin" ? "" : "pin");
$("undo").onclick = () => {
  if (mode === "draw") {
    ring = ring.slice(0, -1);
    sketchPoints();
  } else boundary(historyStack.pop());
};
$("clear").onclick = () => {
  if (polygon) remember();
  boundary([]);
};
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && !$("review").open) {
    if (mode === "draw") boundary([]);
    else changeMode("");
  }
});
function invalidate() {
  ++revision;
  clearTimeout(timer);
  pending?.abort();
  result = null;
  lines.clearLayers();
  focus.remove();
  for (const k of ["export", "csv", "save"]) $(k).disabled = true;
  for (const k of ["profile", "legend", "checks", "flights"]) $(k).hidden = true;
  $("metrics").replaceChildren();
  $("review").close();
}
function inputs() {
  return {
    boundary: ring,
    takeoff: xy(pin.getLatLng()),
    ...Object.fromEntries(names.map((k) => [k, +$(k).value])),
    source: $("source").value === "upload" ? uploadToken || "" : $("source").value,
  };
}
function refresh() {
  invalidate();
  syncDirection();
  buttons();
  if (!pin || !validPin()) return status("Place the takeoff pin or enter its coordinates.");
  if (!polygon) return status("Draw a boundary to generate survey passes.");
  if (!(+$("max_flight_minutes").value > 0))
    return status("Max flight time must be greater than zero.", true);
  if (names.some((k) => !$(k).checkValidity()))
    return status("Check the flight settings and tolerance.", true);
  $("save").disabled = false;
  status("Planning passes…");
  const version = revision;
  timer = setTimeout(() => calculate(version), 300);
}
async function calculate(version) {
  const plan = inputs();
  pending = new AbortController();
  const request = {
    method: "POST",
    signal: pending.signal,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(plan),
  };
  try {
    const draft = await api("route", request);
    if (version !== revision) return;
    drawRoute(draft);
    if (!plan.source) return status("Choose a GeoTIFF to run the terrain check.", true);
    status("Checking elevations and fitting waypoints…");
    const response = await api("plan", request);
    if (version !== revision) return;
    result = response;
    renderFlights();
    $("csv").disabled = false;
    $("export").disabled = result.errors.length > 0;
  } catch (e) {
    if (version === revision) status(e.message, true);
  }
}
const colors = ["#007862", "#893e9c", "#ad451d", "#2464a4", "#8b6110"];
const flightColor = (index) => colors[index % colors.length];
const currentFlight = () => result.segments[selected];
function renderFlights() {
  const multiple = result.segments.length > 1;
  $("flights").hidden = $("reviewFlights").hidden = $("downloadAll").hidden = !multiple;
  $("download").classList.toggle("accent", !multiple);
  $("flightList").replaceChildren();
  $("reviewFlight").replaceChildren();
  if (multiple) {
    const total = (result.duration / 60).toFixed(1);
    $("total").textContent = `${result.segments.length} flights · ${total} min total travel`;
    result.segments.forEach((flight, i) => {
      const label = `Flight ${i + 1} · ${(flight.duration / 60).toFixed(1)} min`;
      const button = document.createElement("button");
      button.textContent = label;
      button.style.setProperty("--flight-color", flightColor(i));
      button.onclick = () => selectFlight(i);
      $("flightList").append(button);
      $("reviewFlight").add(new Option(label, i));
    });
  }
  selectFlight(0);
}
function selectFlight(index) {
  selected = index;
  focus.remove();
  $("reviewFlight").selectedIndex = index;
  Array.from($("flightList").children).forEach((button, i) =>
    button.setAttribute("aria-pressed", String(i === selected)),
  );
  $("download").textContent = result.segments.length > 1 ? `Flight ${index + 1} KMZ` : "Download KMZ";
  const flight = currentFlight();
  renderSummary(flight);
  chart(flight);
  drawRoute(flight);
}
$("reviewFlight").onchange = () => selectFlight($("reviewFlight").selectedIndex);
map.on("zoomend", () => {
  if (result) drawRoute(currentFlight());
});
function drawRoute(d) {
  lines.clearLayers();
  const route = d.route || d.points.map((xy, original) => ({ xy, original }));
  const coords = route.map((p) => latLng(p.xy));
  const draw = (points, opts) => L.polyline(points, { ...fixed, ...opts }).addTo(lines);
  draw([pin.getLatLng(), coords[0]], { color: "#3058cb", weight: 3, dashArray: "7 6" });
  const gap =
    +$("spacing").value /
    map.distance(map.getCenter(), map.unproject(map.project(map.getCenter()).add([1, 0])));
  const weight = Math.min(2.6, Math.max(1, gap / 3));
  if (result) {
    result.segments.forEach((flight, i) => {
      if (i !== selected)
        draw(flight.route.map((p) => latLng(p.xy)), { color: flightColor(i), weight, opacity: 0.65 });
    });
  }
  const color = d.route ? flightColor(selected) : "#617489";
  $("legend").querySelector("i").style.borderColor = color;
  draw(coords, { color: "white", weight: weight + 2, opacity: 0.85 });
  draw(coords, { color, weight });
  for (const i of d.legs) {
    const a = map.project(latLng(d.points[i])),
      b = map.project(latLng(d.points[i + 1]));
    if (a.distanceTo(b) < 55 || gap < 12) continue;
    const mid = map.unproject(a.add(b).divideBy(2));
    const angle = Math.atan2(b.y - a.y, b.x - a.x);
    L.marker(mid, {
      ...fixed,
      icon: L.divIcon({
        className: "arrow",
        iconSize: [20, 20],
        html: `<div style="transform:rotate(${angle}rad)">➜</div>`,
      }),
    }).addTo(lines);
  }
  const labeled = [];
  route.forEach((p, i) => {
    const extra = p.original === null;
    const loc = map.project(coords[i]);
    const compact = i > 0 && (gap < 22 || labeled.some((q) => loc.distanceTo(q) < 28));
    if (!compact) labeled.push(loc);
    const marker = compact
      ? L.circleMarker(coords[i], {
          pmIgnore: true,
          radius: gap < 10 ? 2 : 4,
          color: "white",
          weight: 1,
          fillColor: extra ? "#c65107" : color,
          fillOpacity: 1,
          className: "smallWaypoint",
        })
      : L.marker(coords[i], {
          pmIgnore: true,
          bubblingMouseEvents: true,
          icon: L.divIcon({
            className: extra ? "wp extra" : "wp",
            html: String(i),
            iconSize: [i < 100 ? 21 : 29, 21],
          }),
        });
    marker.addTo(lines);
    if (!compact && !extra) marker.getElement().style.backgroundColor = color;
    if (d.route)
      marker.bindTooltip(
        `#${i} · ${extra ? "Terrain · " : ""}${p.height.toFixed(1)} m relative · ${p.agl.toFixed(1)} m AGL`,
      );
  });
  $("legend").hidden = false;
}
function renderSummary(d) {
  const range = (a) => a.map((x) => x.toFixed(1)).join(" – ") + " m";
  const m = d.metrics;
  const items = [
    ["Area", (d.area / 10000).toFixed(2) + " ha"],
    ["Survey passes", d.passes],
    ["Survey", Math.round(d.distance) + " m"],
    ["Approach", Math.round(d.approach) + " m"],
    ["Base + terrain", d.points.length + " + " + (d.route.length - d.points.length)],
    ["Est. travel", (d.duration / 60).toFixed(1) + " min"],
    ["Modeled AGL", range(d.agl)],
    ["Relative height", range([m.min_height_m, m.max_height_m])],
  ];
  $("metrics").innerHTML = items
    .map(([label, v]) => `<div><dt>${label}</dt><dd>${v}</dd></div>`)
    .join("");
  status(
    result.errors.join(" ") || `${d.route.length} waypoints · ±${d.maxError.toFixed(2)} m max modeled error`,
    !!result.errors.length,
  );
  const info = [
    ...d.errors,
    d.source,
    d.approachSummary,
    `Peak climb ${m.max_climb_mps.toFixed(2)} m/s · descent ${m.max_descent_mps.toFixed(2)} m/s. Time excludes takeoff, turns and return.`,
    ...d.warnings,
  ];
  for (const id of ["notes", "reviewText"]) {
    $(id).replaceChildren(
      ...info.map((text) => {
        const p = document.createElement("p");
        p.textContent = text;
        return p;
      }),
    );
  }
  $("checks").hidden = false;
}
function showApproach(d, inspecting) {
  const a = d.transit;
  const card = $("approachCard"), review = $("reviewApproach");
  card.hidden = review.hidden = !a;
  if (!a) return;
  const blocked = a.clearance <= 0;
  const short = a.clearance < a.target - 0.000001;
  const state = blocked || a.overLimit ? "danger" : short ? "caution" : "";
  const issue = [
    blocked ? "Waypoint 0 level flight intersects terrain." : "",
    a.overLimit ? "Above configured height limit." : "",
  ].filter(Boolean).join(" ");
  card.className = review.className = "approachCard " + state;
  card.innerHTML = `<div><b>Takeoff → WP 0 · ${a.required.toFixed(1)} m above takeoff</b>
    for at least ${a.target} m modeled AGL in level flight
    <div>Peak +${a.rise.toFixed(2)} m at ${a.peak.toFixed(1)} m along approach.
    At WP 0 height (${d.route[0].height.toFixed(2)} m), minimum clearance is
    <b>${a.clearance.toFixed(2)} m.</b> ${issue}</div>
    <small>Assumes a vertical climb first. Approach height is not programmed. Verify obstacles separately.</small></div>`;
  review.innerHTML = card.innerHTML;
  const toggle = document.createElement("button");
  toggle.id = "toggleApproach";
  toggle.textContent = inspecting ? "Survey profile" : "View approach";
  toggle.onclick = () => {
    zoomToSurvey = inspecting;
    chart(d, !inspecting);
    if (!inspecting) fit();
  };
  card.append(toggle);
}
function chart(d, inspecting = false) {
  showApproach(d, inspecting);
  $("profile").hidden = false;
  if (zoomToSurvey) {
    zoomToSurvey = false;
    map.invalidateSize({ animate: false });
    map.fitBounds(ring.map(latLng), {
      paddingTopLeft: [50, 90],
      paddingBottomRight: [50, 90],
      maxZoom: 20,
      animate: false,
    });
  }
  const svg = $("plot"),
    rows = inspecting ? d.transit.chart : d.chart,
    distance = inspecting ? d.approach : d.distance,
    target = +$("agl").value;
  $("profileTitle").textContent = inspecting ? "Approach · height above takeoff" : "Survey profile";
  $("flightLabel").textContent = inspecting ? "WP 0 level" : "Flight";
  $("targetLabel").textContent = inspecting ? "Required level" : "Target AGL";
  svg.setAttribute("aria-label", inspecting ? "Height above takeoff by approach distance" : "Elevation by survey distance");
  const desired = (r) => inspecting ? d.transit.required : r[1] + target;
  const low = Math.floor(Math.min(...rows.map((r) => Math.min(r[1], r[2]))) - 2);
  const high = Math.ceil(Math.max(...rows.map((r) => Math.max(desired(r), r[2]))) + 2);
  const x = (r) => 55 + (826 * r[0]) / distance,
    y = (h) => 94 - (84 * (h - low)) / (high - low);
  const curve = (get, style) =>
    `<polyline fill="none" ${style} points="${rows.map((r) => x(r) + "," + y(get(r))).join(" ")}"/>`;
  let body = "";
  for (let i = 0; i <= 3; i++) {
    const z = low + ((high - low) * i) / 3;
    body += `<path d="M55 ${y(z)}H881" stroke="#e0e6ea"/><text x="49" y="${y(z) + 4}" text-anchor="end">${Math.round(z)} m</text>`;
  }
  for (let i = 0; i <= 4; i++)
    body += `<text x="${55 + i * 206.5}" y="112" text-anchor="middle">${Math.round((distance * i) / 4)} m</text>`;
  svg.innerHTML =
    body +
    curve((r) => r[1], 'stroke="#9a7450" stroke-width="2"') +
    curve((r) => r[2], 'stroke="#007862" stroke-width="2.5"') +
    curve(desired, 'stroke="#3978ce" stroke-dasharray="5 4" stroke-width="1.5"') +
    '<path id="cursor" d="M0 6v90" visibility="hidden" stroke="#192f3e"/>';
  if (inspecting) {
    const peak = rows.find((r) => r[0] === d.transit.peak);
    svg.insertAdjacentHTML("beforeend", `<circle cx="${x(peak)}" cy="${y(peak[1])}" r="4" fill="#b54413"/>`);
  }
  svg.onpointermove = (e) => {
    const rect = svg.getBoundingClientRect(),
      pos = ((e.clientX - rect.left) * 900) / rect.width;
    const r = rows.reduce((a, b) => (Math.abs(x(a) - pos) < Math.abs(x(b) - pos) ? a : b));
    $("cursor").setAttribute("transform", "translate(" + x(r) + ",0)");
    $("cursor").setAttribute("visibility", "visible");
    $("readout").textContent = Math.round(r[0]) + " m · " + (r[2] - r[1]).toFixed(1) + " m AGL";
    focus.setLatLng([r[4], r[3]]).addTo(map);
  };
  svg.onpointerleave = () => {
    focus.remove();
    $("cursor").setAttribute("visibility", "hidden");
    $("readout").textContent = "";
  };
  $("readout").textContent = "";
}
$("source").onchange = () => {
  $("fileArea").hidden = $("source").value !== "upload";
  refresh();
};
$("dem").onchange = async () => {
  const file = $("dem").files[0];
  if (!file) return;
  const v = ++uploadVersion;
  uploadToken = null;
  uploadName = file.name;
  refresh();
  $("fileNote").textContent = "Reading local file…";
  const form = new FormData();
  form.append("file", file);
  try {
    const data = await api("dem", { method: "POST", body: form });
    if (v !== uploadVersion) return;
    uploadToken = data.token;
    $("fileNote").textContent = "Loaded locally for this session.";
    refresh();
  } catch (e) {
    if (v === uploadVersion) $("fileNote").textContent = e.message;
  }
};
function missionName() {
  return $("name").value.trim().replace(/[\\/:\x00-\x1f]/g, "_") || "survey";
}
function flightName() {
  const count = result.segments.length;
  const padded = (n) => String(n).padStart(Math.max(2, String(count).length), "0");
  return count === 1 ? missionName() : `${missionName()} - ${padded(selected + 1)} of ${padded(count)}`;
}
function download(ext, data, type, name = missionName()) {
  const a = document.createElement("a");
  const url = URL.createObjectURL(new Blob([data], { type }));
  a.href = url;
  a.download = name + "." + ext;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 30000);
}
$("export").onclick = () => $("review").showModal();
$("back").onclick = () => $("review").close();
$("download").onclick = () => {
  const flight = currentFlight();
  if (!flight.kmz) return;
  download(
    "kmz",
    Uint8Array.from(atob(flight.kmz), (c) => c.charCodeAt(0)),
    "application/vnd.google-earth.kmz",
    flightName(),
  );
  if (result.segments.length === 1) $("review").close();
};
$("downloadAll").onclick = async () => {
  const version = revision;
  const name = missionName();
  $("downloadAll").disabled = true;
  try {
    const response = await fetch("/api/archive", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, files: result.segments.map((s) => s.kmz) }),
    });
    if (!response.ok) throw Error("Could not package flights. Check the mission name and retry.");
    const data = await response.blob();
    if (version !== revision) return;
    download("zip", data, "application/zip", name);
    $("review").close();
  } catch (e) {
    alert(e.message);
  } finally {
    $("downloadAll").disabled = false;
  }
};
$("csv").onclick = () => download("csv", currentFlight().csv, "text/csv", flightName());
$("save").onclick = () => {
  const { boundary, takeoff, ...settings } = inputs();
  settings.source = $("source").value;
  if (settings.source !== "copernicus")
    settings.file = settings.source === "configured" ? defaults.configured : uploadName;
  const project = {
    type: "FeatureCollection",
    features: [
      {
        type: "Feature",
        geometry: { type: "Polygon", coordinates: [[...boundary, boundary[0]]] },
        properties: settings,
      },
      {
        type: "Feature",
        geometry: { type: "Point", coordinates: takeoff },
        properties: { role: "takeoff" },
      },
    ],
  };
  download("geojson", JSON.stringify(project, null, 2), "application/geo+json");
};
$("open").onclick = () => $("project").click();
$("project").onchange = async () => {
  const file = $("project").files[0];
  if (!file) return;
  $("project").value = "";
  try {
    const data = JSON.parse(await file.text());
    const feature = data.features.find((f) => f.geometry.type === "Polygon");
    const launch = data.features.find((f) => f.geometry.type === "Point").geometry.coordinates;
    const props = { max_flight_minutes: 35, ...feature.properties },
      outer = feature.geometry.coordinates[0];
    const points = outer.slice(0, -1);
    if (
      feature.geometry.coordinates.length !== 1 ||
      points.length < 3 ||
      points.length > 256 ||
      JSON.stringify(outer[0]) !== JSON.stringify(outer.at(-1)) ||
      ![launch, ...points].every(
        (p) =>
          Array.isArray(p) &&
          p.length === 2 &&
          p.every(Number.isFinite) &&
          p[0] >= -180 &&
          p[0] < 180 &&
          Math.abs(p[1]) <= 85,
      ) ||
      props.max_flight_minutes <= 0 ||
      !names.every((k) => Number.isFinite(props[k])) ||
      !["copernicus", "configured", "upload"].includes(props.source)
    )
      throw Error();
    historyStack = [];
    for (const id of names) $(id).value = props[id];
    for (const [id] of controls) $(id + "Slider").value = props[id];
    $("name").value = file.name.replace(/\.[^.]+$/, "");
    uploadVersion++;
    uploadToken = null;
    uploadName = null;
    $("dem").value = "";
    const needsUpload =
      props.source === "upload" ||
      (props.source === "configured" && (!defaults.configured || props.file !== defaults.configured));
    $("source").value = needsUpload ? "upload" : props.source;
    $("fileArea").hidden = !needsUpload;
    $("fileNote").textContent = needsUpload
      ? "Select " + (props.file || "the original terrain file") + " to resume."
      : "";
    setPin(L.latLng(latLng(launch)));
    boundary(points);
    fit();
  } catch {
    alert("Open a planner GeoJSON containing a single boundary, flight settings and takeoff point.");
  }
};
boot().catch((e) => status(e.message, true));
