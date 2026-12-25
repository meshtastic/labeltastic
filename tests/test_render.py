# SPDX-FileCopyrightText: Meshtastic contributors
# SPDX-License-Identifier: GPL-3.0-only
"""End-to-end render and encode, with no printer and no radio.

Deliberately not pixel-golden: the text fonts come from the host, so exact
pixels differ between a Pi, a CI runner and a dev laptop. What must hold
everywhere is the geometry and the wire format.
"""

import struct

import pytest
from PIL import Image, ImageDraw

from labeltastic._vendor.niimprint import PrinterClient
from labeltastic.contact import SAMPLE_NODE
from labeltastic.fonts import TEXT_FONTS, _first_font, mixed_len
from labeltastic.links import (
    SAMPLE_CHANNEL_URL,
    SAMPLE_CONNECT_URL,
    connect_url,
    parse_channel_url,
    parse_connect_url,
)
from labeltastic.logo import mpwrd_logo
from labeltastic.profiles import (
    LABEL_KINDS,
    PROFILES,
    pick_layout,
    to_printer_orientation,
    with_label_length,
    with_round_labels,
)
from labeltastic.render import COMPACT_EDGE_PX, COMPACT_END_PX, band, wrap_two

needs_a_text_font = pytest.mark.skipif(
    _first_font(TEXT_FONTS, 12) is None,
    reason="no DejaVu/Arial on this host — install fonts-dejavu-core",
)


def encode(img):
    return list(PrinterClient._encode_image_counted(None, img))


def render(profile_name, label_type):
    profile = PROFILES[profile_name]
    layout = pick_layout(profile, label_type)
    img = layout.render(SAMPLE_NODE, profile)
    return profile, layout, img


CASES = [("d110", 3), ("d110", 1), ("b1", 1)]


@needs_a_text_font
@pytest.mark.parametrize("profile_name,label_type", CASES)
def test_render_produces_a_printable_page(profile_name, label_type):
    profile, layout, img = render(profile_name, label_type)
    out = to_printer_orientation(img, layout, profile)
    assert out.width == profile.head_px
    assert out.height > 0
    assert img.mode == "L"


@needs_a_text_font
@pytest.mark.parametrize("profile_name,label_type", CASES)
def test_die_cut_pages_never_overrun_the_label(profile_name, label_type):
    profile, layout, img = render(profile_name, label_type)
    if layout is not profile.die_layout:
        pytest.skip("continuous roll — length is free")
    out = to_printer_orientation(img, layout, profile)
    assert out.height <= profile.die_len_px


@needs_a_text_font
@pytest.mark.parametrize("profile_name,label_type", CASES)
def test_every_inked_row_carries_its_per_third_counts(profile_name, label_type):
    # The failure this catches prints blank or garbled with no error from the
    # printer — see Profile.__post_init__.
    profile, layout, img = render(profile_name, label_type)
    pkts = encode(to_printer_orientation(img, layout, profile))
    inked = [p for p in pkts if p.type == 0x85]
    assert inked, "a badge with no ink is not a badge"
    assert not [p for p in inked if p.data[2:5] == b"\x00\x00\x00"]


@needs_a_text_font
@pytest.mark.parametrize("profile_name,label_type", CASES)
def test_the_page_has_ink_in_every_third_of_its_length(profile_name, label_type):
    # A layout that renders its QR off-canvas still passes the geometry checks;
    # this notices a third of the label coming out blank.
    _, _, img = render(profile_name, label_type)
    long_axis = max(img.size)
    horizontal = img.width >= img.height
    for i in range(3):
        lo, hi = long_axis * i // 3, long_axis * (i + 1) // 3
        band = img.crop((lo, 0, hi, img.height) if horizontal else (0, lo, img.width, hi))
        assert band.getextrema()[0] < 128, f"third {i} of the label is blank"


def test_a_blank_page_encodes_as_empty_rows_not_inked_ones():
    pkts = encode(Image.new("L", (96, 32), 255))
    assert pkts
    assert all(p.type == 0x84 for p in pkts)  # 0x84 = blank-row run


def test_identical_rows_compress_into_one_packet():
    img = Image.new("L", (96, 40), 255)
    for y in range(40):
        img.putpixel((0, y), 0)  # 40 identical inked rows
    inked = [p for p in encode(img) if p.type == 0x85]
    assert len(inked) == 1
    # header is >H3BB: row, three per-third counts, repeat — then the row bytes
    row, c0, c1, c2, repeat = struct.unpack(">H3BB", inked[0].data[:6])
    assert (row, repeat) == (0, 40)
    assert (c0, c1, c2) == (1, 0, 0)  # the single lit pixel, in the first third
    assert len(inked[0].data) == 6 + 96 // 8


@needs_a_text_font
@pytest.mark.parametrize("frame", [True, False])
def test_the_logo_is_pure_black_and_white(frame):
    # Anti-aliased grey reaches niimprint's convert("1"), which dithers it into
    # noise at this size.
    assert set(mpwrd_logo(48, frame=frame).tobytes()) <= {0, 255}


@needs_a_text_font
def test_inverting_the_logo_swaps_ink_and_paper():
    normal = mpwrd_logo(40, frame=False)
    inverted = mpwrd_logo(40, invert=True, frame=False)
    assert normal.size == inverted.size
    assert bytes(255 - p for p in normal.tobytes()) == inverted.tobytes()


@needs_a_text_font
def test_the_framed_logo_is_taller_relative_to_its_width_than_the_bare_mark():
    # frame=True adds the border and the PWRD band below the Ms.
    framed, bare = mpwrd_logo(64), mpwrd_logo(64, frame=False)
    assert framed.height == bare.height == 64
    assert framed.width < bare.width


# --- D110 compact name tag at any die-cut length ---------------------------------


def node(short, long_):
    return {**SAMPLE_NODE, "user": {**SAMPLE_NODE["user"], "shortName": short, "longName": long_}}


NAME_CASES = [
    node(
        "WPG", "Wandering Packet Goblin"
    ),  # four characters: the big line, long name wraps on 30 mm
    node("🥧", "Meshtastic 9cc3"),  # emoji only: the long name becomes the big line
    node("KX9Q", "Ridge Top Solar"),  # no emoji: no flair
    node("BASE", "North Ridge Solar Router"),  # long name wraps on 30 mm
    node("🏔️", "Mount Rainier Summit Relay Node"),  # tall emoji, three-line long name
    node("🛰️", "Sat"),  # short long name: the biggest text
]


def test_label_length_sets_the_die_cut_length_in_dots():
    assert with_label_length(PROFILES["d110"], 30).die_len_px == PROFILES["d110"].die_len_px
    assert with_label_length(PROFILES["d110"], 40).die_len_px == 316


@needs_a_text_font
@pytest.mark.parametrize("mm", [30, 40, 50])
@pytest.mark.parametrize("who", NAME_CASES, ids=lambda n: n["user"]["shortName"])
def test_the_compact_tag_fills_any_length_and_encodes_cleanly(mm, who):
    profile = with_label_length(PROFILES["d110"], mm)
    layout = profile.die_layout
    img = layout.render(who, profile)
    assert img.size == (profile.die_len_px, profile.head_px)
    out = to_printer_orientation(img, layout, profile)
    inked = [p for p in encode(out) if p.type == 0x85]
    assert inked and not [p for p in inked if p.data[2:5] == b"\x00\x00\x00"]
    # The last tenth of the label has ink (the mark), so nothing is left blank.
    tail = img.crop((img.width * 9 // 10, 0, img.width, img.height))
    assert tail.getextrema()[0] < 128


@needs_a_text_font
@pytest.mark.parametrize("mm", [30, 40])
@pytest.mark.parametrize("who", NAME_CASES, ids=lambda n: n["user"]["shortName"])
def test_the_compact_tag_keeps_text_off_the_ends_and_edges(mm, who):
    profile = with_label_length(PROFILES["d110"], mm)
    img = profile.die_layout.render(who, profile)
    w, h = img.size
    # Ends: die-cut registration can land a few rows off.
    for x in [*range(COMPACT_END_PX), *range(w - COMPACT_END_PX, w)]:
        assert all(img.getpixel((x, y)) >= 128 for y in range(h)), f"ink at end column {x}"
    # Top and bottom edges of the 12 mm label, right of the QR: text only.
    text_x = h  # the QR column is never wider than the head is tall
    for y in [*range(COMPACT_EDGE_PX), *range(h - COMPACT_EDGE_PX, h)]:
        assert all(img.getpixel((x, y)) >= 128 for x in range(text_x, w)), f"ink at edge row {y}"


@needs_a_text_font
def test_a_long_name_wraps_at_a_space_into_two_lines_that_fit():
    d = ImageDraw.Draw(Image.new("L", (1, 1)))
    lines, size = wrap_two(d, "North Ridge Solar Router", 120, 14, 11)
    assert " ".join(lines) == "North Ridge Solar Router"
    assert all(mixed_len(d, line, size) <= 120 for line in lines)
    assert wrap_two(d, "Unbreakable", 20, 14, 11) is None  # nowhere to break


@needs_a_text_font
def test_the_band_is_pure_black_and_white_even_when_squeezed():
    img = Image.new("L", (140, 30), 255)
    band(img, ImageDraw.Draw(img), 0, 0, 140, 26, "HELLO MY NODE IS", 22)
    assert set(img.crop((0, 0, 140, 26)).tobytes()) <= {0, 255}
    # 4 dots of black stay either side of the words.
    for x in range(4):
        assert all(img.getpixel((x, y)) == 0 for y in range(26))


# --- Connect and channel labels ----------------------------------------------------


def subject(kind, url=None):
    if kind == "connect":
        return {**SAMPLE_NODE, "connect": parse_connect_url(url or SAMPLE_CONNECT_URL)}
    if kind == "channel":
        return parse_channel_url(SAMPLE_CHANNEL_URL)
    return SAMPLE_NODE


KIND_CASES = [
    (kind, printer, mm)
    for kind in LABEL_KINDS
    for printer, mm in (
        ("d110", 30),
        ("d110", 40),
        ("b1", 30),
        ("b1", 70),
        ("b1", 80),
        ("b1", "round"),
    )
]


def stock(printer, mm):
    if mm == "round":
        return with_round_labels(PROFILES[printer])
    return with_label_length(PROFILES[printer], mm)


@needs_a_text_font
@pytest.mark.parametrize("kind,printer,mm", KIND_CASES)
def test_every_label_fits_its_stock_and_encodes_cleanly(kind, printer, mm):
    profile = stock(printer, mm)
    layout = pick_layout(profile, 1, kind)
    out = to_printer_orientation(layout.render(subject(kind), profile), layout, profile)
    assert out.width == profile.head_px
    assert out.height <= profile.die_len_px
    inked = [p for p in encode(out) if p.type == 0x85]
    assert inked and not [p for p in inked if p.data[2:5] == b"\x00\x00\x00"]


@needs_a_text_font
@pytest.mark.parametrize("mm", [30, 40])
def test_the_connect_label_keeps_its_band_on_every_length(mm):
    # The band is what says scanning connects: unlike the name tag's, it stays on 30 mm.
    profile = with_label_length(PROFILES["d110"], mm)
    img = pick_layout(profile, 1, "connect").render(subject("connect"), profile)
    band_row = img.crop((img.width // 2, 4, img.width - 10, 20))
    assert band_row.getextrema()[0] < 128 and sum(band_row.tobytes()) < 128 * band_row.width * 16


@needs_a_text_font
def test_a_tcp_connect_label_renders_on_both_printers():
    url = connect_url("t192.168.1.20")
    for printer in ("d110", "b1"):
        profile = PROFILES[printer]
        layout = pick_layout(profile, 1, "connect")
        assert layout.render(subject("connect", url), profile).mode == "L"


@needs_a_text_font
@pytest.mark.parametrize("kind", LABEL_KINDS)
def test_taller_b1_stock_keeps_the_card_text_column(kind):
    # A longer --label-length on the B1 adds blank feed; it must not grow the QR over the names.
    short, tall = (with_label_length(PROFILES["b1"], mm) for mm in (30, 50))
    a = pick_layout(short, 1, kind).render(subject(kind), short)
    b = pick_layout(tall, 1, kind).render(subject(kind), tall)
    column = (0, 0, a.width // 2, a.height)
    assert a.crop(column).tobytes() == b.crop(column).tobytes()


@needs_a_text_font
def test_the_b1_card_qr_gets_four_dots_per_module():
    # 188 dots under the one-line band; a keyed contact is 37-41 modules.
    profile = PROFILES["b1"]
    img = pick_layout(profile, 1).render(SAMPLE_NODE, profile)
    assert img.size == (384, 236)
    qr = img.crop((img.width - 16 - 188, 44, img.width - 16, 44 + 188))
    ink = qr.point(lambda v: 255 if v < 128 else 0).getbbox()
    assert ink and ink[2] - ink[0] >= 37 * 4


@needs_a_text_font
def test_the_80_mm_card_is_the_30_mm_card_scaled_to_the_head():
    # Every measure grows by 384/236: the 40-dot band is 65, the 16-dot margin 26, and
    # the 188-dot QR square 305, where a keyed contact gets 6 dots per module.
    profile = with_label_length(PROFILES["b1"], 80)
    layout = pick_layout(profile, 1)
    img = layout.render(SAMPLE_NODE, profile)
    assert (img.size, layout.rotate_cw) == ((636, 384), 90)
    assert [img.getpixel((3, y)) < 128 for y in (0, 64, 65)] == [True, True, False]
    qr = img.crop((636 - 26 - 305, 65 + 7, 636 - 26, 65 + 7 + 305))
    ink = qr.point(lambda v: 255 if v < 128 else 0).getbbox()
    assert ink and ink[2] - ink[0] >= 37 * 6


@needs_a_text_font
@pytest.mark.parametrize("kind", LABEL_KINDS)
def test_the_50x70_badge_is_a_landscape_name_tag(kind):
    # Read along the feed like a stick-on name tag: 556 x 384. The black band across the top
    # and the strip along the bottom are rounded and inset 2 mm from the die-cut ends and
    # 1 mm across, so no ink reaches the label's edges, even for a long name that has to
    # shrink.
    profile = with_label_length(PROFILES["b1"], 70)
    layout = pick_layout(profile, 1, kind)
    node = subject(kind)
    if kind != "channel":
        node = {**node, "user": {**node["user"], "longName": "W" * 39}}
    img = layout.render(node, profile)
    assert (img.size, layout.rotate_cw) == ((556, 384), 90)
    ink = img.point(lambda v: 255 if v < 128 else 0)
    left, top, right, bottom = ink.getbbox()
    assert left >= 16 and top >= 8 and right <= 556 - 16 and bottom <= 384 - 8
    # The band and strip are black inside, and their rounded corners leave the corner white.
    assert img.getpixel((20, 50)) < 128 and img.getpixel((500, 88)) < 128
    assert img.getpixel((20, 357)) < 128 and img.getpixel((16, 8)) >= 128
    body = img.crop((0, 92, 556, 338)).point(lambda v: 255 if v < 128 else 0)
    left, _, right, _ = body.getbbox()
    assert left >= 16 and right <= 556 - 16


@needs_a_text_font
def test_the_50x70_badge_qr_gets_four_dots_per_module():
    # Under the band and the long name, the QR gets 188 dots: a keyed contact gets 4 dots
    # per module, as on the 30 mm card.
    profile = with_label_length(PROFILES["b1"], 70)
    img = pick_layout(profile, 1).render(SAMPLE_NODE, profile)
    qr = img.crop((556 - 16 - 188, 146, 556 - 16, 334)).point(lambda v: 255 if v < 128 else 0)
    left, _, right, _ = qr.getbbox()
    assert right - left >= 37 * 4


@needs_a_text_font
@pytest.mark.parametrize("kind", LABEL_KINDS)
def test_a_round_label_prints_nothing_outside_its_circle(kind):
    # The die cut is a 400-dot circle centred on the 384x396 canvas, and ink keeps
    # 10 dots inside it; a long name and the cap's corners must not reach the liner.
    profile = stock("b1", "round")
    node = subject(kind)
    if kind != "channel":
        node = {**node, "user": {**node["user"], "longName": "W" * 39}}
    img = pick_layout(profile, 1, kind).render(node, profile)
    assert img.size == (384, 396)
    ink = img.point(lambda v: 255 if v < 128 else 0)
    outside = Image.new("L", img.size, 255)
    ImageDraw.Draw(outside).ellipse([192 - 191, 198 - 191, 192 + 191, 198 + 191], fill=0)
    assert Image.composite(ink, Image.new("L", img.size, 0), outside).getbbox() is None
    # The cap is black inside the circle, right up to its edge.
    assert img.getpixel((192, 12)) < 128 and img.getpixel((60, 88)) < 128
    # The mark's Ms are white in the cap, 28 dots tall and centred over its words.
    mark = img.crop((192 - 27, 18, 192 + 27, 46)).point(lambda v: 255 if v >= 128 else 0)
    assert mark.getbbox() == (0, 0, 54, 28)
    above = img.crop((192 - 27, 14, 192 + 27, 18))
    assert above.getextrema()[1] < 128


@needs_a_text_font
def test_the_round_label_qr_gets_four_dots_per_module():
    profile = stock("b1", "round")
    img = pick_layout(profile, 1).render(SAMPLE_NODE, profile)
    qr = img.crop((98, 142, 98 + 188, 142 + 188))
    ink = qr.point(lambda v: 255 if v < 128 else 0).getbbox()
    assert ink and ink[2] - ink[0] >= 37 * 4


@needs_a_text_font
@pytest.mark.parametrize("kind", ["name-tag", "connect"])
def test_a_b1_card_on_short_stock_keeps_its_qr_on_the_label(kind):
    # 25 mm stock is 196 rows: the QR square shrinks to the 148 left under the band
    # rather than running off the bottom.
    profile = with_label_length(PROFILES["b1"], 25)
    img = pick_layout(profile, 1, kind).render(subject(kind), profile)
    side = 196 - 40 - 2 * 4
    assert img.height == 196
    qr = img.crop((384 - 16 - side, 44, 384 - 16, 44 + side))
    ink = qr.point(lambda v: 255 if v < 128 else 0).getbbox()
    assert ink and ink[3] <= side - 1 and ink[1] >= 1
