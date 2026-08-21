from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass

from .errors import PactlCommandError, PactlNotFoundError

VIRTUAL_SINK_NAME = "speakersync"
VIRTUAL_SINK_DESCRIPTION = "SpeakerSync"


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


def server_info() -> dict[str, str]:
    info: dict[str, str] = {}
    for line in _run(["info"]).splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        info[key.strip()] = value.strip()
    return info


def format_load_module_command(module: str, **params: str | int) -> str:
    parts = ["pactl", "load-module", module]
    parts.extend(f"{key}={value}" for key, value in params.items())
    return " ".join(parts)
