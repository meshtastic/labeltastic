# SPDX-FileCopyrightText: Meshtastic contributors
# SPDX-License-Identifier: GPL-3.0-only
"""The Core Innovations CTP-500: ESC/POS raster over Bluetooth serial (RFCOMM channel 1).

Units that speak the framed 51 78 "cat printer" protocol instead are sold under the same
name and are not supported."""

import socket
import struct
import time

RFCOMM_CHANNEL = 1
CONNECT_TIMEOUT_S = 15
STATUS_TIMEOUT_S = 2
SEND_TIMEOUT_S = 60

INIT = b"\x1b\x40"
DARKNESS = b"\x1d\x49\xf0"  # + one byte; the phone app sends up to 0x19
RASTER = b"\x1d\x76\x30\x00"  # + bytes per row and rows, both 16-bit little-endian
FEED = b"\n" * 4  # clears the tear bar
STATUS = b"\x1e\x47\x03"  # answered "HV=...,SV=...,VOLT=...,DPI=384,"

# Closing the link discards whatever the printer has buffered, and nothing reports the end
# of a print, so wait out a full buffer. Sizes from TiMini-Print#52, measured on one unit.
BUFFER_BYTES = 12 * 1024
DRAIN_BYTES_PER_S = 2 * 1024
DRAIN_MARGIN_S = 1


def build_job(img, density):
    """The bytes that print `img`, a head-wide greyscale label, at `density` 1-5."""
    # 1 is black, leftmost dot in the high bit. Thresholded, because convert("1") alone
    # dithers antialiased edges into the QR's quiet zone.
    dots = img.convert("L").point(lambda v: 255 if v < 128 else 0).convert("1")
    header = RASTER + struct.pack("<HH", (img.width + 7) // 8, img.height)
    return INIT + DARKNESS + bytes([density * 5]) + header + dots.tobytes() + FEED


def describe(img, density):
    job = build_job(img, density)
    return (
        f"{len(job)} byte ESC/POS job for {img.width}x{img.height}, "
        f"{drain_seconds(job):.1f} s to drain"
    )


def drain_seconds(job):
    return min(len(job), BUFFER_BYTES) / DRAIN_BYTES_PER_S + DRAIN_MARGIN_S


def connect(address):
    if not hasattr(socket, "AF_BLUETOOTH"):
        raise RuntimeError(
            "this Python has no Bluetooth sockets (uv's builds and macOS lack them); "
            "use the system Python on Linux"
        )
    sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
    try:
        sock.settimeout(CONNECT_TIMEOUT_S)
        sock.connect((address, RFCOMM_CHANNEL))
    except OSError:
        sock.close()
        raise
    return sock


def read_status(sock):
    """The printer's status text, or "" when it does not answer."""
    sock.settimeout(STATUS_TIMEOUT_S)
    sock.sendall(STATUS)
    try:
        return sock.recv(64).decode("ascii", "replace")
    except TimeoutError:
        return ""


def probe(address):
    """Connect and ask for status; raises when the printer cannot be reached."""
    with connect(address) as sock:
        return read_status(sock)


def print_image(address, img, density):
    job = build_job(img, density)
    with connect(address) as sock:
        status = read_status(sock)
        if "HV=" in status:
            print(f"  printer: {status.rstrip(',')}")
        else:
            print(
                "  WARNING: no status from the printer; if nothing prints, this unit may "
                "speak the 51 78 protocol, which labeltastic does not"
            )
        sock.settimeout(SEND_TIMEOUT_S)
        sock.sendall(job)
        time.sleep(drain_seconds(job))
    print("  sent (this printer does not confirm a print)")
