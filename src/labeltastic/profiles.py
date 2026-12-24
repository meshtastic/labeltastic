# SPDX-FileCopyrightText: Meshtastic contributors
# SPDX-License-Identifier: GPL-3.0-only
"""Printer profiles: what head a model has, what stock it runs, which layout
that selects, and how the authored label is turned to face the head."""

from collections import namedtuple
from dataclasses import dataclass, replace

from PIL import Image

from .render import (
    CARD_LONG_LEN_PX,
    GAMEBOY_LEN_PX,
    ROUND_MM,
    render_banner,
    render_card,
    render_channel_card,
    render_channel_compact,
    render_channel_gameboy,
    render_channel_round,
    render_compact,
    render_connect_card,
    render_connect_compact,
    render_connect_gameboy,
    render_connect_round,
    render_gameboy,
    render_round,
)

DOTS_PER_MM = 8  # 203 dpi heads, near enough (7.992 dots/mm)

# render_* in render.py, table below: the profiles name the renderers.
Layout = namedtuple("Layout", "render rotate_cw desc")


@dataclass(frozen=True)
class Profile:
    """A printer and the label stock it runs.

    head_px is the head's dot count verbatim. die_len_px is round(mm * 8) less a
    few dots of registration slack, so the raster never overruns the die-cut gap
    (30 mm -> 236, not 240).

    Note the label descriptions name axes in opposite orders, because that is how
    the stock is sold: the D110's "30x15" is feed x across, the B1's "50x30" is
    across x feed.
    """

    name: str
    head_px: int  # dots across the head
    die_len_px: int  # feed rows for one die-cut label
    die_layout: Layout  # label types 1 (gap) and 2 (black mark)
    roll_layout: Layout  # label type 3 (continuous)
    default_label_type: int  # used when the roll has no readable RFID tag
    max_density: int
    min_protocol: int  # force the v3+ print path even if the printer lies
    desc: str
    round_die: bool = False  # the die-cut labels are circles (--round)
    protocol: str = "niimbot"  # or a printing.DRIVERS key

    def __post_init__(self):
        # _encode_image_counted splits the black-pixel counts over thirds of the
        # head and silently ships zeros unless ceil(width/8) divides by 3; widths
        # off a byte boundary additionally shift every row (its to_bytes right-
        # aligns). Both are blank or garbled prints with no error, so refuse the
        # geometry here rather than debug it on the label roll.
        if self.protocol == "niimbot" and self.head_px % 24:
            raise ValueError(f"{self.name}: head_px must be a multiple of 24, got {self.head_px}")


PROFILES = {
    "d110": Profile(
        name="d110",
        head_px=96,
        die_len_px=236,
        die_layout=Layout(render_compact, 90, "compact name tag"),
        roll_layout=Layout(render_banner, 90, "banner"),
        default_label_type=3,  # no tag — assume the endless roll they planned on
        max_density=3,  # upstream caps d11/d110/b18 here
        min_protocol=0,
        desc="12 mm head, die-cut (30 mm unless --label-length) or continuous roll",
    ),
    "b1": Profile(
        name="b1",
        head_px=384,
        die_len_px=236,
        # 50x30 stock is 50 mm across the roll and 30 mm along the feed, so the
        # card is laid out across the head. Continuous rolls print the same
        # fixed-length page: a banner scaled 4x would be 30 cm per badge.
        die_layout=Layout(render_card, 0, "card 50x30"),
        roll_layout=Layout(render_card, 0, "card 50x30"),
        default_label_type=1,  # 50x30 is die-cut; type 3 would drift every label
        max_density=5,
        min_protocol=3,
        desc="48 mm head, 50 mm wide die-cut labels: 30 mm, 80 mm or 50 mm round",
    ),
    "ctp500": Profile(
        name="ctp500",
        head_px=384,
        die_len_px=236,
        # Same head as the B1, so the same cards. No known command finds a label gap:
        # every roll is treated as continuous and the badge is torn off.
        die_layout=Layout(render_card, 0, "card 48x30"),
        roll_layout=Layout(render_card, 0, "card 48x30"),
        default_label_type=3,
        max_density=5,
        min_protocol=0,
        desc="48 mm head, Bluetooth only, continuous paper or sticker roll",
        protocol="escpos",
    ),
    "gameboy": Profile(
        name="gameboy",
        head_px=160,
        die_len_px=GAMEBOY_LEN_PX,
        die_layout=Layout(render_gameboy, 0, "Game Boy badge"),
        roll_layout=Layout(render_gameboy, 0, "Game Boy badge"),
        default_label_type=3,
        max_density=5,
        min_protocol=0,
        desc="Game Boy Printer behind an Arduino on USB, 38 mm roll",
        protocol="gameboy",
    ),
}


# Rows held back from a die-cut label's length so the raster never overruns the gap.
DIE_SLACK_PX = 4


def with_label_length(profile, mm):
    """The profile for die-cut labels `mm` long along the feed (the 30 in the D110's
    "30x15"), instead of the stock it assumes."""
    return replace(profile, die_len_px=round(mm * DOTS_PER_MM) - DIE_SLACK_PX)


def with_round_labels(profile):
    """The profile for 50 mm round die-cut labels, which only the B1 runs."""
    if profile.name != "b1":
        raise ValueError(f"round labels are 50 mm stock, which the {profile.name} does not take")
    return replace(with_label_length(profile, ROUND_MM), round_die=True)


def roll_label_type(client, args, profile):
    """Ask the roll's RFID tag what's loaded: 1=die-cut gaps, 2=black mark,
    3=continuous. Falls back to the command-line flags, then the profile's
    default, when unreadable (third-party rolls have no tag)."""
    if args.die_cut:
        return 1
    try:
        rfid = client.get_rfid()
    except Exception as e:
        # bare pass here used to hide a get_rfid() parse error as a wrong default
        print(f"  RFID read failed ({e}) — assuming label type {profile.default_label_type}")
        rfid = None
    if rfid and rfid.get("type") in (1, 2, 3):
        return rfid["type"]
    return profile.default_label_type


# What --label can print. The name tag is the profile's own; the others are laid out
# like it, per printer family. They have no banner: on a D110 roll they print the
# compact layout at the die-cut length.
LABEL_KINDS = ("name-tag", "connect", "channel")
KIND_LAYOUTS = {
    ("connect", "d110"): Layout(render_connect_compact, 90, "compact connect label"),
    ("connect", "b1"): Layout(render_connect_card, 0, "connect card 50x30"),
    ("channel", "d110"): Layout(render_channel_compact, 90, "compact channel label"),
    ("channel", "b1"): Layout(render_channel_card, 0, "channel card 50x30"),
    ("connect", "ctp500"): Layout(render_connect_card, 0, "connect card 48x30"),
    ("channel", "ctp500"): Layout(render_channel_card, 0, "channel card 48x30"),
    ("connect", "gameboy"): Layout(render_connect_gameboy, 0, "Game Boy connect badge"),
    ("channel", "gameboy"): Layout(render_channel_gameboy, 0, "Game Boy channel badge"),
}


# The B1's other die-cut stock. A card from 80 mm up reads along the feed, so it
# turns onto the head like the D110's layouts; a round label reads across it.
B1_LONG_LAYOUTS = {
    "name-tag": Layout(render_card, 90, "card 50x80"),
    "connect": Layout(render_connect_card, 90, "connect card 50x80"),
    "channel": Layout(render_channel_card, 90, "channel card 50x80"),
}
B1_ROUND_LAYOUTS = {
    "name-tag": Layout(render_round, 0, "round name tag"),
    "connect": Layout(render_connect_round, 0, "round connect label"),
    "channel": Layout(render_channel_round, 0, "round channel label"),
}


def pick_layout(profile, label_type, kind="name-tag"):
    if profile.name == "ctp500" and profile.die_len_px >= CARD_LONG_LEN_PX:
        return B1_LONG_LAYOUTS[kind]
    if profile.name == "b1" and profile.round_die:
        return B1_ROUND_LAYOUTS[kind]
    if profile.name == "b1" and profile.die_len_px >= CARD_LONG_LEN_PX:
        return B1_LONG_LAYOUTS[kind]
    if kind != "name-tag":
        return KIND_LAYOUTS[(kind, profile.name)]
    return profile.die_layout if label_type in (1, 2) else profile.roll_layout


# PIL names rotations counter-clockwise; every angle here is clockwise.
CW_TRANSPOSE = {
    90: Image.Transpose.ROTATE_270,
    180: Image.Transpose.ROTATE_180,
    270: Image.Transpose.ROTATE_90,
}


def to_printer_orientation(img, layout, profile, flip=False):
    """Turn an authored label into what the head prints: width = dots across the
    head, height = feed rows (see set_dimension's arg order in niimprint)."""
    cw = (layout.rotate_cw + (180 if flip else 0)) % 360
    if cw:
        img = img.transpose(CW_TRANSPOSE[cw])
    if img.width > profile.head_px:
        raise ValueError(
            f"LAYOUT BUG: {layout.desc} is {img.width} dots across but the "
            f"{profile.name} head is only {profile.head_px} — not a printer fault"
        )
    if img.width < profile.head_px:  # centre it rather than hug one edge
        canvas = Image.new("L", (profile.head_px, img.height), 255)
        canvas.paste(img, ((profile.head_px - img.width) // 2, 0))
        img = canvas
    return img
