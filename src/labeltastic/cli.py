# SPDX-FileCopyrightText: Meshtastic contributors
# SPDX-License-Identifier: GPL-3.0-only
"""Meshtastic contact-QR nametag printer for Niimbot label printers.

DM the kiosk node the word "print" (or "badge"/"tag") and it prints a
nametag for the sender: a black HELLO-MY-NODE-IS header, their short/long
name (emoji included, via monochrome Noto Emoji), node ID, the Meshtastic
M-PWRD mark, and a Meshtastic shared-contact QR (https://meshtastic.org/v/#...)
that anyone can scan in the Meshtastic app (>= 2.6) to add them as a contact —
public key included, so the contact imports as PKC-verifiable.

Two printers, picked with --printer (see PROFILES):
  d110  12 mm head. Dynamic-length banner on a continuous roll, or --die-cut
        for gap-sensed 30x15 mm labels (compact layout).
  b1    48 mm head. Landscape card on 50x30 mm labels.

A third speaks ESC/POS over Bluetooth instead:
  ctp500  Core Innovations CTP-500, 48 mm head. The B1's card on a continuous
        roll: --printer ctp500 --printer-port <its Bluetooth address>

And a Game Boy Printer, through an Arduino on USB:
  gameboy  --printer gameboy --printer-port <the Arduino's serial port>

Usage on the Pi:
  labeltastic --printer-port /dev/ttyACM1          # radio on auto serial
  labeltastic --tcp localhost --printer-port ...   # meshtasticd
  labeltastic --printer b1 --die-cut --printer-port /dev/ttyACM1
  labeltastic --test --printer-port /dev/ttyACM1   # print own badge, no mesh trigger
  labeltastic --test --dry-run --sample            # render only, no radio needed
"""

import argparse
import sys
import time

from .contact import SAMPLE_NODE
from .fonts import HAS_EMOJI
from .kiosk import Kiosk
from .links import (
    SAMPLE_CHANNEL_URL,
    SAMPLE_CONNECT_URL,
    connect_url,
    is_pin,
    parse_channel_url,
    parse_connect_url,
    without_pin,
)
from .ports import resolve_ports
from .printing import print_label, probe_printer
from .profiles import LABEL_KINDS, PROFILES, with_label_length, with_round_labels


def radio_connect_url(interface, args):
    """The connected radio's connect link: its BLE address (firmware#12281) and fixed
    PIN when it pairs with one, or the --tcp host. None when neither is known."""
    from meshtastic.protobuf import config_pb2

    from .provision import ble_address_from_metadata

    if args.tcp:
        return connect_url(f"t{args.tcp}")
    bluetooth = interface.localNode.localConfig.bluetooth
    if not bluetooth.enabled:
        sys.exit("Bluetooth is off on this radio; pass --tcp or --connect-url")
    address = ble_address_from_metadata(getattr(interface, "metadata", None))
    if not address:
        return None
    fixed = bluetooth.mode == config_pb2.Config.BluetoothConfig.PairingMode.FIXED_PIN
    pin = str(bluetooth.fixed_pin) if fixed and is_pin(str(bluetooth.fixed_pin)) else None
    return connect_url(f"x{address}", pin)


def label_subject(node, args, interface=None):
    """What --label prints: the node itself for a name tag, the node with its connect
    link for a connect label, or the channel set for a channel label. Without a
    radio (--sample) the links are canned ones."""
    if args.label == "connect":
        url = args.connect_url or (
            radio_connect_url(interface, args) if interface else SAMPLE_CONNECT_URL
        )
        if not url:
            sys.exit("this radio reports no BLE address (needs firmware#12281); pass --connect-url")
        if args.no_pin:
            url = without_pin(url)
        return {**node, "connect": parse_connect_url(url, args.network)}
    if args.label == "channel":
        url = args.channel_url or (
            interface.localNode.getURL() if interface else SAMPLE_CHANNEL_URL
        )
        return parse_channel_url(url)
    return node


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--serial", default=None, help="radio serial port (default: auto-detect)")
    p.add_argument(
        "--tcp", default=None, help="meshtasticd host instead of serial (e.g. localhost)"
    )
    p.add_argument(
        "--conn",
        choices=["usb", "bluetooth"],
        default=None,
        help="printer connection (default: usb, or bluetooth on the ctp500)",
    )
    p.add_argument(
        "--printer",
        choices=sorted(PROFILES),
        default="d110",
        help="printer model and label stock: "
        + "; ".join(f"{k} = {v.desc}" for k, v in sorted(PROFILES.items())),
    )
    p.add_argument(
        "--printer-port",
        dest="printer_addr",
        default=None,
        help="printer serial port (SET THIS — auto-detect may grab the radio!) or BT MAC",
    )
    p.add_argument(
        "--die-cut",
        action="store_true",
        help="gap-sensed die-cut labels instead of a continuous roll",
    )
    p.add_argument(
        "--label-length",
        type=float,
        default=None,
        metavar="MM",
        help="die-cut label length along the feed, in mm (default: the printer's stock, "
        "30 mm on the D110); the compact layout stretches to fit, and the B1 prints a "
        "larger card from 80 mm up",
    )
    p.add_argument(
        "--round",
        action="store_true",
        help="50 mm round die-cut labels on the B1",
    )
    p.add_argument("--flip", action="store_true", help="rotate 180 if labels come out upside down")
    p.add_argument(
        "--rotate", type=int, choices=[90, 270], default=None, help=argparse.SUPPRESS
    )  # deprecated spelling of --flip
    p.add_argument(
        "--density",
        type=int,
        choices=range(1, 6),
        default=3,
        metavar="1-5",
        help="print density, clamped to the model's max",
    )
    p.add_argument(
        "--label",
        choices=LABEL_KINDS,
        default="name-tag",
        help="with --test or --sample: a name tag, a connect label (scan to connect to "
        "the radio) or a channel label (scan to join its channels)",
    )
    p.add_argument(
        "--connect-url",
        default=None,
        help="connect link for --label connect (default: the radio's BLE address and "
        "fixed PIN, or the --tcp host)",
    )
    p.add_argument(
        "--no-pin",
        action="store_true",
        help="leave the PIN out of a connect label: anyone who scans one with it can pair",
    )
    p.add_argument(
        "--network",
        choices=["wifi", "ethernet"],
        default="wifi",
        help="what a TCP connect label says the radio is on",
    )
    p.add_argument(
        "--channel-url",
        default=None,
        help="channel link for --label channel (default: the radio's channels)",
    )
    p.add_argument("--cooldown", type=int, default=600, help="per-node cooldown, seconds")
    p.add_argument("--test", action="store_true", help="print a badge for this node and exit")
    p.add_argument(
        "--sample", action="store_true", help="print/render a canned node — needs no radio"
    )
    p.add_argument("--dry-run", action="store_true", help="write PNG instead of printing")
    p.add_argument("--out", default="/tmp/badge-test.png", help="--dry-run PNG path")
    p.add_argument("--debug", action="store_true", help="hex-dump printer packets")
    args = p.parse_args()

    if args.label != "name-tag" and not (args.test or args.sample):
        p.error("--label connect and --label channel print once, with --test or --sample")
    if args.rotate == 270:  # --rotate 90 was the default, 270 meant "upside down"
        args.flip = True
    profile = PROFILES[args.printer]
    if args.round and (args.printer != "b1" or args.label_length):
        p.error("--round is the B1's 50 mm round stock, and sets its own length")
    if args.round:
        profile = with_round_labels(profile)
    if args.label_length:
        profile = with_label_length(profile, args.label_length)
    if profile.protocol == "escpos":
        if args.conn == "usb":
            p.error(f"the {profile.name} prints over Bluetooth only")
        if args.die_cut:
            p.error(f"the {profile.name} cannot find label gaps; it prints on continuous rolls")
        if not args.dry_run and not args.printer_addr:
            p.error(f"--printer {profile.name} needs --printer-port <its Bluetooth address>")
        args.conn = "bluetooth"
    if profile.protocol == "gameboy":
        if args.conn == "bluetooth":
            p.error("the Game Boy Printer is reached through an Arduino on USB")
        if args.die_cut or args.label_length:
            p.error("the Game Boy badge has one length, on a continuous roll")
        if not args.dry_run and not args.printer_addr:
            p.error("--printer gameboy needs --printer-port <the Arduino's serial port>")
    args.conn = args.conn or "usb"
    if args.density > profile.max_density:
        print(
            f"note: {profile.name} maxes out at density {profile.max_density}, "
            f"clamping {args.density}"
        )

    if args.debug:
        import logging

        logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
        logging.getLogger("niimprint").setLevel(logging.DEBUG)

    if not HAS_EMOJI:
        print("note: NotoEmoji-Regular.ttf not found — emoji will be stripped from labels")

    if args.sample:
        # layout/protocol check with no mesh in the room: skip the radio entirely
        if not args.dry_run:
            resolve_ports(args, need_radio=False)
        sys.exit(0 if print_label(label_subject(SAMPLE_NODE, args), args, profile) else 1)

    resolve_ports(args)

    if args.tcp:
        from meshtastic.tcp_interface import TCPInterface

        interface = TCPInterface(hostname=args.tcp)
    else:
        from meshtastic.serial_interface import SerialInterface

        interface = SerialInterface(devPath=args.serial)

    my_num = interface.myInfo.my_node_num
    me = interface.nodesByNum.get(my_num, {"num": my_num})
    print(f"connected as {me.get('user', {}).get('longName', '?')} ({my_num:#x})")

    if args.test:
        ok = print_label(label_subject(me, args, interface), args, profile)
        sys.exit(0 if ok else 1)

    if not args.dry_run:
        err = probe_printer(args)
        print(f"printer check: {err or 'OK, responding to heartbeat'}")

    Kiosk(interface, args, profile)
    print('kiosk up — DM me "print" for a nametag')
    while True:
        time.sleep(60)
