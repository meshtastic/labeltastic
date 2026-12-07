# SPDX-FileCopyrightText: Meshtastic contributors
# SPDX-License-Identifier: GPL-3.0-only
"""What the connect and channel labels say, worked out from the links they carry.

A connect label carries the meshtastic/design#177 link,
meshtastic://meshtastic/connections?address=<x BLE | t TCP>&pin=<PIN>, and says in
words how scanning connects. A channel label carries a meshtastic.org/e/# channel
set and says which channel it is and what scanning does to the scanner's channels.
"""

import base64
import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlencode, urlsplit

from meshtastic.protobuf import apponly_pb2, channel_pb2, config_pb2

BLE_RE = re.compile(r"^[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}$")
DEFAULT_TCP_PORT = 4403
DEFAULT_PSK = b"\x01"  # firmware's shorthand for the well-known default key
NETWORK_NAMES = {"bluetooth": "Bluetooth", "wifi": "Wi-Fi", "ethernet": "Ethernet"}


def is_pin(value):
    """Six digits from 100000 to 999999. Firmware stores the PIN as a number, so a
    leading zero could never match the radio's (design#177 requirement 3)."""
    return len(value) == 6 and value.isdigit() and value[0] != "0"


@dataclass(frozen=True)
class ConnectLabel:
    url: str
    network: str  # a NETWORK_NAMES key
    host: str = ""  # TCP only, with the port when it isn't the default
    has_pin: bool = False

    @property
    def network_name(self):
        return NETWORK_NAMES[self.network]

    def short_line(self):
        return f"{self.network_name} · PIN" if self.has_pin else self.network_name

    def card_lines(self):
        """The B1 card's bottom line, longest first: the renderer prints the first that
        fits. With the PIN in the code it says so, since anyone who scans can pair."""
        if self.has_pin:
            return [f"{self.network_name} · PIN included", self.short_line()]
        connects = f"Connects over {self.network_name}"
        if self.host:
            return [f"{self.network_name} · {self.host}", connects, self.network_name]
        return [connects, self.network_name]

    def compact_lines(self, node_id):
        """The D110's bottom row, where the name tag has the node ID: the ID and how it
        connects, then just how it connects when both don't fit beside the mark."""
        return [f"{node_id} · {self.short_line()}", self.short_line()]


def connect_url(address, pin=None, base="meshtastic://meshtastic"):
    """The link for an address in design#177 form: `x` + BLE address or `t` + host[:port].
    The PIN only goes on a BLE address."""
    query = {"address": address}
    if pin and address.startswith("x"):
        query["pin"] = pin
    return f"{base.rstrip('/')}/connections?{urlencode(query, safe=':')}"


def without_pin(url):
    """The same connect link with its PIN taken out."""
    parts = urlsplit(url)
    query = [(k, v) for k, vs in parse_qs(parts.query).items() for v in vs if k != "pin"]
    return parts._replace(query=urlencode(query, safe=":")).geturl()


def parse_connect_url(url, network="wifi"):
    """A ConnectLabel for a connect link. `network` says whether a TCP node is on
    "wifi" or "ethernet": the link can't tell. Raises ValueError for anything that
    isn't a connect link a scan could act on."""
    parts = urlsplit(url)
    if not parts.path.endswith("/connections"):
        raise ValueError(f"not a connect link: {url}")
    query = parse_qs(parts.query)
    address = query.get("address", [""])[0]
    pin = query.get("pin", [""])[0]
    if address.startswith("x") and BLE_RE.match(address[1:]):
        return ConnectLabel(url, "bluetooth", has_pin=is_pin(pin))
    if address.startswith("t") and len(address) > 1:
        host = address[1:]
        if host.endswith(f":{DEFAULT_TCP_PORT}"):
            host = host[: -len(f":{DEFAULT_TCP_PORT}")]
        if network not in ("wifi", "ethernet"):
            raise ValueError(f"a TCP node is on wifi or ethernet, not {network}")
        return ConnectLabel(url, network, host=host)
    raise ValueError(f"connect link has no BLE or TCP address: {url}")


def preset_name(preset):
    """LONG_FAST -> LongFast, as the apps write a preset."""
    name = config_pb2.Config.LoRaConfig.ModemPreset.Name(preset)
    return "".join(word.capitalize() for word in name.split("_"))


@dataclass(frozen=True)
class ChannelLabel:
    url: str
    title: str  # the first channel's name, or the preset's for the default channel
    radio: str  # region and preset, e.g. "US · LongFast"
    count: int
    replaces: bool

    @property
    def action(self):
        if self.replaces:
            return "Replaces channels"
        return "Adds 1 channel" if self.count == 1 else f"Adds {self.count} channels"


def parse_channel_url(url):
    """A ChannelLabel for a meshtastic.org/e/# link. `?add=true` before the # means
    scanning adds the channels; without it, they replace the scanner's."""
    parts = urlsplit(url)
    fragment = parts.fragment
    if not fragment:
        raise ValueError(f"not a channel link: {url}")
    channels = apponly_pb2.ChannelSet()
    channels.ParseFromString(base64.urlsafe_b64decode(fragment + "=" * (-len(fragment) % 4)))
    lora = channels.lora_config
    preset = preset_name(lora.modem_preset)
    region = config_pb2.Config.LoRaConfig.RegionCode.Name(lora.region)
    first = channels.settings[0].name if channels.settings else ""
    # The preset's default channel is named after it, so say what it is instead of
    # repeating the name. Unnamed with any other key is a private channel, not it.
    default = bool(channels.settings) and not first and channels.settings[0].psk == DEFAULT_PSK
    if default:
        detail = "Default channel"
    elif first and lora.use_preset:
        detail = preset
    else:
        detail = ""
    radio = " · ".join(p for p in (region if region != "UNSET" else "", detail) if p)
    return ChannelLabel(
        url=url,
        title=first or preset or "Meshtastic",
        radio=radio,
        count=len(channels.settings),
        replaces=parse_qs(parts.query).get("add", [""])[0] != "true",
    )


def channel_url(channels, add=False):
    """The meshtastic.org/e/# link for a ChannelSet."""
    b64 = base64.urlsafe_b64encode(channels.SerializeToString()).decode().rstrip("=")
    return f"https://meshtastic.org/e/{'?add=true' if add else ''}#{b64}"


def _sample_channels():
    channels = apponly_pb2.ChannelSet()
    channels.settings.append(channel_pb2.ChannelSettings(psk=b"\x01"))
    channels.lora_config.use_preset = True
    channels.lora_config.modem_preset = config_pb2.Config.LoRaConfig.ModemPreset.LONG_FAST
    channels.lora_config.region = config_pb2.Config.LoRaConfig.RegionCode.US
    return channels


# --sample with --label connect or channel: a BLE node with a fixed PIN, and the
# default LongFast channel replacing the scanner's.
SAMPLE_CONNECT_URL = connect_url("xAA:BB:CC:DD:EE:FF", "482915")
SAMPLE_CHANNEL_URL = channel_url(_sample_channels())
