# SPDX-FileCopyrightText: Meshtastic contributors
# SPDX-License-Identifier: GPL-3.0-only
"""The Game Boy Printer, through an Arduino running Raphael-Boichot's
PC-to-Game-Boy-Printer-interface, which relays each serial byte to the link cable and
sends back the byte the printer answered. Protocol: gbdev.io/pandocs/Gameboy_Printer."""

import time

BAUD = 9600
# Opening the port resets an Arduino. The sketch says so when it is up; older ones don't.
BOOT_S = 3.5
GREETING = b"Waiting for data\r\n"
READ_TIMEOUT_S = 3

MAGIC = b"\x88\x33"
INIT, PRINT, DATA, STATUS = 0x01, 0x02, 0x04, 0x0F
ALIVE = 0x81

PRINTING = 0x02
FAULTS = {
    0x80: "low battery",
    0x40: "other error",
    0x20: "paper jam",
    0x10: "packet error",
    0x01: "checksum error",
}

WIDTH = 160
ROWS_PER_PACKET = 16
# What games send per print; the printer's 8 KB holds little more.
PACKETS_PER_PRINT = 9
PALETTE = 0xE4  # color 3 is black
FEED_AFTER = 0x03
EXPOSURE = {1: 0x00, 2: 0x20, 3: 0x40, 4: 0x60, 5: 0x7F}  # 0x40 is the Game Boy Camera's

POLL_S = 0.25
START_TIMEOUT_S = 5
PRINT_TIMEOUT_S = 40


class PrinterError(RuntimeError):
    pass


def packet(command, data=b""):
    body = bytes([command, 0]) + len(data).to_bytes(2, "little") + data
    # The two zeros clock the printer's answer out: ALIVE, then its status.
    return MAGIC + body + (sum(body) & 0xFFFF).to_bytes(2, "little") + b"\x00\x00"


def tiles(img):
    """`img` as Game Boy tiles, left to right and top to bottom, in black and white."""
    if img.width != WIDTH or img.height % ROWS_PER_PACKET:
        raise ValueError(f"{img.width}x{img.height} is not {WIDTH} wide in 16-row strips")
    bits = img.convert("L").point(lambda v: 255 if v < 128 else 0).convert("1").tobytes()
    across = WIDTH // 8
    out = bytearray()
    for top in range(0, img.height, 8):
        for column in range(across):
            for y in range(top, top + 8):
                # A row is its low bits then its high bits: both set is color 3.
                out += bytes([bits[y * across + column]]) * 2
    return bytes(out)


def print_jobs(img, density):
    """The packets for each print, in order. A badge too long for one print has the short
    print first, so the join lands above the QR at its foot and not across it."""
    raster = tiles(img)
    size = WIDTH * ROWS_PER_PACKET // 4
    data = [packet(DATA, raster[i : i + size]) for i in range(0, len(raster), size)]
    first = len(data) % PACKETS_PER_PRINT
    groups = [data[:first]] if first else []
    groups += [data[i : i + PACKETS_PER_PRINT] for i in range(first, len(data), PACKETS_PER_PRINT)]
    jobs = []
    for i, group in enumerate(groups):
        margins = FEED_AFTER if i == len(groups) - 1 else 0
        go = packet(PRINT, bytes([1, margins, PALETTE, EXPOSURE[density]]))
        jobs.append([packet(INIT), *group, packet(DATA), go])
    return jobs


def describe(img, density):
    jobs = print_jobs(img, density)
    size = sum(len(p) for job in jobs for p in job)
    return (
        f"{size} bytes in {len(jobs)} prints for {img.width}x{img.height}, "
        f"{size * 10 / BAUD:.0f} s to send"
    )


def exchange(port, data):
    """Send one packet whole, since the printer drops one with gaps in it, and return the
    status it answers. Raises on a fault."""
    port.write(data)
    reply = port.read(len(data))
    if len(reply) != len(data):
        raise PrinterError("the Arduino did not answer; is the printer interface sketch on it?")
    if reply[-2] != ALIVE:
        raise PrinterError(
            "no printer on the link cable: check that it is on, and SIN and SOUT are not swapped"
        )
    faults = [name for bit, name in FAULTS.items() if reply[-1] & bit]
    if faults:
        raise PrinterError(f"the printer reports: {', '.join(faults)}")
    return reply[-1]


def connect(address):
    import serial

    port = serial.Serial(address, BAUD, timeout=BOOT_S, write_timeout=READ_TIMEOUT_S)
    try:
        port.read_until(GREETING)
        port.reset_input_buffer()
        port.timeout = READ_TIMEOUT_S
        exchange(port, packet(STATUS))
    except Exception:
        port.close()
        raise
    return port


def probe(address):
    connect(address).close()


def wait_printed(port):
    started = False
    deadline = time.monotonic() + START_TIMEOUT_S
    while time.monotonic() < deadline:
        time.sleep(POLL_S)
        printing = exchange(port, packet(STATUS)) & PRINTING
        if started and not printing:
            return
        if printing and not started:
            started = True
            deadline = time.monotonic() + PRINT_TIMEOUT_S
    raise PrinterError("the print did not finish" if started else "the print did not start")


def print_image(address, img, density):
    jobs = print_jobs(img, density)
    with connect(address) as port:
        for job in jobs:
            for data in job:
                exchange(port, data)
            wait_printed(port)
    print("  printed!")
