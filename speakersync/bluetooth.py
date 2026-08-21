"""Bluetooth introspection: adapters, negotiated codecs, and interference.

Everything here is advisory. A route must still apply on a machine with no
Bluetooth stack at all, so every probe degrades to "unknown" rather than
raising.
"""

from __future__ import annotations

import re
import shutil
import subprocess

# Approximate per-stream A2DP bitrates in kbps. One controller time-slices
# between connections and shares a practical ceiling of roughly 1.5 Mbps under
# EDR, so two streams above HIGH_BITRATE_KBPS on one adapter will contend.
CODEC_BITRATES_KBPS: dict[str, int] = {
    "sbc": 328,
    "sbc_xq": 452,
    "aac": 250,
    "aptx": 352,
    "aptx_hd": 576,
    "ldac": 990,
}

HIGH_BITRATE_KBPS = 400

SBC_CONFIG_PATH = "~/.config/pipewire/pipewire.conf.d/99-bluetooth-codec.conf"
SBC_CONFIG_SNIPPET = "context.properties = {\n    bluez5.codecs = [ sbc ]\n}"

_DBUS_DEVICE_PATH = re.compile(r"^/org/bluez/(hci\d+)/dev_([0-9A-Fa-f_]+)$")
_HCICONFIG_ADAPTER = re.compile(r"^(hci\d+):")
_SINK_MAC = re.compile(r"^bluez_output\.([0-9A-Fa-f]{2}(?:_[0-9A-Fa-f]{2}){5})")


def _probe(args: list[str]) -> str:
    """Run an advisory command. Returns empty string if it is unavailable."""
    if shutil.which(args[0]) is None:
        return ""
    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return ""
    return proc.stdout if proc.returncode == 0 else ""


def is_bluetooth_sink(name: str) -> bool:
    return "bluez" in name.lower()


def mac_from_sink_name(name: str) -> str:
    """Extract the device MAC that PipeWire embeds in a bluez sink name."""
    match = _SINK_MAC.match(name)
    return match.group(1).upper() if match else ""


def parse_dbus_paths(text: str) -> dict[str, str]:
    """Map device MAC to adapter name from `busctl tree org.bluez --list`."""
    mapping: dict[str, str] = {}
    for line in text.splitlines():
        match = _DBUS_DEVICE_PATH.match(line.strip())
        if match:
            adapter, mac = match.group(1), match.group(2).upper()
            mapping[mac] = adapter
    return mapping


def parse_hciconfig_adapters(text: str) -> list[str]:
    return [
        match.group(1)
        for line in text.splitlines()
        if (match := _HCICONFIG_ADAPTER.match(line))
    ]


def device_adapters() -> dict[str, str]:
    """Map each known Bluetooth device MAC to the adapter it is paired on."""
    return parse_dbus_paths(_probe(["busctl", "tree", "org.bluez", "--list"]))


def list_adapters() -> list[str]:
    """Names of the Bluetooth adapters present, for example ['hci0', 'hci1']."""
    from_dbus = sorted(set(device_adapters().values()))
    from_hciconfig = parse_hciconfig_adapters(_probe(["hciconfig"]))
    adapters = sorted(set(from_dbus) | set(from_hciconfig))
    if adapters:
        return adapters
    # bluetoothctl reports controllers by MAC rather than hci name, so it can
    # only tell us how many there are.
    count = sum(
        1 for line in _probe(["bluetoothctl", "list"]).splitlines() if line.startswith("Controller")
    )
    return [f"hci{i}" for i in range(count)]


def parse_sink_codecs(text: str) -> dict[str, str]:
    """Map sink name to negotiated codec from `pactl list sinks` output."""
    codecs: dict[str, str] = {}
    name = ""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("Sink #"):
            name = ""
        elif stripped.startswith("Name:"):
            name = stripped.split(":", 1)[1].strip()
        elif name and ("api.bluez5.codec" in stripped or "bluez5.codec" in stripped):
            if "=" in stripped:
                codecs[name] = stripped.split("=", 1)[1].strip().strip('"').lower()
    return codecs


def sink_codecs() -> dict[str, str]:
    return parse_sink_codecs(_probe(["pactl", "list", "sinks"]))


def parse_nmcli_wifi(text: str) -> bool | None:
    """True if the in-use WiFi network is on 2.4GHz. None if not determinable."""
    for line in text.splitlines():
        fields = line.split()
        if not fields or fields[0] != "*":
            continue
        for field in fields[1:]:
            if field.isdigit():
                return int(field) < 3000
    return None


def wifi_on_24ghz() -> bool | None:
    return parse_nmcli_wifi(_probe(["nmcli", "-f", "IN-USE,FREQ", "dev", "wifi"]))


def adapter_for_sink(name: str, mapping: dict[str, str]) -> str:
    """Adapter carrying a sink, or empty string when it cannot be determined."""
    if not is_bluetooth_sink(name):
        return ""
    return mapping.get(mac_from_sink_name(name), "")


def group_by_adapter(sinks: list[str], mapping: dict[str, str]) -> dict[str, list[str]]:
    """Group Bluetooth sinks by adapter.

    Sinks whose adapter cannot be determined are grouped under "" and treated
    as sharing one radio, which is the assumption that raises the latency floor
    rather than the one that silently lets a route stutter.
    """
    groups: dict[str, list[str]] = {}
    for sink in sinks:
        if is_bluetooth_sink(sink):
            groups.setdefault(adapter_for_sink(sink, mapping), []).append(sink)
    return groups


def contended_adapters(sinks: list[str], mapping: dict[str, str]) -> dict[str, list[str]]:
    """Adapters being asked to carry two or more streams at once."""
    return {a: s for a, s in group_by_adapter(sinks, mapping).items() if len(s) > 1}


def codec_bitrate(codec: str) -> int | None:
    return CODEC_BITRATES_KBPS.get(codec.lower().replace("-", "_"))


def advisories(
    sinks: list[str],
    mapping: dict[str, str],
    codecs: dict[str, str],
    wifi_24ghz: bool | None,
    adapter_count: int,
) -> list[str]:
    """Warnings for a route, most actionable first. Empty when nothing is at risk."""
    contended = contended_adapters(sinks, mapping)
    if not contended:
        return []

    messages: list[str] = []
    for adapter, group in sorted(contended.items()):
        where = f"adapter {adapter}" if adapter else "one adapter (could not identify which)"
        count = len(group)
        if count > 2:
            messages.append(
                f"{count} Bluetooth sinks share {where}. Three or more streams on one "
                "radio is rarely acceptable; expect dropouts."
            )
        else:
            messages.append(f"{count} Bluetooth sinks share {where}.")

        loud = sorted(
            {
                codec
                for sink in group
                if (codec := codecs.get(sink, ""))
                and (codec_bitrate(codec) or 0) > HIGH_BITRATE_KBPS
            }
        )
        if loud:
            messages.append(
                f"Codec(s) in use on {where}: {', '.join(loud)}. Above roughly "
                f"{HIGH_BITRATE_KBPS} kbps per stream, two streams exceed what one radio "
                f"carries reliably. Constrain to SBC by creating {SBC_CONFIG_PATH} with:\n"
                f"{SBC_CONFIG_SNIPPET}"
            )

    if adapter_count < 2:
        messages.append(
            "A second USB Bluetooth adapter removes this contention entirely: BlueZ "
            "exposes it as hci1 and each radio carries its own stream."
        )
    if wifi_24ghz:
        messages.append(
            "The active WiFi network is on 2.4GHz, which shares spectrum with "
            "Bluetooth. Moving the access point to 5GHz may resolve stuttering."
        )
    return messages


def collect_advisories(sinks: list[str]) -> list[str]:
    """Gather live Bluetooth state and return warnings for the given route."""
    if sum(1 for s in sinks if is_bluetooth_sink(s)) < 2:
        return []
    mapping = device_adapters()
    return advisories(
        sinks=sinks,
        mapping=mapping,
        codecs=sink_codecs(),
        wifi_24ghz=wifi_on_24ghz(),
        adapter_count=len(list_adapters()),
    )
