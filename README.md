# rc2-explorer

Loads waypoint flight plans (`.kmz`) onto a DJI RC 2 controller over USB, and
browses its storage.

The RC 2 shares its storage over MTP, so it never appears in `/Volumes`. This is
a small MTP client built on `pyusb`, developed and tested on macOS.

## Setup

    brew install libusb uv
    uv sync

Connect the RC 2 by USB, turn it on and let it boot fully. Then check the
connection:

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
