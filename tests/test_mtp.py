"""Runs the client against a simulated MTP device; no hardware needed."""

import struct

import pytest

from rc2_explorer import mtp as m
from rc2_explorer.cli import pull

SID = 0x10001


def mtp_str(s):
    return bytes([len(s) + 1]) + (s + "\0").encode("utf-16-le") if s else b"\0"


def object_info(fmt, size, name):
    head = struct.pack("<IHHIHIIIIIIIHII", SID, fmt, 0, size, *[0] * 11)
    return head + mtp_str(name) + mtp_str("") + mtp_str("20261223T221100") + mtp_str("")


class FakeDevice:
    """handle -> (parent, name, content); content None means folder."""

    def __init__(self, objects, packet=512, split_header=False):
        self.objects, self.packet, self.split = dict(objects), packet, split_header
        self.fail_upload = False
        self.queue, self.closed, self.huge = [], False, set()

    def write(self, data):
        _, kind, code, tid = m.HEADER.unpack_from(data)
        if kind == m.DATA:
            self.receive(code, tid, data[12:])
            return
        params = struct.unpack(f"<{(len(data) - 12) // 4}I", data[12:])
        if code in (m.SEND_OBJECT_INFO, m.SEND_OBJECT):
            self.params = params
            return
        payload, rcode = self.handle(code, params)
        if payload is not None:
            oversized = code == m.GET_OBJECT and params[0] in self.huge
            length = m.UNKNOWN_SIZE if oversized else 12 + len(payload)
            header = m.HEADER.pack(length, m.DATA, code, tid)
            parts = [header, payload] if self.split else [header + payload]
            for part in parts:
                self.queue += [part[i : i + 700] for i in range(0, len(part), 700)]
            if len(parts[-1]) % self.packet == 0:
                self.queue.append(b"")  # zero-length packet ends the transfer
        self.queue.append(m.HEADER.pack(12, m.RESPONSE, rcode, tid))

    def receive(self, code, tid, data):
        out, rcode = (), m.OK
        if code == m.SEND_OBJECT_INFO:
            r = m.Reader(data)
            fmt = r.unpack("IHHIHIIIIIIIHII")[1]
            self.new = max(self.objects) + 1
            self.objects[self.new] = (
                self.params[1], r.string(), None if fmt == m.FORMAT_FOLDER else b"")
            out = (*self.params, self.new)
        elif self.fail_upload:
            rcode = 0x2002
        else:
            parent, name, _ = self.objects[self.new]
            self.objects[self.new] = (parent, name, data)
        body = struct.pack(f"<{len(out)}I", *out)
        self.queue.append(m.HEADER.pack(12 + len(body), m.RESPONSE, rcode, tid) + body)

    def read(self):
        return self.queue.pop(0)

    def remove(self, handle):
        del self.objects[handle]
        for child in [h for h, o in self.objects.items() if o[0] == handle]:
            self.remove(child)

    def close(self):
        self.closed = True

    def handle(self, code, p):
        if code == m.GET_STORAGE_IDS:
            return struct.pack("<II", 1, SID), m.OK
        if code == m.GET_STORAGE_INFO:
            return struct.pack("<HHHQQI", 3, 2, 0, 1000, 400, 0) + mtp_str("SD") + mtp_str(""), m.OK
        if code == m.GET_OBJECT_HANDLES:
            hs = [h for h, o in self.objects.items() if o[0] == p[2]]
            return struct.pack(f"<I{len(hs)}I", len(hs), *hs), m.OK
        if code == m.GET_OBJECT_INFO:
            _, name, content = self.objects[p[0]]
            if content is None:
                return object_info(m.FORMAT_FOLDER, 0, name), m.OK
            size = m.UNKNOWN_SIZE if p[0] in self.huge else len(content)
            return object_info(0x3000, size, name), m.OK
        if code == m.GET_OBJECT_PROP_VALUE:
            return struct.pack("<Q", len(self.objects[p[0]][2])), m.OK
        if code == m.GET_OBJECT:
            content = self.objects[p[0]][2]
            return (None, 0x200F) if content == b"denied" else (content, m.OK)
        if code == m.DELETE_OBJECT:
            self.remove(p[0])
        return None, m.OK


OBJECTS = {
    1: (m.ROOT, "DCIM", None),
    2: (1, "a.mp4", bytes(range(256)) * 10),
    3: (1, "aligned.bin", b"x" * (512 * 4 - 12)),
    4: (1, "empty.txt", b""),
}


@pytest.mark.parametrize("split", [False, True])
def test_pull_tree(tmp_path, split):
    dev = FakeDevice(OBJECTS, split_header=split)
    with m.MTP(dev) as client:
        pull(client, client.resolve("/SD/DCIM"), tmp_path)
    for name, content in (o[1:] for h, o in OBJECTS.items() if h > 1):
        assert (tmp_path / "DCIM" / name).read_bytes() == content
    assert dev.closed


def test_listing():
    with m.MTP(FakeDevice(OBJECTS)) as client:
        (storage,) = client.storages()
        assert (storage.name, storage.capacity, storage.free) == ("SD", 1000, 400)
        (dcim,) = client.list(storage)
        assert dcim.is_dir
        assert [(e.name, e.size) for e in client.list(dcim)] == [
            ("a.mp4", 2560), ("aligned.bin", 2036), ("empty.txt", 0)]
        with pytest.raises(m.MTPError, match="Not found: nope"):
            client.resolve("/SD/nope")


def test_file_whose_size_overflows_32_bits(tmp_path):
    dev = FakeDevice(OBJECTS)
    dev.huge = {2}
    with m.MTP(dev) as client:
        entry = client.resolve("/SD/DCIM/a.mp4")
        assert entry.size == 2560
        pull(client, entry, tmp_path)
    assert (tmp_path / "a.mp4").read_bytes() == OBJECTS[2][2]


def test_existing_file_is_not_overwritten(tmp_path):
    (tmp_path / "a.mp4").write_text("mine")
    with m.MTP(FakeDevice(OBJECTS)) as client:
        pull(client, client.resolve("/SD/DCIM/a.mp4"), tmp_path)
    assert (tmp_path / "a.mp4").read_text() == "mine"


@pytest.mark.parametrize("name", ["..", "../evil", "/etc/evil"])
def test_unsafe_names_are_refused(tmp_path, name):
    with m.MTP(FakeDevice({1: (m.ROOT, name, b"x")})) as client:
        with pytest.raises(m.MTPError, match="Unsafe"):
            pull(client, client.entry(1), tmp_path)


def test_failed_download_leaves_nothing(tmp_path):
    with m.MTP(FakeDevice({1: (m.ROOT, "f", b"denied")})) as client:
        with pytest.raises(m.MTPError, match="0x200f"):
            pull(client, client.entry(1), tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_pull_filters(tmp_path):
    objects = {**OBJECTS, 5: (1, "logs", None), 6: (5, "log.txt", b"x")}
    with m.MTP(FakeDevice(objects)) as client:
        pull(client, client.resolve("/SD/DCIM"), tmp_path, 2100, ["logs"])
    assert {p.name for p in (tmp_path / "DCIM").iterdir()} == {"aligned.bin", "empty.txt"}
