"""A small local JSON file that gives missions human-readable names.

DJI Fly keeps mission names in its own private storage, out of MTP's reach, so
this file is how `rc2` remembers which UUID is "Slot 1". It is per-checkout and
not secret, but it does record mission IDs, so it stays out of git by default.

    {
      "missions": {
        "<mission UUID>": "Slot 1"
      }
    }
"""

import json
from pathlib import Path

DEFAULT_PATH = Path("rc2.json")


def load(path=DEFAULT_PATH):
    if not path.exists():
        return {"missions": {}}
    data = json.loads(path.read_text())
    data.setdefault("missions", {})
    return data


def save(data, path=DEFAULT_PATH):
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")


def label_of(data, uuid):
    return data["missions"].get(uuid)


def set_label(data, uuid, label):
    data["missions"][uuid] = label
    return data


def uuid_for_label(data, label):
    """Return the one UUID whose label equals `label` (case-insensitive)."""
    hits = [u for u, name in data["missions"].items() if name.lower() == label.lower()]
    if len(hits) > 1:
        raise ValueError(f"Several missions are labelled {label!r}: {', '.join(hits)}")
    return hits[0] if hits else None
