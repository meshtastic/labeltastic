# SPDX-FileCopyrightText: Meshtastic contributors
# SPDX-License-Identifier: GPL-3.0-only
"""The Game Boy Printer's packets and session, against a fake that answers as Pan Docs
describes. Nothing here has met a real printer."""

from types import SimpleNamespace

import pytest
from PIL import Image

from labeltastic import gameboy
from labeltastic.contact import SAMPLE_NODE
from labeltastic.fonts import TEXT_FONTS, _first_font
from labeltastic.links import (
    SAMPLE_CHANNEL_URL,
    SAMPLE_CONNECT_URL,
    parse_channel_url,
    parse_connect_url,
)
from labeltastic.printing import print_label
from labeltastic.profiles import PROFILES, pick_layout

needs_a_text_font = pytest.mark.skipif(
    _first_font(TEXT_FONTS, 12) is None, reason="no DejaVu/Arial on this host"
)


def test_packets_match_the_ones_the_reference_senders_use():
    # INIT, INQU and EMPT from PC-to-Game-Boy-Printer-interface, byte for byte.
    assert gameboy.packet(0x01).hex() == "88330100000001000000"
    assert gameboy.packet(0x0F).hex() == "88330f0000000f000000"
    assert gameboy.packet(0x04).hex() == "88330400000004000000"
    # 640 bytes of 0xff: 0x04 + 0x80 + 0x02 + 640 * 0xff = 0x27e06, cut to 16 bits
    full = gameboy.packet(0x04, b"\xff" * 640)
    assert full[:6].hex() == "883304008002"
    assert full[-4:].hex() == "067e0000"


def test_a_black_dot_lands_in_its_tile_as_color_3():
    img = Image.new("L", (160, 16), 255)
    img.putpixel((9, 10), 0)  # second tile across, second row of tiles, its row 2, dot 1
    data = gameboy.tiles(img)
    assert len(data) == 640
    at = (20 + 1) * 16 + 2 * 2
    assert {i: b for i, b in enumerate(data) if b} == {at: 0x40, at + 1: 0x40}


def test_a_long_badge_joins_above_its_last_144_rows_and_feeds_only_at_the_end():
    jobs = gameboy.print_jobs(Image.new("L", (160, 256), 255), density=3)
    assert [sum(len(p) == 650 for p in job) for job in jobs] == [7, 9]
    # Without the empty data packet before it the printer ignores a print command.
    assert all(job[-2] == gameboy.packet(0x04) for job in jobs)
    # sheets, margins, palette, exposure
    assert [job[-1][6:10].hex() for job in jobs] == ["0100e440", "0103e440"]


class FakePrinter:
    """Answers each packet, printing for two status reads after a print command."""

    def __init__(self, fault_on=None, fault=0, alive=0x81):
        self.sent, self.reply, self.busy = [], b"", 0
        self.fault_on, self.fault, self.alive = fault_on, fault, alive
        self.commands_while_printing = []
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        self.closed = True

    def read_until(self, expected):
        return expected

    def reset_input_buffer(self):
        self.reply = b""

    def write(self, data):
        command = data[2]
        self.sent.append(command)
        if self.busy and command != 0x0F:
            self.commands_while_printing.append(command)
        status = 0x04
        if command == 0x02:
            self.busy = 3
        elif self.busy:
            self.busy -= 1
            status = 0x06 if self.busy else 0x04
        if command == self.fault_on:
            status |= self.fault
        self.reply = bytes(len(data) - 2) + bytes([self.alive, status])

    def read(self, size):
        return self.reply[:size]


@pytest.fixture
def wired(monkeypatch):
    import serial

    monkeypatch.setattr(gameboy.time, "sleep", lambda s: None)

    def wire(printer):
        monkeypatch.setattr(serial, "Serial", lambda *a, **k: printer)
        return printer

    return wire


def test_the_second_print_waits_for_the_first_to_finish(wired):
    printer = wired(FakePrinter())
    gameboy.print_image("port", Image.new("L", (160, 256), 255), density=3)
    assert printer.sent.count(0x02) == 2
    assert printer.commands_while_printing == []
    assert printer.closed


@pytest.mark.parametrize(
    "printer,message",
    [
        (FakePrinter(fault_on=0x04, fault=0x01), "checksum error"),
        (FakePrinter(fault_on=0x02, fault=0x20), "paper jam"),
        (FakePrinter(alive=0xFF), "no printer on the link cable"),
    ],
    ids=["bad data", "jam", "unplugged"],
)
def test_a_print_the_printer_cannot_do_fails_with_its_reason(printer, message, wired):
    wired(printer)
    with pytest.raises(gameboy.PrinterError, match=message):
        gameboy.print_image("port", Image.new("L", (160, 144), 255), density=3)
    assert printer.closed


@needs_a_text_font
@pytest.mark.parametrize("kind", ["name-tag", "connect", "channel"])
def test_every_label_kind_prints_with_blank_rows_where_the_prints_join(kind, wired):
    printer = wired(FakePrinter())
    subject = {
        "name-tag": SAMPLE_NODE,
        "connect": {**SAMPLE_NODE, "connect": parse_connect_url(SAMPLE_CONNECT_URL, "wifi")},
        "channel": parse_channel_url(SAMPLE_CHANNEL_URL),
    }[kind]
    profile = PROFILES["gameboy"]
    img = pick_layout(profile, 3, kind).render(subject, profile)
    join = img.height - 9 * 16
    assert img.crop((0, join - 1, 160, join + 1)).getextrema() == (255, 255)
    args = SimpleNamespace(density=3, dry_run=False, flip=False, printer_addr="port", label=kind)
    assert print_label(subject, args, profile)
    assert printer.sent.count(0x02) == 2
