"""DJI Fly waypoint missions: list them, and swap in your own .kmz.

DJI Fly has no import, so a plan is loaded by replacing the .kmz of a mission
that was already saved in the app: waypoint/<ID>/<ID>.kmz
"""

import io
import uuid
import zipfile
from datetime import datetime

from .mtp import MTPError

WAYPOINT_DIR = "Android/data/dji.go.v5/files/waypoint"


def check_kmz(data):
    """Raise unless `data` is an intact DJI waypoint archive."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            bad, names = z.testzip(), z.namelist()
    except zipfile.BadZipFile as e:
        raise MTPError("Not a valid .kmz (zip) file") from e
    if bad:
        raise MTPError(f"Corrupt .kmz: {bad}")
    if "wpmz/waylines.wpml" not in names:
        raise MTPError(
            "Not a DJI waypoint .kmz: wpmz/waylines.wpml is missing. "
            "A Google Earth .kmz has to be converted first."
        )


def waypoint_dirs(mtp):
    for storage in mtp.storages():
        try:
            yield mtp.resolve(f"/{storage.name}/{WAYPOINT_DIR}")
        except MTPError:
            continue


def missions(mtp):
    """Return [(folder, kmz)] for every mission saved in DJI Fly."""
    found = []
    for root in waypoint_dirs(mtp):
        for folder in mtp.list(root):
            if not folder.is_dir:
                continue
            for e in mtp.list(folder):
                if e.name.lower() == f"{folder.name}.kmz".lower():
                    found.append((folder, e))
    return found


def choose(found, mission_id, labels=None):
    if mission_id:
        wanted = mission_id.lower()
        if labels:  # let a config label stand in for a UUID prefix
            wanted = (labels.get(mission_id.lower()) or wanted)
        found = [m for m in found if m[0].name.lower().startswith(wanted)]
    if not found:
        raise MTPError("No matching mission. Save a placeholder waypoint mission in DJI Fly.")
    if len(found) > 1:
        ids = "\n  ".join(folder.name for folder, _ in found)
        raise MTPError(f"Several missions match; name one with --mission:\n  {ids}")
    return found[0]


def read(mtp, entry):
    chunks = []
    mtp.download(entry, chunks.append)
    return b"".join(chunks)


def load(mtp, data, mission_id, backup_dir, labels=None):
    """Replace a mission's .kmz with `data`. Returns (mission ID, backup path)."""
    check_kmz(data)
    folder, old = choose(missions(mtp), mission_id, labels)

    original = read(mtp, old)
    backup_dir.mkdir(parents=True, exist_ok=True)
    backup = backup_dir / f"{datetime.now():%Y%m%d-%H%M%S-%f}_{folder.name.replace('/', '_')}.kmz"
    with backup.open("xb") as f:
        f.write(original)

    # MTP can't overwrite a file, so delete the old one and create the new one.
    try:
        mtp.delete(old)
        handle = mtp.upload(folder, old.name, data)
        if read(mtp, mtp.entry(handle)) != data:
            raise MTPError("the copy on the RC 2 doesn't match your file")
    except (MTPError, OSError, KeyboardInterrupt) as e:
        raise MTPError(
            f"Load failed ({e or 'interrupted'}). The mission may be missing or "
            f"incomplete on the RC 2. The original is saved at {backup}; "
            "see 'If a load fails' in the README."
        ) from e
    return folder.name, backup


def copy_tree(mtp, source, parent, old_id, new_id):
    """Copy a folder on the device, putting the new ID in place of the old."""
    target = mtp.mkdir(parent, source.name.replace(old_id, new_id))
    for child in mtp.list(source):
        if child.is_dir:
            copy_tree(mtp, child, target, old_id, new_id)
            continue
        data = read(mtp, child)
        handle = mtp.upload(target, child.name.replace(old_id, new_id), data)
        if read(mtp, mtp.entry(handle)) != data:
            raise MTPError(f"the copy of {child.name} doesn't match the original")


def clone(mtp, mission_id, record, labels=None):
    """Experiment: copy a mission to a new ID. Returns (old ID, new ID).

    The new ID is noted in the `record` file first, so that `remove_clone` can
    clean up even after a partial copy, and never deletes anything else.
    """
    folder, _ = choose(missions(mtp), mission_id, labels)
    old_id, new_id = folder.name, str(uuid.uuid4()).upper()
    root = next(d for d in waypoint_dirs(mtp) if d.storage_id == folder.storage_id)
    previews = next((e for e in mtp.list(root) if e.name == "map_preview" and e.is_dir), None)
    preview = previews and next((e for e in mtp.list(previews) if e.name == old_id), None)

    record.parent.mkdir(parents=True, exist_ok=True)
    with record.open("a") as f:
        f.write(new_id + "\n")
    try:
        copy_tree(mtp, folder, root, old_id, new_id)
        if preview and preview.is_dir:
            copy_tree(mtp, preview, previews, old_id, new_id)
    except (MTPError, OSError, KeyboardInterrupt) as e:
        raise MTPError(
            f"Copy failed ({e or 'interrupted'}). The original is untouched. "
            f"Clean up with: rc2 clone --remove {new_id}"
        ) from e
    return old_id, new_id


def remove_clone(mtp, clone_id, record):
    """Delete a copy made by `clone`. Returns how many folders were deleted."""
    known = record.read_text().split() if record.exists() else []
    if clone_id not in known:
        raise MTPError(f"{clone_id} isn't in {record}, so it wasn't made by 'rc2 clone'")
    doomed = []
    for root in waypoint_dirs(mtp):
        for e in mtp.list(root):
            candidates = mtp.list(e) if e.name == "map_preview" and e.is_dir else [e]
            doomed += [c for c in candidates if c.is_dir and c.name == clone_id]
    for entry in doomed:
        mtp.delete(entry)  # Android deletes a folder's contents with it
    return len(doomed)
