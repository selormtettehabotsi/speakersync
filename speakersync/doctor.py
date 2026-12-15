"""Environment checks.

Almost every way this tool fails is an environment problem with a specific
fix, so each check carries the command that resolves it. Checks are ordered
with the causes before the symptoms: running as root breaks `pactl` in a way
whose own error message explains nothing, so it is reported first.
"""

from __future__ import annotations

import importlib
import os
import shutil
from dataclasses import dataclass

from . import audio, bluetooth, calibration
from .errors import SpeakerSyncError

PASS = "pass"
WARN = "warn"
FAIL = "fail"

CALIBRATION_MODULES = ("numpy", "scipy", "sounddevice")


@dataclass(frozen=True)
class Check:
    name: str
    status: str
    detail: str
    remediation: str = ""


def is_root() -> bool:
    return os.geteuid() == 0


def _import_error(module: str) -> str:
    try:
        importlib.import_module(module)
    except Exception as exc:
        return str(exc) or exc.__class__.__name__
    return ""


def check_root() -> Check:
    """The sound server is a per-user session service, so root is not its user.

    Kali users hit this constantly because root shells are common there, and
    the failure surfaces as an opaque pactl connection error.
    """
    if not is_root():
        return Check("privileges", PASS, "running unprivileged")
    return Check(
        "privileges",
        FAIL,
        "running as root, which cannot reach a per-user sound server",
        "Run without sudo, or keep the session bus: "
        "XDG_RUNTIME_DIR=/run/user/$(id -u) speakersync doctor",
    )


def check_pactl() -> Check:
    path = shutil.which("pactl")
    if path:
        return Check("pactl", PASS, path)
    return Check(
        "pactl",
        FAIL,
        "not found on PATH",
        "sudo apt install pulseaudio-utils "
        "(installs the client tools only; it does not replace pipewire-pulse)",
    )


def check_paplay() -> Check:
    """Calibration plays its chirp through paplay to target one sink.

    Not a blocker for routing, which is why this warns rather than fails.
    """
    path = shutil.which("paplay")
    if path:
        return Check("paplay", PASS, path)
    return Check(
        "paplay",
        WARN,
        "not found on PATH, so calibration cannot play its chirp",
        "sudo apt install pulseaudio-utils (routing works without it)",
    )


def check_server() -> Check:
    try:
        info = audio.server_info()
    except SpeakerSyncError as exc:
        return Check(
            "sound server",
            FAIL,
            f"not reachable: {exc.message}",
            exc.remediation or "Start your session sound server and try again.",
        )

    if info.kind == audio.SERVER_PIPEWIRE:
        version = f" {info.pipewire_version}" if info.pipewire_version else ""
        return Check("sound server", PASS, f"PipeWire{version} via {info.server_name}")
    if info.kind == audio.SERVER_PULSEAUDIO:
        return Check("sound server", PASS, f"PulseAudio ({info.server_name})")
    return Check(
        "sound server",
        WARN,
        f"unrecognised server: {info.server_name or 'no Server Name reported'}",
        "Routing may still work. Report this output if it does not.",
    )


def check_calibration_extras() -> Check:
    """Optional, so a failure here never fails the command.

    sounddevice raises at import time when libportaudio2 is absent, which is a
    different problem from the package not being installed.
    """
    failures = {m: err for m in CALIBRATION_MODULES if (err := _import_error(m))}
    if not failures:
        # Importable is not the same as usable: sounddevice loads with
        # libportaudio2 alone and then sees nothing to record from.
        inputs = _input_device_count()
        if inputs == 0:
            return Check(
                "calibration extras",
                WARN,
                "numpy, scipy, and sounddevice import but no capture device is visible",
                calibration.NO_INPUT_REMEDIATION,
            )
        return Check(
            "calibration extras",
            PASS,
            f"numpy, scipy, and sounddevice importable; {inputs} capture device(s)",
        )

    detail = "; ".join(f"{module}: {error}" for module, error in failures.items())
    if any("portaudio" in error.lower() for error in failures.values()):
        remediation = "sudo apt install libportaudio2 libasound2-plugins"
    else:
        remediation = (
            "pipx install '.[calibration]' (only needed for automatic calibration). "
            "sounddevice also needs: sudo apt install libportaudio2 libasound2-plugins"
        )
    return Check("calibration extras", WARN, detail, remediation)


def _input_device_count() -> int:
    """Never let an optional probe fail the command."""
    try:
        return calibration.count_input_devices()
    except Exception:  # noqa: BLE001 - advisory only
        return 0


def check_adapters(adapters: list[str]) -> Check:
    if not adapters:
        return Check(
            "bluetooth adapters",
            WARN,
            "none found",
            "Only needed for Bluetooth output. Check with: bluetoothctl list",
        )
    return Check("bluetooth adapters", PASS, f"{len(adapters)} present: {', '.join(adapters)}")


def check_bluetooth_sinks(
    sinks: list[str], mapping: dict[str, str], codecs: dict[str, str]
) -> list[Check]:
    """Report each connected Bluetooth sink, then judge the adapters carrying them."""
    if not sinks:
        return [Check("bluetooth sinks", PASS, "none connected")]

    checks: list[Check] = []
    for sink in sinks:
        adapter = bluetooth.adapter_for_sink(sink, mapping) or "adapter unknown"
        codec = codecs.get(sink, "codec unknown")
        checks.append(Check("bluetooth sink", PASS, f"{sink} on {adapter}, codec {codec}"))

    contended = bluetooth.contended_adapters(sinks, mapping)
    if not contended:
        checks.append(
            Check("bluetooth bandwidth", PASS, f"{len(sinks)} sink(s), no adapter carrying two")
        )
        return checks

    for adapter, group in sorted(contended.items()):
        where = f"adapter {adapter}" if adapter else "one adapter (could not identify which)"
        loud = sorted(
            {
                codec
                for sink in group
                if (codec := codecs.get(sink, ""))
                and (bluetooth.codec_bitrate(codec) or 0) > bluetooth.HIGH_BITRATE_KBPS
            }
        )
        if loud:
            checks.append(
                Check(
                    "bluetooth bandwidth",
                    WARN,
                    f"{len(group)} sinks share {where} using {', '.join(loud)}, "
                    f"above the ~{bluetooth.HIGH_BITRATE_KBPS} kbps per-stream ceiling",
                    f"Constrain to SBC by creating {bluetooth.SBC_CONFIG_PATH} with:\n"
                    f"{bluetooth.SBC_CONFIG_SNIPPET}\n"
                    "Or add a second USB adapter, which BlueZ exposes as hci1.",
                )
            )
        else:
            checks.append(
                Check(
                    "bluetooth bandwidth",
                    WARN,
                    f"{len(group)} sinks share {where}",
                    "One radio time-slices between streams. If you hear dropouts, raise "
                    "the floor with --base-latency or add a second USB adapter.",
                )
            )
    return checks


def check_wifi_band(wifi_24ghz: bool | None, bluetooth_sink_count: int) -> Check:
    if wifi_24ghz is None:
        return Check("wifi band", PASS, "not determined")
    if not wifi_24ghz:
        return Check("wifi band", PASS, "active network is not on 2.4GHz")
    if bluetooth_sink_count < 2:
        return Check("wifi band", PASS, "active network is on 2.4GHz, but only one stream")
    return Check(
        "wifi band",
        WARN,
        "active network is on 2.4GHz, which shares spectrum with Bluetooth",
        "Moving the access point to 5GHz may resolve stuttering.",
    )


def collect_checks() -> list[Check]:
    checks = [check_root(), check_pactl()]
    if checks[-1].status == FAIL:
        # Every remaining check shells out to pactl. Reporting each one as a
        # separate failure would bury the single cause under its symptoms.
        checks.append(
            Check("sound server", FAIL, "skipped, pactl is required first", "Install pactl above.")
        )
        return checks

    checks.append(check_paplay())
    checks.append(check_server())

    bluetooth_sinks = [s.name for s in audio.list_sinks() if bluetooth.is_bluetooth_sink(s.name)]
    mapping = bluetooth.device_adapters()
    checks.append(check_adapters(bluetooth.list_adapters()))
    # Read live: negotiation changes when another device connects.
    checks.extend(check_bluetooth_sinks(bluetooth_sinks, mapping, bluetooth.sink_codecs()))
    checks.append(check_wifi_band(bluetooth.wifi_on_24ghz(), len(bluetooth_sinks)))
    checks.append(check_calibration_extras())
    return checks


def format_check(check: Check) -> str:
    lines = [f"[{check.status}] {check.name}: {check.detail}"]
    if check.remediation:
        lines.extend(f"       fix: {line}" if i == 0 else f"            {line}"
                     for i, line in enumerate(check.remediation.splitlines()))
    return "\n".join(lines)


def run_checks() -> int:
    checks = collect_checks()
    for check in checks:
        print(format_check(check))

    failed = sum(1 for c in checks if c.status == FAIL)
    warned = sum(1 for c in checks if c.status == WARN)
    print()
    if failed:
        print(f"{failed} problem(s) must be fixed before routing will work.")
        return 1
    if warned:
        print(f"No blocking problems. {warned} warning(s) above are worth reading.")
        return 0
    print("All checks passed.")
    return 0
