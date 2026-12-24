"""Finds the RC 2's MTP interface and moves raw bytes over USB."""

import ctypes.util
import struct
from pathlib import Path

import usb.backend.libusb1
import usb.core
import usb.util

from .mtp import MTPError

DJI_VENDOR_ID = 0x2CA3
READ_SIZE = 1024 * 1024
TIMEOUT_MS = 20_000


def _find_library(name):
    # Non-Homebrew Pythons don't search Homebrew's lib directories.
    for prefix in ("/opt/homebrew", "/usr/local"):
        path = Path(prefix, "lib/libusb-1.0.dylib")
        if path.exists():
            return str(path)
    return ctypes.util.find_library(name)


def _is_mtp(interface):
    return (interface.bInterfaceClass, interface.bInterfaceSubClass) == (6, 1)


class USBTransport:
    def __init__(self):
        backend = usb.backend.libusb1.get_backend(find_library=_find_library)
        if backend is None:
            raise MTPError("libusb not found. Install it with: brew install libusb")
        self.dev = usb.core.find(idVendor=DJI_VENDOR_ID, backend=backend)
        if self.dev is None:
            raise MTPError("No DJI device on USB. Is the RC 2 on and fully booted?")
        # Use the active configuration; setting one would disrupt other interfaces.
        self.intf = usb.util.find_descriptor(
            self.dev.get_active_configuration(), custom_match=_is_mtp
        )
        if self.intf is None:
            raise MTPError("DJI device found, but it has no MTP interface.")
        for ep in self.intf:
            if usb.util.endpoint_type(ep.bmAttributes) != usb.util.ENDPOINT_TYPE_BULK:
                continue
            if usb.util.endpoint_direction(ep.bEndpointAddress) == usb.util.ENDPOINT_IN:
                self.ep_in = ep
            else:
                self.ep_out = ep
        try:
            usb.util.claim_interface(self.dev, self.intf.bInterfaceNumber)
        except usb.core.USBError as e:
            usb.util.dispose_resources(self.dev)
            raise MTPError(
                f"Can't claim the MTP interface ({e}). Another program holds it: "
                "usually macOS's ptpcamerad, or OpenMTP. See README."
            ) from e

    def write(self, data):
        self.ep_out.write(data, TIMEOUT_MS)
        if len(data) % self.ep_out.wMaxPacketSize == 0:
            self.ep_out.write(b"", TIMEOUT_MS)  # marks the end of the transfer

    def read(self):
        return bytes(self.ep_in.read(READ_SIZE, TIMEOUT_MS))

    def cancel(self, transaction_id):
        """Abort a transfer (USB still-image class request) and drain leftovers."""
        self.dev.ctrl_transfer(
            0x21, 0x64, 0, self.intf.bInterfaceNumber,
            struct.pack("<HI", 0x4001, transaction_id),
        )
        try:
            while True:
                self.ep_in.read(READ_SIZE, 500)
        except usb.core.USBError:
            pass

    def close(self):
        usb.util.dispose_resources(self.dev)
