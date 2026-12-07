# SPDX-FileCopyrightText: Meshtastic contributors
# SPDX-License-Identifier: GPL-3.0-only
"""The connect and channel links, and what their labels say."""

import pytest
from meshtastic.protobuf import apponly_pb2, channel_pb2, config_pb2

from labeltastic.contact import QRTooDense, url_qr_image
from labeltastic.links import (
    SAMPLE_CHANNEL_URL,
    channel_url,
    connect_url,
    is_pin,
    parse_channel_url,
    parse_connect_url,
    without_pin,
)


def test_a_pin_is_six_digits_without_a_leading_zero():
    assert is_pin("100000") and is_pin("999999")
    assert not is_pin("012345") and not is_pin("12345") and not is_pin("12345a")


def test_a_ble_link_with_a_pin_says_so():
    link = parse_connect_url(connect_url("xAA:BB:CC:DD:EE:FF", "482915"))
    assert link.network == "bluetooth" and link.has_pin
    assert link.card_lines()[0] == "Bluetooth · PIN included"
    assert link.compact_lines("!deadbeef") == ["!deadbeef · Bluetooth · PIN", "Bluetooth · PIN"]


def test_a_pin_never_goes_on_a_tcp_link_and_the_default_port_is_dropped():
    url = connect_url("t192.168.1.20:4403", "482915")
    assert "pin=" not in url
    link = parse_connect_url(url, "ethernet")
    assert (link.network, link.host, link.has_pin) == ("ethernet", "192.168.1.20", False)
    assert link.card_lines() == ["Ethernet · 192.168.1.20", "Connects over Ethernet", "Ethernet"]
    assert parse_connect_url(connect_url("t10.0.0.5:4404")).host == "10.0.0.5:4404"


def test_without_pin_leaves_the_address():
    url = without_pin(connect_url("xAA:BB:CC:DD:EE:FF", "482915"))
    link = parse_connect_url(url)
    assert not link.has_pin
    assert link.card_lines() == ["Connects over Bluetooth", "Bluetooth"]


@pytest.mark.parametrize(
    "url",
    [
        "meshtastic://meshtastic/connections?address=sCOM3",
        "meshtastic://meshtastic/connections?address=xAA:BB",
        "https://meshtastic.org/v/#abc",
    ],
)
def test_a_link_a_scan_could_not_act_on_is_refused(url):
    with pytest.raises(ValueError):
        parse_connect_url(url)


def test_the_default_channel_is_named_after_its_preset():
    channel = parse_channel_url(SAMPLE_CHANNEL_URL)
    assert (channel.title, channel.radio) == ("LongFast", "US · Default channel")
    assert channel.replaces and channel.action == "Replaces channels"


def test_an_unnamed_channel_with_a_private_key_is_not_called_the_default():
    channels = apponly_pb2.ChannelSet()
    channels.settings.append(channel_pb2.ChannelSettings(psk=bytes(range(16))))
    channels.lora_config.use_preset = True
    channels.lora_config.region = config_pb2.Config.LoRaConfig.RegionCode.US
    channel = parse_channel_url(channel_url(channels))
    assert channel.radio == "US"


def test_named_channels_added_rather_than_replaced():
    channels = apponly_pb2.ChannelSet()
    for name in ("Hikers", "Base"):
        channels.settings.append(channel_pb2.ChannelSettings(name=name, psk=bytes(16)))
    channels.lora_config.use_preset = True
    channel = parse_channel_url(channel_url(channels, add=True))
    assert channel.title == "Hikers" and not channel.replaces
    assert channel.action == "Adds 2 channels"


def test_a_channel_set_too_dense_for_the_floor_is_refused_not_shrunk():
    channels = apponly_pb2.ChannelSet()
    for i in range(8):
        channels.settings.append(channel_pb2.ChannelSettings(name=f"Ch{i}", psk=bytes(range(32))))
    with pytest.raises(QRTooDense):
        url_qr_image(channel_url(channels), 96)
