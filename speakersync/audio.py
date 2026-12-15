from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass

from .errors import PactlCommandError, PactlNotFoundError

VIRTUAL_SINK_NAME = "speakersync"
VIRTUAL_SINK_DESCRIPTION = "SpeakerSync"

SERVER_PIPEWIRE = "pipewire"
SERVER_PULSEAUDIO = "pulseaudio"
SERVER_UNKNOWN = "unknown"

# PipeWire announces itself through its compatibility layer as
# "PulseAudio (on PipeWire 1.0.5)". The real version appears only in that
# parenthetical; the "Server Version" field is the PulseAudio protocol version
# being emulated (15.0.0 on PipeWire 1.0.5) and must never be version-gated on.
_PIPEWIRE_VERSION = re.compile(r"on\s+PipeWire\s+([0-9][\w.\-]*)", re.IGNORECASE)


@dataclass(frozen=True)
class Sink:
    index: str
    name: str
    driver: str = ""

    @property
    def kind(self) -> str:
        lowered = self.name.lower()
        if "bluez" in lowered:
            return "bluetooth"
        if "hdmi" in lowered:
            return "hdmi"
        if "analog" in lowered or "pci" in lowered:
            return "wired"
        return "other"


def _run(args: list[str]) -> str:
    if shutil.which("pactl") is None:
        raise PactlNotFoundError()
    proc = subprocess.run(
        ["pactl", *args],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise PactlCommandError(args, proc.stderr.strip())
    return proc.stdout


def list_sinks(include_virtual: bool = False) -> list[Sink]:
    sinks: list[Sink] = []
    for line in _run(["list", "short", "sinks"]).splitlines():
        fields = line.split("\t")
        if len(fields) < 2:
            continue
        index, name = fields[0].strip(), fields[1].strip()
        if not index or not name:
            continue
        if not include_virtual and name.startswith(VIRTUAL_SINK_NAME):
            continue
        driver = fields[2].strip() if len(fields) > 2 else ""
        sinks.append(Sink(index=index, name=name, driver=driver))
    return sinks


def sink_exists(name: str) -> bool:
    return any(s.name == name for s in list_sinks(include_virtual=True))


def parse_module_indices(text: str) -> set[int]:
    indices: set[int] = set()
    for line in text.splitlines():
        field = line.split("\t", 1)[0].strip()
        if field.isdigit():
            indices.add(int(field))
    return indices


def list_module_indices() -> set[int]:
    """Indices of every currently loaded module.

    Used to tell a route that is still running from one whose modules died
    with the device they fed.
    """
    return parse_module_indices(_run(["list", "short", "modules"]))


def load_module(module: str, **params: str | int) -> int:
    args = ["load-module", module]
    args.extend(f"{key}={value}" for key, value in params.items())
    return int(_run(args).strip())


def unload_module(index: int) -> None:
    _run(["unload-module", str(index)])


def set_default_sink(name: str) -> None:
    _run(["set-default-sink", name])


def get_default_sink() -> str:
    for line in _run(["info"]).splitlines():
        if line.startswith("Default Sink:"):
            return line.split(":", 1)[1].strip()
    return ""


@dataclass(frozen=True)
class ServerInfo:
    server_name: str = ""
    kind: str = SERVER_UNKNOWN
    pipewire_version: str = ""
    protocol_version: str = ""
    default_sink: str = ""

    @property
    def is_pipewire(self) -> bool:
        return self.kind == SERVER_PIPEWIRE


def classify_server(server_name: str) -> str:
    """Identify the sound server from the `Server Name` field.

    Tested for PipeWire first, and the order is load-bearing: pipewire-pulse
    reports "PulseAudio (on PipeWire ...)", so searching for PulseAudio first
    classifies every PipeWire machine as PulseAudio. That misclassification is
    not cosmetic. pw-mon exists only on PipeWire, and api.bluez5.codec is a
    PipeWire property name; both fail quietly on genuine PulseAudio.
    """
    lowered = server_name.lower()
    if "pipewire" in lowered:
        return SERVER_PIPEWIRE
    if "pulseaudio" in lowered:
        return SERVER_PULSEAUDIO
    return SERVER_UNKNOWN


def parse_server_info(text: str) -> ServerInfo:
    fields: dict[str, str] = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        fields[key.strip()] = value.strip()

    server_name = fields.get("Server Name", "")
    version = _PIPEWIRE_VERSION.search(server_name)
    return ServerInfo(
        server_name=server_name,
        kind=classify_server(server_name),
        pipewire_version=version.group(1) if version else "",
        protocol_version=fields.get("Server Version", ""),
        default_sink=fields.get("Default Sink", ""),
    )


def server_info() -> ServerInfo:
    return parse_server_info(_run(["info"]))


def format_load_module_command(module: str, **params: str | int) -> str:
    parts = ["pactl", "load-module", module]
    parts.extend(f"{key}={value}" for key, value in params.items())
    return " ".join(parts)
