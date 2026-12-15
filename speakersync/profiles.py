from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .errors import ProfileError

PROFILES_FILE = "profiles.json"
STATE_FILE = "state.json"
PAUSE_FILE = "paused"


def config_dir() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "speakersync"


def profiles_path() -> Path:
    return config_dir() / PROFILES_FILE


def state_path() -> Path:
    return config_dir() / STATE_FILE


def pause_path() -> Path:
    return config_dir() / PAUSE_FILE


def set_paused(paused: bool) -> None:
    """Record that the user stopped routing on purpose.

    A watcher would otherwise reapply the profile within one interval and
    defeat `speakersync stop` entirely, leaving no way to silence the route
    short of killing the watcher. The marker outlives state.json, which stop
    clears, so it has to be its own file.
    """
    path = pause_path()
    if paused:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("Routing stopped by the user. Delete this to resume watching.\n")
    else:
        path.unlink(missing_ok=True)


def is_paused() -> bool:
    return pause_path().exists()


# How a profile's offsets were arrived at. Only measured offsets drift against
# a device clock; a hand-tuned number is already known to be a guess, so the
# drift advice is noise on a profile the user typed themselves.
OFFSETS_MANUAL = "manual"
OFFSETS_CALIBRATED = "calibrated"


@dataclass
class Profile:
    name: str
    sinks: list[str]
    delays: list[float]
    base_latency_ms: float | None = None
    offsets_source: str = OFFSETS_MANUAL

    @property
    def is_calibrated(self) -> bool:
        return self.offsets_source == OFFSETS_CALIBRATED

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"sinks": self.sinks, "delays": self.delays}
        if self.base_latency_ms is not None:
            data["base_latency_ms"] = self.base_latency_ms
        data["offsets_source"] = self.offsets_source
        return data

    @classmethod
    def from_dict(cls, name: str, data: dict[str, Any]) -> Profile:
        sinks = data.get("sinks")
        delays = data.get("delays")
        base = data.get("base_latency_ms")
        if not isinstance(sinks, list) or not isinstance(delays, list):
            raise ProfileError(
                f"Profile '{name}' is malformed",
                remediation=f"Delete or fix the entry in {profiles_path()}",
            )
        if len(sinks) != len(delays):
            raise ProfileError(
                f"Profile '{name}' has {len(sinks)} sinks but {len(delays)} delays",
                remediation=(
                    f"Fix the entry in {profiles_path()}, or recreate it with "
                    "'speakersync apply --sinks ... --name " + name + "'"
                ),
            )
        return cls(
            name=name,
            sinks=[str(s) for s in sinks],
            delays=[float(d) for d in delays],
            base_latency_ms=float(base) if base is not None else None,
            # Profiles written before calibration existed hold typed offsets.
            offsets_source=str(data.get("offsets_source", OFFSETS_MANUAL)),
        )


@dataclass
class State:
    virtual_sink: str = ""
    module_indices: list[int] = field(default_factory=list)
    sinks: list[str] = field(default_factory=list)
    delays: list[float] = field(default_factory=list)
    base_latency_ms: float = 0.0
    offsets_source: str = OFFSETS_MANUAL
    previous_default_sink: str = ""
    profile: str = ""
    skipped_sinks: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> State:
        return cls(
            virtual_sink=str(data.get("virtual_sink", "")),
            module_indices=[int(i) for i in data.get("module_indices", [])],
            sinks=[str(s) for s in data.get("sinks", [])],
            delays=[float(d) for d in data.get("delays", [])],
            base_latency_ms=float(data.get("base_latency_ms", 0.0)),
            offsets_source=str(data.get("offsets_source", OFFSETS_MANUAL)),
            skipped_sinks=[str(s) for s in data.get("skipped_sinks", [])],
            previous_default_sink=str(data.get("previous_default_sink", "")),
            profile=str(data.get("profile", "")),
        )


def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ProfileError(
            f"{path} contains invalid JSON: {exc}",
            remediation=f"Fix the file by hand, or delete it with: rm {path}",
        ) from exc
    if not isinstance(data, dict):
        raise ProfileError(
            f"{path} does not contain a JSON object",
            remediation=f"Fix the file by hand, or delete it with: rm {path}",
        )
    return data


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def load_profiles() -> dict[str, Profile]:
    raw = _read_json(profiles_path())
    profiles: dict[str, Profile] = {}
    for name, data in raw.items():
        if isinstance(data, dict):
            profiles[name] = Profile.from_dict(name, data)
    return profiles


def get_profile(name: str) -> Profile:
    profiles = load_profiles()
    if name not in profiles:
        known = ", ".join(sorted(profiles)) or "none saved yet"
        raise ProfileError(
            f"No profile named '{name}'",
            remediation=f"Available profiles: {known}. List them with 'speakersync profiles'.",
        )
    return profiles[name]


def save_profile(profile: Profile) -> None:
    raw = _read_json(profiles_path())
    raw[profile.name] = profile.to_dict()
    _write_json(profiles_path(), raw)


def delete_profile(name: str) -> None:
    raw = _read_json(profiles_path())
    if name not in raw:
        raise ProfileError(
            f"No profile named '{name}'",
            remediation="List saved profiles with 'speakersync profiles'.",
        )
    del raw[name]
    _write_json(profiles_path(), raw)


def load_state() -> State:
    return State.from_dict(_read_json(state_path()))


def save_state(state: State) -> None:
    _write_json(state_path(), state.to_dict())


def clear_state() -> None:
    path = state_path()
    if path.exists():
        path.unlink()
