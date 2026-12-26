# SPDX-FileCopyrightText: Meshtastic contributors
# SPDX-License-Identifier: GPL-3.0-only
"""The CTP-500's wire format and session. Nothing here has met a real printer; the
expected bytes are the ESC/POS GS v 0 layout and the values captured by other projects."""

import sys
from types import SimpleNamespace

import pytest
from PIL import Image

from labeltastic import cli, ctp500
from labeltastic.contact import SAMPLE_NODE
from labeltastic.fonts import text_font
from labeltastic.links import (
    SAMPLE_CHANNEL_URL,
    SAMPLE_CONNECT_URL,
    parse_channel_url,
    parse_connect_url,
)
from labeltastic.printing import print_label
from labeltastic.profiles import PROFILES, with_label_length

ADDRESS = "00:00:00:00:00:01"


def has_font():
    try:
        text_font(12)
    except Exception:
        return False
    return True


needs_font = pytest.mark.skipif(not has_font(), reason="no text font on this host")


def test_a_job_is_msb_first_black_is_one_with_little_endian_sizes():
    img = Image.new("L", (384, 300), 255)
    img.putpixel((0, 0), 0)
    img.putpixel((9, 299), 0)
    job = ctp500.build_job(img, density=5)
    # 48 bytes per row, 300 rows = 0x012c; 0x19 is the darkness the phone app sends
    head = bytes.fromhex("1b40 1d49f019 1d763000 3000 2c01")
    assert job.startswith(head)
    raster = job[len(head) : len(head) + 48 * 300]
    assert raster[0] == 0x80
    assert raster[48 * 299 + 1] == 0x40
    assert sum(raster) == 0x80 + 0x40
    assert job[len(head) + 48 * 300 :] == b"\n\n\n\n"


def test_light_grey_antialiasing_leaves_no_stray_dots():
    job = ctp500.build_job(Image.new("L", (384, 8), 200), density=3)
    assert job[-4 - 48 * 8 : -4] == bytes(48 * 8)


class FakeSocket:
    def __init__(self, status):
        self.status = status
        self.events = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.events.append(("close", None))

    def settimeout(self, seconds):
        pass

    def sendall(self, data):
        self.events.append(("send", data))

    def recv(self, length):
        if self.status is None:
            raise TimeoutError
        return self.status


@pytest.fixture
def wired(monkeypatch):
    def wire(status):
        sock = FakeSocket(status)
        monkeypatch.setattr(ctp500, "connect", lambda address: sock)
        monkeypatch.setattr(ctp500.time, "sleep", lambda s: sock.events.append(("sleep", s)))
        return sock

    return wire


def test_the_link_stays_open_until_the_printers_buffer_has_printed(wired):
    # The printer drops up to 12 KB of unprinted data when the link closes.
    sock = wired(b"HV=V1.0A,SV=V1.30,VOLT=8321mv,DPI=384,")
    ctp500.print_image(ADDRESS, Image.new("L", (384, 636), 0), density=3)
    assert [name for name, _ in sock.events] == ["send", "send", "sleep", "close"]
    assert sock.events[2][1] >= 12 * 1024 / 2048


@needs_font
def test_a_printer_that_ignores_the_status_request_still_gets_the_badge(wired, capsys):
    sock = wired(None)
    args = SimpleNamespace(density=3, dry_run=False, flip=False, printer_addr=ADDRESS)
    assert print_label(SAMPLE_NODE, args, PROFILES["ctp500"])
    job = sock.events[1][1]
    assert len(job) == 2 + 4 + 8 + 48 * 236 + 4
    assert "WARNING: no status" in capsys.readouterr().out


@needs_font
@pytest.mark.parametrize("length_mm", [None, 80])
@pytest.mark.parametrize("kind", ["name-tag", "connect", "channel"])
def test_every_label_kind_prints_at_its_full_length(kind, length_mm, wired):
    sock = wired(None)
    subject = {
        "name-tag": SAMPLE_NODE,
        "connect": {**SAMPLE_NODE, "connect": parse_connect_url(SAMPLE_CONNECT_URL, "wifi")},
        "channel": parse_channel_url(SAMPLE_CHANNEL_URL),
    }[kind]
    profile = PROFILES["ctp500"]
    if length_mm:
        profile = with_label_length(profile, length_mm)
    args = SimpleNamespace(density=3, dry_run=False, flip=False, printer_addr=ADDRESS, label=kind)
    assert print_label(subject, args, profile)
    rows = int.from_bytes(sock.events[1][1][12:14], "little")
    assert rows == (636 if length_mm else 236)


def run_cli(monkeypatch, *argv):
    seen = []
    monkeypatch.setattr(sys, "argv", ["labeltastic", "--sample", *argv])
    monkeypatch.setattr(cli, "resolve_ports", lambda args, need_radio=True: None)
    monkeypatch.setattr(cli, "print_label", lambda node, args, profile: seen.append(args) or True)
    with pytest.raises(SystemExit) as stop:
        cli.main()
    return stop.value.code, seen


@pytest.mark.parametrize(
    "argv", [["--conn", "usb"], ["--die-cut"], []], ids=["usb", "die-cut", "no-address"]
)
def test_the_ctp500_refuses_what_it_cannot_do(monkeypatch, argv):
    address = ["--printer-port", ADDRESS] if argv else []
    code, seen = run_cli(monkeypatch, "--printer", "ctp500", *address, *argv)
    assert code == 2
    assert not seen


def test_only_the_ctp500_defaults_to_bluetooth(monkeypatch):
    for printer, conn in (("ctp500", "bluetooth"), ("b1", "usb"), ("d110", "usb")):
        code, seen = run_cli(monkeypatch, "--printer", printer, "--printer-port", ADDRESS)
        assert (code, seen[0].conn) == (0, conn)
