import io
import zipfile

import pytest

from rc2_explorer import missions
from rc2_explorer import mtp as m
from test_mtp import FakeDevice


def kmz(route, name="wpmz/waylines.wpml"):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(name, route)
    return buf.getvalue()


OLD, NEW = kmz("old"), kmz("new" * 1000)


def device(*ids):
    objects, parent = {}, m.ROOT
    for h, name in enumerate(missions.WAYPOINT_DIR.split("/"), 1):
        objects[h] = (parent, name, None)
        parent = h
    for i, mission_id in enumerate(ids):
        folder = 100 + i * 10
        objects[folder] = (parent, mission_id, None)
        objects[folder + 1] = (folder, f"{mission_id}.kmz", OLD)
        objects[folder + 2] = (folder, "other.jpg", b"keep")
    return FakeDevice(objects)


def contents(dev):
    return {name: data for _, name, data in dev.objects.values() if data is not None}


def test_load_replaces_only_the_chosen_mission(tmp_path):
    dev = device("AAA", "BBB")
    with m.MTP(dev) as client:
        mission_id, backup = missions.load(client, NEW, "bb", tmp_path)
    assert mission_id == "BBB"
    assert backup.read_bytes() == OLD
    assert contents(dev) == {"AAA.kmz": OLD, "BBB.kmz": NEW, "other.jpg": b"keep"}


@pytest.mark.parametrize("ids, wanted, error", [
    (("AAA", "BBB"), None, "Several"), (("AAA",), "ZZZ", "No matching"), ((), None, "No matching")])
def test_unclear_target_changes_nothing(tmp_path, ids, wanted, error):
    dev = device(*ids)
    before = dict(dev.objects)
    with m.MTP(dev) as client, pytest.raises(m.MTPError, match=error):
        missions.load(client, NEW, wanted, tmp_path)
    assert dev.objects == before


@pytest.mark.parametrize("data", [b"not a zip", kmz("x", "doc.kml")])
def test_bad_kmz_changes_nothing(tmp_path, data):
    dev = device("AAA")
    before = dict(dev.objects)
    with m.MTP(dev) as client, pytest.raises(m.MTPError):
        missions.load(client, data, None, tmp_path)
    assert dev.objects == before


def test_failed_upload_keeps_a_backup(tmp_path):
    dev = device("AAA")
    dev.fail_upload = True
    with m.MTP(dev) as client, pytest.raises(m.MTPError, match="original is saved"):
        missions.load(client, NEW, None, tmp_path)
    (backup,) = tmp_path.iterdir()
    assert backup.read_bytes() == OLD


def paths(dev):
    def path(h):
        parent, name, _ = dev.objects[h]
        return name if parent == m.ROOT else f"{path(parent)}/{name}"
    return {path(h): o[2] for h, o in dev.objects.items()}


def device_with_images():
    dev = device("AAA")
    waypoint = dev.objects[100][0]
    dev.objects |= {
        200: (100, "image", None), 201: (200, "WP_1.jpg", b"thumb"),
        210: (waypoint, "map_preview", None), 211: (210, "AAA", None),
        212: (211, "AAA.jpg", b"map"),
    }
    return dev


def test_clone_then_remove(tmp_path):
    dev, record = device_with_images(), tmp_path / "clones.txt"
    before = paths(dev)
    with m.MTP(dev) as client:
        old_id, new_id = missions.clone(client, None, record)
        added = {k: v for k, v in paths(dev).items() if k not in before}
        assert added == {k.replace("AAA", new_id): v for k, v in before.items() if "AAA" in k}
        assert len(added) == 7
        assert missions.remove_clone(client, new_id, record) == 2
    assert paths(dev) == before


def test_remove_refuses_real_missions(tmp_path):
    dev = device_with_images()
    before = paths(dev)
    with m.MTP(dev) as client, pytest.raises(m.MTPError, match="wasn't made by"):
        missions.remove_clone(client, "AAA", tmp_path / "clones.txt")
    assert paths(dev) == before


def test_failed_clone_can_be_removed(tmp_path):
    dev, record = device_with_images(), tmp_path / "clones.txt"
    before = paths(dev)
    dev.fail_upload = True
    with m.MTP(dev) as client:
        with pytest.raises(m.MTPError, match="Clean up"):
            missions.clone(client, None, record)
        missions.remove_clone(client, record.read_text().strip(), record)
    assert paths(dev) == before


def test_load_and_choose_accept_a_label(tmp_path):
    # labels maps lowercased label -> lowercased uuid, as cli.label_index builds it
    labels = {"slot 2": "bbb"}
    dev = device("AAA", "BBB")
    with m.MTP(dev) as client:
        folder, _ = missions.choose(missions.missions(client), "Slot 2", labels)
        assert folder.name == "BBB"
    # the full load path resolves the label too
    with m.MTP(device("AAA", "BBB")) as client:
        mission_id, _ = missions.load(client, NEW, "slot 2", tmp_path, labels)
        assert mission_id == "BBB"
