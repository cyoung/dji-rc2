# rc2-explorer

Draw survey routes, correct waypoint heights for terrain, and load flight
plans (`.kmz`) onto a DJI RC 2 over USB. Planning works without a controller.

The RC 2 shares its storage over MTP, so it never appears in `/Volumes`. This is
a small MTP client built on `pyusb`, developed and tested on macOS.

## Setup

    brew install libusb uv
    uv sync

## Plan a survey on the map

    uv run rc2 planner
    uv run rc2 --config plans/site-a/site.json planner

The first command opens the planner at <http://127.0.0.1:8765/> using
`rc2.json` when present. The second selects a site configuration instead.
Use `--port` to change the port or `--no-browser` to open the link manually.
Press Ctrl+C in the terminal to stop the server.

1. Check the takeoff pin. Drag it, click **Place pin**, or enter WGS84
   latitude and longitude. The planner uses this location as the height
   reference and picks the nearest of four possible sweep entries.
2. Select **Draw boundary**, click the polygon corners, and click the first
   point or **Finish**. Use **Edit** to drag vertices, drag midpoints to add
   corners or right-click a corner to delete it. **Fit** includes takeoff.
3. Under **Passes & terrain**, choose **East–West** (90°, default) or
   **North–South** (0°), or enter a custom bearing clockwise from north.
   Adjust AGL, gimbal pitch (−90° points down), speed, pass spacing, bearing
   and terrain tolerance. The defaults are 50 m,
   −90°, 1.5 m/s, 11 m, 90° and ±3 m. Spacing is independent of AGL and camera
   footprint. Verify image overlap for your camera and capture interval.
4. Choose Copernicus or a single-band elevation GeoTIFF covering takeoff,
   approach and survey. The map recalculates automatically. Orange points
   are added for terrain. Zoom in for waypoint numbers or hover over markers
   and the survey profile. Review **Flight checks** and the estimated travel
   time, which excludes turns, climb to the start altitude and return.
   **View approach** compares level flight at waypoint 0 height with the
   level needed for the requested AGL from takeoff to the survey. The
   highlighted height combines target AGL and the highest sampled terrain
   rise above takeoff, rounded up to 0.1 m. It assumes a vertical climb at
   launch and a straight transit. It does not program that climb or transit
   into the KMZ or account for unmapped obstacles.
5. **Save GeoJSON** keeps the boundary, takeoff and settings editable.
   Reopen it with **Open project**. Reselect any uploaded GeoTIFF after
   reopening. **CSV** lists the selected flight's final waypoints.
   **Export KMZ** opens the mission review before downloading.

### Split long surveys into flights

**Max flight time** defaults to **35 minutes**, including for older projects.
The planner adds each flight's straight approach from the same takeoff pin
at 2.5 m/s to the time for its survey passes and connectors at survey speed.
It compares the unrounded estimate to the limit. Allow additional time for
climb, turns, return and battery reserve when choosing the limit.

Surveys within the limit export as one KMZ. Longer surveys split in route
order, keeping passes whole where possible and cutting long legs as needed.
Each flight ends where the next survey segment begins. The planner checks
terrain and configured limits separately for every flight. If any flight
fails, resolve the reported issue before exporting.

Choose a numbered flight in **Mission summary** to inspect its waypoints,
approach, elevation profile and checks. In **Export KMZ**, select a flight
to download it individually or choose **Download all (.zip)**. Extract the
numbered KMZs and review each before using `rc2 load` in flight order.

The generator matches the sample's DJI Fly WPML 1.0.2 aircraft identifiers
68/0. It leaves camera capture manual, uses no action on completion, and
specifies hover on signal loss. Confirm compatibility, mission actions,
aircraft limits and the actual flight path in DJI Fly. The planned straight
passes and connectors stay within a single simple polygon. DJI's curved turns
can extend beyond it. The boundary does not constrain approach or return.
Configured terrain limits apply as described below. No aircraft-specific
height or waypoint limits are assumed when those settings are absent.

Leaflet and Geoman are bundled locally. The browser requests street tiles
from OpenStreetMap. To enable satellite imagery, create a Git-ignored `.env`
in the directory where you run `uv run rc2 planner` and add this line:

    MAPTILER_KEY=your-browser-key

Restart the planner after changing the file. An exported `MAPTILER_KEY`
takes precedence. Use a browser key permitted for the local origin.
Map providers receive requests for the area in view. GeoTIFFs selected in
the browser are copied to a temporary directory on your computer until
the server stops. A configured `terrain.elevation_source` path avoids the copy.

## Connect the controller

Connect the RC 2 by USB, turn it on and let it boot fully. Then check the connection:

    uv run rc2 info

If that says it "can't claim the MTP interface", see
[Troubleshooting](#troubleshooting).

### Create the slots (once)

DJI Fly has no import, and it ignores mission files it didn't create. So plans are
loaded by replacing the file of a mission already saved in the app:

1. In DJI Fly, save one short waypoint mission for each plan you want loaded at
   once. Name them "Slot 1", "Slot 2" and so on.
2. List them, then give each ID the same name locally:

       uv run rc2 missions
       uv run rc2 name <start of ID> "Slot 1"

DJI Fly's own names can't be read over MTP. To tell slots apart, create and name
them one at a time. Names are kept in `rc2.json`, which git ignores:

    {
      "missions": {
        "<mission ID>": "Slot 1"
      }
    }

## Check and correct terrain heights

`rc2 terrain` runs without USB. Start from an original DJI Fly waypoint KMZ.
Set the actual launch location in **latitude, longitude** order, in WGS84.
Replace the example coordinates below with your own. Each run uses one
launch point and one elevation source for all input plans.

    uv run rc2 terrain plans/survey.kmz --takeoff 45.0 -90.0

To reuse that launch point, add a `terrain` object alongside `missions` in
your local `rc2.json`. Command-line values override these settings.

    {
      "terrain": {
        "takeoff": [45.0, -90.0],
        "tolerance_m": 3,
        "elevation_source": "copernicus"
      }
    }

    uv run rc2 terrain plans/*.kmz
    uv run rc2 terrain plans/survey.kmz --agl 50 --tolerance 3 --report
    uv run rc2 terrain plans/survey.kmz --agl 50 --tolerance 3 --write
    uv run rc2 terrain plans/*.kmz --dem site.tif --write --output-dir plans/review

For multiple sites, keep a separate JSON file with the same `terrain`
structure in each site directory. Pass `--config` before `terrain` to select
that file instead of `rc2.json`. Relative raster paths resolve from the
working directory. Git ignores `plans/`, `terrain-study/`, `.terrain-cache/`
and `rc2.json` so local data stays out of the repository.

    uv run rc2 --config plans/site-a/site.json terrain plans/site-a/*.kmz
    uv run rc2 --config plans/site-b/site.json terrain plans/site-b/*.kmz --dem plans/site-b/ground.tif

By default the command prints an analysis. `--report` saves an interactive
HTML profile and a waypoint CSV. `--write` also saves a KMZ in `corrected/`
beside each input. Existing files are never overwritten. Identical reports
can be reused. For changed settings, choose a fresh `--output-dir`. A failed
plan returns a nonzero status after the remaining inputs have been processed.

### How heights are interpreted

The command treats each input height as the intended height above ground
(AGL). Use `--agl` for a single target in metres, especially if the plan
already has altitude corrections. Always regenerate from the original.
Output heights remain relative to takeoff.

    corrected height = target AGL + surface elevation here − surface elevation at launch

The script interpolates AGL targets between original points. It samples
straight legs every 5 m or half a raster cell, whichever is smaller. Where
linear flight between corrected heights exceeds the sampled tolerance, it
adds a pass-through waypoint at the worst discrepancy and repeats. Original
actions stay on their original points. The approach estimate assumes level
flight at the first waypoint altitude after climbing at launch. It does not
add approach waypoints or model return-to-home.

Supported inputs have one WPML 1.0.2 wayline, `relativeToStartPoint` heights,
smooth-transition headings, continuous-curvature stop or pass turns, and
a metadata-only template. Check the exported mission in DJI Fly before use.
Actual turns, vertical speeds and launch transitions can differ from the model.

### Elevation and limits

The default [Copernicus GLO-30](https://registry.opendata.aws/copernicus-dem/)
source downloads one-degree GeoTIFF tiles from AWS to `.terrain-cache/`.
Only tile names are requested. The roughly 30 m surface grid can include
trees and buildings and miss recent excavation, stockpiles and obstacles.
**A ±3 m sampling tolerance does not establish ±3 m real-world accuracy.**
Use a current survey when available. Check the launch elevation independently,
particularly for elevated pads, vegetation or structures.

For local use, set `--dem` or replace `"copernicus"` with a path to a single-band
GeoTIFF with a CRS and elevations in metres. Untagged vertical units are
assumed to be metres. Include launch, approach and survey with a margin for
bilinear interpolation. Missing data stops processing.

Set any verified aircraft constraints in `terrain.limits` in `rc2.json`.
Use `max_waypoints` (integer), `min_spacing_m` (horizontal),
`min_height_m` and `max_height_m` (relative to takeoff), and
`max_climb_mps` and `max_descent_mps` (positive magnitudes). The rate estimate
uses the outbound waypoint speed as horizontal speed. Configured violations
block KMZ export. Unconfigured limits are listed as unchecked. Review the
flight path, obstacles and aircraft settings separately before loading.

## Load a flight plan

Close DJI Fly, then:

    uv run rc2 load ~/Downloads/plan.kmz --mission "Slot 1"

`--mission` takes a slot name or the start of an ID. `load` saves the old mission
to `./backups`, replaces it, then reads the new file back to verify it.

Reopen DJI Fly and check the mission before flying:

- **Route:** waypoint count and positions. The thumbnail may be out of date.
- **Height:** plans may use heights relative to takeoff, not to the ground below.
- **Finish and signal-loss actions:** the drone may hover instead of returning home.

`load` only checks that the file is an intact DJI waypoint `.kmz` (it contains
`wpmz/waylines.wpml`). It doesn't check that the route is safe or made for your
drone. Google Earth `.kmz` files are rejected.

### Restore a backup

    uv run rc2 load backups/<file>.kmz --mission "Slot 1"

If a failed load left the slot missing from `rc2 missions`, save a new mission in
DJI Fly, name it with `rc2 name`, and load the backup into that.

## Commands

| Command | What it does |
|---|---|
| `rc2 info` | Device details and free space |
| `rc2 missions` | List saved missions with their local names |
| `rc2 name <mission> <name>` | Name a mission locally |
| `rc2 planner` | Draw a survey, preview terrain corrections and export a KMZ |
| `rc2 terrain <kmz> …` | Analyze terrain and optionally export corrected plans locally |
| `rc2 load <kmz> --mission <mission>` | Replace a mission with your plan |
| `rc2 ls [path]` | List a folder |
| `rc2 tree [path] --depth 3` | List folders recursively |
| `rc2 pull <path> [dest]` | Copy files to `./downloads`, skipping existing ones |
| `rc2 clone` | Experiment, see below |

Run each with `uv run`, from this folder. Paths start with the storage name, such
as `"/Internal shared storage/DCIM"`. `pull` also takes `--max-mb` and `--exclude`.
Only `load` and `clone` change anything on the controller.

## Troubleshooting

**"Can't claim the MTP interface"**: only one program can use MTP at a time. Quit
OpenMTP if it is open. Otherwise it is usually `ptpcamerad`, the macOS
camera-import daemon. macOS restarts it, so stop it right before the command:

    killall -9 ptpcamerad; uv run rc2 missions

This interrupts any photo import in progress.

**"No DJI device on USB"**: the RC 2 is off, still booting or not connected.

## Development

    uv run pytest    # uses a simulated device, no hardware needed
    RC2_BROWSER_TEST=1 uv run pytest    # includes the headless Google Chrome test

The planner serves static assets from `src/rc2_explorer/web`. The vendor
directory includes Leaflet 1.9.4 and Leaflet-Geoman Free 2.18.3 with their
licenses. No JavaScript package manager or build step is needed.

- `src/rc2_explorer/mtp.py`: MTP protocol, independent of USB
- `src/rc2_explorer/usb_transport.py`: device discovery and USB transfers
- `src/rc2_explorer/missions.py`: finding and replacing DJI Fly missions
- `src/rc2_explorer/config.py`: local mission names
- `src/rc2_explorer/cli.py`: the `rc2` command

### Creating missions without a slot

This didn't work when tried on 2026-12-23: DJI Fly didn't list a complete, verified
copy of a mission under a new ID. It probably keeps a private index that MTP can't
reach. To repeat the test, for example after an app update:

    uv run rc2 clone --mission "Slot 1"   # then restart DJI Fly and look
    uv run rc2 clone --remove <new ID>    # delete the copy

`--remove` only deletes copies recorded in `./backups/clones.txt`.

### USB details

| State | USB ID | Interfaces |
|---|---|---|
| Booting | `18d1:4ee7` | ADB |
| Booted | `2ca3:1021` | vendor bulk, MTP, ADB |

ADB reported `offline` in both states, so this tool doesn't use it.
