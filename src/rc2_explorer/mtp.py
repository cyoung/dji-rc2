"""Minimal MTP client: browse, download, create and delete objects."""

import struct
from dataclasses import dataclass

HEADER = struct.Struct("<IHHI")  # length, container type, code, transaction id
COMMAND, DATA, RESPONSE = 1, 2, 3

GET_DEVICE_INFO = 0x1001
OPEN_SESSION = 0x1002
CLOSE_SESSION = 0x1003
GET_STORAGE_IDS = 0x1004
GET_STORAGE_INFO = 0x1005
GET_OBJECT_HANDLES = 0x1007
GET_OBJECT_INFO = 0x1008
GET_OBJECT = 0x1009
DELETE_OBJECT = 0x100B
SEND_OBJECT_INFO = 0x100C
SEND_OBJECT = 0x100D
GET_OBJECT_PROP_VALUE = 0x9803

OK = 0x2001
SESSION_ALREADY_OPEN = 0x201E
PROP_OBJECT_SIZE = 0xDC04
FORMAT_UNDEFINED = 0x3000
FORMAT_FOLDER = 0x3001
ROOT = 0xFFFFFFFF
UNKNOWN_SIZE = 0xFFFFFFFF  # 32-bit size fields saturate at this for >4 GB files


class MTPError(Exception):
    pass


@dataclass
class Storage:
    id: int
    name: str
    capacity: int
    free: int


@dataclass
class Entry:
    handle: int
    storage_id: int
    name: str
    size: int
    modified: str
    is_dir: bool


def encode_string(s):
    if not s:
        return b"\0"
    raw = (s + "\0").encode("utf-16-le")
    return bytes([len(raw) // 2]) + raw


class Reader:
    """Decodes MTP's little-endian datasets."""

    def __init__(self, data):
        self.data, self.pos = data, 0

    def unpack(self, fmt):
        s = struct.Struct("<" + fmt)
        values = s.unpack_from(self.data, self.pos)
        self.pos += s.size
        return values

    def array(self, code):
        (count,) = self.unpack("I")
        return self.unpack(f"{count}{code}")

    def string(self):
        (chars,) = self.unpack("B")
        raw = self.data[self.pos : self.pos + chars * 2]
        self.pos += chars * 2
        return raw.decode("utf-16-le", "replace").rstrip("\0")


class MTP:
    def __init__(self, transport):
        self.transport = transport
        self.tid = 0
        self.buf = b""
        self.response = ()  # parameters of the latest response

    def __enter__(self):
        try:
            self._call(OPEN_SESSION, 1, accept=(OK, SESSION_ALREADY_OPEN))
        except BaseException:
            self.transport.close()
            raise
        self.tid = 1
        return self

    def __exit__(self, *exc):
        try:
            if exc[0] is None:
                self._call(CLOSE_SESSION)
        finally:
            self.transport.close()

    # -- wire protocol --

    def _fill(self, size):
        while len(self.buf) < size:
            self.buf += self.transport.read()  # may be a zero-length packet

    def _take(self, size):
        self._fill(size)
        out, self.buf = self.buf[:size], self.buf[size:]
        return out

    def _call(self, code, *params, sink=None, size=None, send=None, accept=(OK,)):
        """Run one operation, returning its data (or streaming it to `sink`).

        `send` is a payload to send to the device.

        `size` is the expected payload size, needed when it exceeds 32 bits.
        """
        tid = self.tid
        self.tid += 1
        self.buf = b""
        body = struct.pack(f"<{len(params)}I", *params)
        self.transport.write(HEADER.pack(12 + len(body), COMMAND, code, tid) + body)
        if send is not None:
            self.transport.write(HEADER.pack(12 + len(send), DATA, code, tid) + send)

        chunks = []
        sink = sink or chunks.append
        length, kind, rcode, _ = HEADER.unpack(self._take(12))
        if kind == DATA:
            left = size if length == UNKNOWN_SIZE else length - 12
            if left is None:
                raise MTPError("Device sent data of unknown size")
            while left:
                self._fill(1)
                chunk = self._take(min(left, len(self.buf)))
                sink(chunk)
                left -= len(chunk)
            length, kind, rcode, _ = HEADER.unpack(self._take(12))
        if kind != RESPONSE:
            raise MTPError(f"Unexpected container type {kind}")
        params = self._take(length - 12)
        self.response = struct.unpack(f"<{len(params) // 4}I", params)
        if rcode not in accept:
            raise MTPError(f"Operation 0x{code:04x} failed: response 0x{rcode:04x}")
        return b"".join(chunks)

    # -- operations --

    def device_info(self):
        r = Reader(self._call(GET_DEVICE_INFO))
        r.unpack("HIH")
        r.string()
        r.unpack("H")
        for _ in range(5):  # supported operations, events, properties, formats
            r.array("H")
        return dict(zip(("manufacturer", "model", "version", "serial"),
                        (r.string() for _ in range(4))))

    def storages(self):
        result = []
        for sid in Reader(self._call(GET_STORAGE_IDS)).array("I"):
            r = Reader(self._call(GET_STORAGE_INFO, sid))
            _, _, _, capacity, free, _ = r.unpack("HHHQQI")
            name = r.string() or r.string() or f"storage-{sid:08x}"
            result.append(Storage(sid, name.replace("/", "_"), capacity, free))
        return result

    def children(self, storage_id, parent=ROOT):
        data = self._call(GET_OBJECT_HANDLES, storage_id, 0, parent)
        entries = [self.entry(h) for h in Reader(data).array("I")]
        return sorted(entries, key=lambda e: (not e.is_dir, e.name.lower()))

    def entry(self, handle):
        r = Reader(self._call(GET_OBJECT_INFO, handle))
        fields = r.unpack("IHHIHIIIIIIIHII")
        storage_id, fmt, size = fields[0], fields[1], fields[3]
        name, _created, modified = r.string(), r.string(), r.string()
        is_dir = fmt == FORMAT_FOLDER
        if size == UNKNOWN_SIZE and not is_dir:
            data = self._call(GET_OBJECT_PROP_VALUE, handle, PROP_OBJECT_SIZE)
            (size,) = struct.unpack("<Q", data)
        return Entry(handle, storage_id, name, 0 if is_dir else size, modified, is_dir)

    def resolve(self, path):
        """Turn '/<storage>/<dir>/<file>' into a Storage or Entry."""
        first, *rest = [p for p in path.split("/") if p]
        node = next((s for s in self.storages() if s.name == first), None)
        if node is None:
            raise MTPError(f"No such storage: {first}")
        for part in rest:
            node = next((e for e in self.list(node) if e.name == part), None)
            if node is None:
                raise MTPError(f"Not found: {part} (in {path})")
        return node

    def list(self, node):
        if isinstance(node, Storage):
            return self.children(node.id)
        return self.children(node.storage_id, node.handle) if node.is_dir else [node]

    def download(self, entry, sink):
        tid = self.tid
        try:
            self._call(GET_OBJECT, entry.handle, sink=sink, size=entry.size)
        except (KeyboardInterrupt, OSError):
            self.transport.cancel(tid)
            raise

    def _create(self, folder, name, fmt, size):
        is_dir = fmt == FORMAT_FOLDER
        info = struct.pack(
            "<IHHIHIIIIIIIHII", folder.storage_id, fmt, 0, size,
            0, 0, 0, 0, 0, 0, 0, folder.handle, int(is_dir), 0, 0,
        ) + encode_string(name) + encode_string("") * 3
        self._call(SEND_OBJECT_INFO, folder.storage_id, folder.handle, send=info)
        return self.response[2]

    def upload(self, folder, name, data):
        """Create a new file in `folder` and return its handle."""
        handle = self._create(folder, name, FORMAT_UNDEFINED, len(data))
        self._call(SEND_OBJECT, send=data)
        return handle

    def mkdir(self, folder, name):
        """Create a new folder in `folder` and return its Entry."""
        return self.entry(self._create(folder, name, FORMAT_FOLDER, 0))

    def delete(self, entry):
        self._call(DELETE_OBJECT, entry.handle, 0)
