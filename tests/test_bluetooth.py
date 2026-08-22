from __future__ import annotations

from unittest import mock

from speakersync import bluetooth

# Shape taken from `busctl tree org.bluez --list` on a Latitude 5490 running
# Ubuntu 24.04. Three root paths sit above the adapter, most dev_ entries are
# transient BLE scan results rather than paired devices, and the connected
# speaker carries A2DP endpoint and transport children.
BUSCTL_TREE = """/
/org
/org/bluez
/org/bluez/hci0
/org/bluez/hci0/dev_28_52_E0_30_FA_02
/org/bluez/hci0/dev_27_E4_70_FE_5B_11
/org/bluez/hci0/dev_33_11_4C_AA_F1_F4
/org/bluez/hci0/dev_4A_10_03_9A_56_F7
/org/bluez/hci0/dev_AC_12_2F_00_11_22
/org/bluez/hci0/dev_00_1B_66_AA_BB_CC
/org/bluez/hci0/dev_55_A1_73_84_EE_6F
/org/bluez/hci0/dev_55_A1_73_84_EE_6F/sep1
/org/bluez/hci0/dev_55_A1_73_84_EE_6F/sep1/fd0
/org/bluez/hci0/dev_55_A1_73_84_EE_6F/sep2
/org/bluez/hci1
/org/bluez/hci1/dev_11_22_33_44_55_66
"""

# Two Bluetooth devices connected at once. PipeWire renegotiated the BTK10 from
# plain sbc to sbc_xq when the second device joined, so this is the shape a
# contended adapter actually reports.
PACTL_SINKS = """Sink #536870913
\tState: RUNNING
\tName: bluez_output.55_A1_73_84_EE_6F.1
\tDescription: BTK10
\tProperties:
\t\tdevice.api = "bluez5"
\t\tapi.bluez5.codec = "sbc_xq"
\t\tapi.bluez5.transport = "a2dp-sink"

Sink #536870914
\tState: RUNNING
\tName: bluez_output.28_52_E0_30_FA_02.1
\tDescription: oraimo SpaceBuds Lite
\tProperties:
\t\tdevice.api = "bluez5"
\t\tapi.bluez5.codec = "sbc_xq"
\t\tapi.bluez5.transport = "a2dp-sink"

Sink #52
\tState: RUNNING
\tName: bluez_output.AC_12_2F_00_11_22.1
\tDescription: Speaker One
\tProperties:
\t\tdevice.api = "bluez5"
\t\tapi.bluez5.codec = "ldac"
\t\tapi.bluez5.transport = "a2dp-sink"

Sink #53
\tState: SUSPENDED
\tName: alsa_output.pci-0000_00_1f.3.analog-stereo
\tDescription: Built-in Audio
\tProperties:
\t\tdevice.api = "alsa"

Sink #54
\tState: RUNNING
\tName: bluez_output.11_22_33_44_55_66.1
\tProperties:
\t\tapi.bluez5.codec = "sbc"
"""

BT_A = "bluez_output.AC_12_2F_00_11_22.1"
BT_B = "bluez_output.00_1B_66_AA_BB_CC.1"
BT_C = "bluez_output.11_22_33_44_55_66.1"
WIRED = "alsa_output.pci-0000_00_1f.3.analog-stereo"

# The two real devices from the hardware runs, both on hci0.
BT_REAL = "bluez_output.55_A1_73_84_EE_6F.1"
BUDS = "bluez_output.28_52_E0_30_FA_02.1"

MAPPING = {
    "28_52_E0_30_FA_02": "hci0",
    "27_E4_70_FE_5B_11": "hci0",
    "33_11_4C_AA_F1_F4": "hci0",
    "4A_10_03_9A_56_F7": "hci0",
    "AC_12_2F_00_11_22": "hci0",
    "00_1B_66_AA_BB_CC": "hci0",
    "55_A1_73_84_EE_6F": "hci0",
    "11_22_33_44_55_66": "hci1",
}


def test_parse_dbus_paths_maps_devices_to_adapters():
    assert bluetooth.parse_dbus_paths(BUSCTL_TREE) == MAPPING


def test_parse_dbus_paths_ignores_adapter_and_root_paths():
    assert bluetooth.parse_dbus_paths("/\n/org\n/org/bluez\n/org/bluez/hci0\n") == {}


def test_a2dp_endpoint_children_are_not_mistaken_for_devices():
    """A connected device carries /sep1, /sep1/fd0 and /sep2 endpoint objects.

    The device pattern anchors after the MAC, so these must not appear as
    devices in their own right or produce a mangled MAC key.
    """
    children = [
        "/org/bluez/hci0/dev_55_A1_73_84_EE_6F/sep1",
        "/org/bluez/hci0/dev_55_A1_73_84_EE_6F/sep1/fd0",
        "/org/bluez/hci0/dev_55_A1_73_84_EE_6F/sep2",
    ]

    assert bluetooth.parse_dbus_paths("\n".join(children)) == {}
    assert list(bluetooth.parse_dbus_paths(BUSCTL_TREE)).count("55_A1_73_84_EE_6F") == 1


def test_transient_scan_results_appear_as_devices():
    """Most dev_ entries are BLE devices seen during a scan, not paired ones.

    Eighteen entries existed on hardware for one paired speaker, so nothing may
    infer "paired" or "connected" from presence in this tree. The mapping is a
    lookup table keyed by MAC, and only MACs taken from real sinks are ever
    looked up in it.
    """
    mapping = bluetooth.parse_dbus_paths(BUSCTL_TREE)

    assert len(mapping) > 3
    assert "4A_10_03_9A_56_F7" in mapping


def test_real_speaker_resolves_to_its_adapter():
    """The exact resolution confirmed on hardware."""
    mapping = bluetooth.parse_dbus_paths(BUSCTL_TREE)

    assert bluetooth.adapter_for_sink(BT_REAL, mapping) == "hci0"


def test_mac_from_sink_name():
    assert bluetooth.mac_from_sink_name(BT_A) == "AC_12_2F_00_11_22"
    assert bluetooth.mac_from_sink_name(WIRED) == ""


def test_is_bluetooth_sink():
    assert bluetooth.is_bluetooth_sink(BT_A)
    assert not bluetooth.is_bluetooth_sink(WIRED)


def test_adapter_for_sink():
    assert bluetooth.adapter_for_sink(BT_A, MAPPING) == "hci0"
    assert bluetooth.adapter_for_sink(BT_C, MAPPING) == "hci1"
    assert bluetooth.adapter_for_sink(WIRED, MAPPING) == ""


def test_both_mac_sources_normalise_case_before_they_meet():
    """BlueZ and PipeWire are separate sources; neither guarantees case."""
    tree = "/org/bluez/hci0\n/org/bluez/hci0/dev_ac_12_2f_00_11_22\n"
    sink = "bluez_output.ac_12_2f_00_11_22.1"

    mapping = bluetooth.parse_dbus_paths(tree)

    assert mapping == {"AC_12_2F_00_11_22": "hci0"}
    assert bluetooth.mac_from_sink_name(sink) == "AC_12_2F_00_11_22"
    assert bluetooth.adapter_for_sink(sink, mapping) == "hci0"


def test_tree_drawing_characters_would_break_the_parser():
    """Pins why the subprocess call must pass --list.

    Without it busctl draws a tree, and the anchored patterns match nothing,
    which degrades every device to unknown rather than failing loudly.
    """
    drawn = "└─/org/bluez/hci0\n  └─/org/bluez/hci0/dev_AC_12_2F_00_11_22\n"

    assert bluetooth.parse_dbus_paths(drawn) == {}
    assert bluetooth.parse_dbus_adapters(drawn) == []


def test_parse_dbus_adapters_reads_adapter_paths():
    assert bluetooth.parse_dbus_adapters(BUSCTL_TREE) == ["hci0", "hci1"]


def test_adapter_with_no_paired_devices_is_still_counted():
    """A freshly plugged USB adapter has no dev_ children to infer it from."""
    tree = "/org/bluez\n/org/bluez/hci0\n/org/bluez/hci0/dev_AC_12_2F_00_11_22\n/org/bluez/hci1\n"

    assert bluetooth.parse_dbus_adapters(tree) == ["hci0", "hci1"]
    assert set(bluetooth.parse_dbus_paths(tree).values()) == {"hci0"}


def test_parse_dbus_adapters_ignores_device_paths():
    assert bluetooth.parse_dbus_adapters("/org/bluez/hci0/dev_AC_12_2F_00_11_22\n") == []


def test_parse_bluetoothctl_controllers_extracts_macs():
    text = "Controller AA:BB:CC:DD:EE:FF laptop [default]\nController 11:22:33:44:55:66 dongle\n"

    assert bluetooth.parse_bluetoothctl_controllers(text) == [
        "AA:BB:CC:DD:EE:FF",
        "11:22:33:44:55:66",
    ]


def test_parse_bluetoothctl_controllers_ignores_device_lines():
    assert bluetooth.parse_bluetoothctl_controllers("Device AA:BB:CC:DD:EE:FF Speaker\n") == []


def test_sink_mac_is_matched_against_device_paths_not_controller_addresses():
    """The sink-name MAC is the speaker's; the controller's is a different number.

    Matching one against the other could never produce a hit, so the lookup
    table must be keyed on the dev_ segment of the BlueZ object path.
    """
    controller_mac = "5C_F3_70_11_22_33"
    mapping = bluetooth.parse_dbus_paths(BUSCTL_TREE)

    assert controller_mac not in mapping
    assert bluetooth.mac_from_sink_name(BT_A) in mapping
    assert bluetooth.adapter_for_sink(BT_A, mapping) == "hci0"


def test_parse_hciconfig_adapters():
    text = "hci1:\tType: Primary  Bus: USB\n\tBD Address: 11:22\nhci0:\tType: Primary  Bus: PCI\n"

    assert bluetooth.parse_hciconfig_adapters(text) == ["hci1", "hci0"]


def test_parse_sink_codecs_reads_bluez_properties():
    codecs = bluetooth.parse_sink_codecs(PACTL_SINKS)

    assert codecs == {BT_REAL: "sbc_xq", BUDS: "sbc_xq", BT_A: "ldac", BT_C: "sbc"}
    assert WIRED not in codecs


def test_sbc_xq_is_classified_as_high_bitrate():
    """SBC XQ is what PipeWire negotiates with capable devices, not plain SBC.

    It runs roughly 450 to 550 kbps against plain SBC's ~328, so anything that
    pattern matches the literal string "sbc" would wave a contended pair
    through.
    """
    bitrate = bluetooth.codec_bitrate("sbc_xq")

    assert bitrate is not None
    assert bitrate > bluetooth.HIGH_BITRATE_KBPS
    assert bitrate > (bluetooth.codec_bitrate("sbc") or 0)


def test_two_sbc_xq_streams_trigger_the_sbc_recommendation():
    """The configuration observed on hardware: two SpaceBuds-era devices."""
    codecs = bluetooth.parse_sink_codecs(PACTL_SINKS)
    mapping = bluetooth.parse_dbus_paths(BUSCTL_TREE)

    messages = bluetooth.advisories(
        [BT_REAL, BUDS], mapping, codecs, wifi_24ghz=False, adapter_count=1
    )

    joined = "\n".join(messages)
    assert "sbc_xq" in joined
    assert "adapter hci0" in joined
    assert bluetooth.SBC_CONFIG_PATH in joined


def test_codecs_are_read_live_and_never_cached():
    """Negotiation changes when a second device connects.

    The BTK10 reported sbc alone and sbc_xq once the SpaceBuds joined, so a
    codec read at apply time is stale by the time the route matters.
    """
    first = 'Sink #1\n\tName: bluez_output.55_A1_73_84_EE_6F.1\n\t\tapi.bluez5.codec = "sbc"\n'
    second = 'Sink #1\n\tName: bluez_output.55_A1_73_84_EE_6F.1\n\t\tapi.bluez5.codec = "sbc_xq"\n'

    with mock.patch.object(bluetooth, "_probe", side_effect=[first, second]) as probe:
        assert bluetooth.sink_codecs() == {BT_REAL: "sbc"}
        assert bluetooth.sink_codecs() == {BT_REAL: "sbc_xq"}

    assert probe.call_count == 2


def test_parse_sink_codecs_handles_empty_output():
    assert bluetooth.parse_sink_codecs("") == {}


def test_codec_bitrate_lookup():
    assert bluetooth.codec_bitrate("SBC") == 328
    assert bluetooth.codec_bitrate("aptx-hd") == 576
    assert bluetooth.codec_bitrate("unknown-codec") is None


def test_parse_nmcli_wifi_detects_24ghz():
    text = "IN-USE  FREQ\n*       2437 MHz\n        5180 MHz\n"

    assert bluetooth.parse_nmcli_wifi(text) is True


def test_parse_nmcli_wifi_detects_5ghz():
    text = "IN-USE  FREQ\n        2437 MHz\n*       5180 MHz\n"

    assert bluetooth.parse_nmcli_wifi(text) is False


def test_parse_nmcli_wifi_returns_none_when_nothing_in_use():
    assert bluetooth.parse_nmcli_wifi("IN-USE  FREQ\n        2437 MHz\n") is None


def test_group_by_adapter_splits_across_radios():
    groups = bluetooth.group_by_adapter([BT_A, BT_B, BT_C, WIRED], MAPPING)

    assert groups == {"hci0": [BT_A, BT_B], "hci1": [BT_C]}


def test_unknown_adapter_sinks_are_assumed_to_share_a_radio():
    groups = bluetooth.group_by_adapter([BT_A, BT_B], {})

    assert groups == {"": [BT_A, BT_B]}


def test_contended_adapters_ignores_adapters_carrying_one_stream():
    assert bluetooth.contended_adapters([BT_A, BT_C, WIRED], MAPPING) == {}
    assert bluetooth.contended_adapters([BT_A, BT_B], MAPPING) == {"hci0": [BT_A, BT_B]}


def test_no_advisories_when_streams_are_on_separate_adapters():
    assert bluetooth.advisories([BT_A, BT_C], MAPPING, {}, wifi_24ghz=True, adapter_count=2) == []


def test_no_advisories_for_a_single_bluetooth_target():
    assert bluetooth.advisories([BT_A, WIRED], MAPPING, {}, wifi_24ghz=True, adapter_count=1) == []


def test_advisory_suggests_second_adapter_when_only_one_is_present():
    messages = bluetooth.advisories(
        [BT_A, BT_B], MAPPING, {}, wifi_24ghz=False, adapter_count=1
    )

    assert any("hci1" in m and "USB" in m for m in messages)


def test_advisory_omits_adapter_suggestion_when_a_second_already_exists():
    messages = bluetooth.advisories(
        [BT_A, BT_B], MAPPING, {}, wifi_24ghz=False, adapter_count=2
    )

    assert not any("USB Bluetooth adapter" in m for m in messages)


def test_high_bitrate_codec_triggers_sbc_recommendation():
    codecs = {BT_A: "ldac", BT_B: "sbc"}

    messages = bluetooth.advisories(
        [BT_A, BT_B], MAPPING, codecs, wifi_24ghz=False, adapter_count=1
    )

    joined = "\n".join(messages)
    assert "ldac" in joined
    assert bluetooth.SBC_CONFIG_PATH in joined
    assert "bluez5.codecs = [ sbc ]" in joined


def test_two_low_bitrate_codecs_get_no_sbc_recommendation():
    codecs = {BT_A: "sbc", BT_B: "aac"}

    messages = bluetooth.advisories(
        [BT_A, BT_B], MAPPING, codecs, wifi_24ghz=False, adapter_count=2
    )

    assert not any(bluetooth.SBC_CONFIG_PATH in m for m in messages)


def test_three_streams_on_one_adapter_is_called_out():
    mapping = dict(MAPPING, **{"11_22_33_44_55_66": "hci0"})

    messages = bluetooth.advisories(
        [BT_A, BT_B, BT_C], mapping, {}, wifi_24ghz=False, adapter_count=1
    )

    assert any("3 Bluetooth sinks" in m and "rarely acceptable" in m for m in messages)


def test_24ghz_wifi_is_flagged_when_streams_contend():
    messages = bluetooth.advisories(
        [BT_A, BT_B], MAPPING, {}, wifi_24ghz=True, adapter_count=2
    )

    assert any("5GHz" in m for m in messages)


def test_5ghz_wifi_is_not_flagged():
    messages = bluetooth.advisories(
        [BT_A, BT_B], MAPPING, {}, wifi_24ghz=False, adapter_count=2
    )

    assert not any("5GHz" in m for m in messages)


def test_probe_returns_empty_string_when_binary_is_missing():
    assert bluetooth._probe(["definitely-not-a-real-binary-xyz"]) == ""


def test_collect_advisories_is_silent_without_two_bluetooth_sinks():
    assert bluetooth.collect_advisories([BT_A, WIRED]) == []
