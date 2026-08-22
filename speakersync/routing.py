from __future__ import annotations

from dataclasses import dataclass

from . import audio, bluetooth, profiles
from .audio import VIRTUAL_SINK_DESCRIPTION, VIRTUAL_SINK_NAME
from .errors import PactlCommandError, RoutingError

BASE_LATENCY_MS = 20
# Two A2DP streams on one radio jitter against each other. Extra buffering is
# the most effective mitigation available from inside this tool.
CONTENDED_BASE_LATENCY_MS = 80


@dataclass(frozen=True)
class LatencyFloor:
    base_ms: float
    reason: str


def resolve_base_latency(
    sinks: list[str],
    override: float | None = None,
    mapping: dict[str, str] | None = None,
) -> LatencyFloor:
    """Choose the loopback latency floor for a route.

    An explicit --base-latency always wins. Otherwise the floor rises when a
    route asks one Bluetooth adapter to carry more than one stream.
    """
    if override is not None:
        return LatencyFloor(base_ms=override, reason="set with --base-latency")

    if mapping is None:
        mapping = bluetooth.device_adapters()
    contended = bluetooth.contended_adapters(sinks, mapping)
    if not contended:
        return LatencyFloor(base_ms=BASE_LATENCY_MS, reason="default")

    adapter = sorted(contended)[0]
    where = f"adapter {adapter}" if adapter else "one adapter"
    count = len(contended[adapter])
    return LatencyFloor(
        base_ms=CONTENDED_BASE_LATENCY_MS,
        reason=f"raised for {count} Bluetooth sinks sharing {where}",
    )


def _validate(sinks: list[str], delays: list[float]) -> None:
    if not sinks:
        raise RoutingError(
            "No target sinks given",
            remediation="Pass at least one sink: speakersync apply --sinks NAME [NAME ...]",
        )
    if len(sinks) != len(delays):
        raise RoutingError(
            f"Got {len(sinks)} sinks but {len(delays)} delays",
            remediation="--delays must have exactly one value per --sinks entry.",
        )


def plan(
    sinks: list[str], delays: list[float], base_ms: float = BASE_LATENCY_MS
) -> list[str]:
    """Return the pactl command sequence that `apply` would run."""
    _validate(sinks, delays)
    commands = [
        audio.format_load_module_command(
            "module-null-sink",
            sink_name=VIRTUAL_SINK_NAME,
            sink_properties=f"device.description={VIRTUAL_SINK_DESCRIPTION}",
        )
    ]
    for sink, delay in zip(sinks, delays, strict=True):
        commands.append(
            audio.format_load_module_command(
                "module-loopback",
                source=f"{VIRTUAL_SINK_NAME}.monitor",
                sink=sink,
                latency_msec=int(base_ms + delay),
                sink_dont_move="true",
            )
        )
    commands.append(f"pactl set-default-sink {VIRTUAL_SINK_NAME}")
    return commands


def apply(
    sinks: list[str],
    delays: list[float],
    base_ms: float = BASE_LATENCY_MS,
    profile_name: str = "",
    offsets_source: str = profiles.OFFSETS_MANUAL,
) -> profiles.State:
    _validate(sinks, delays)

    existing = profiles.load_state()
    if existing.module_indices:
        teardown()

    available = {s.name for s in audio.list_sinks(include_virtual=True)}
    missing = [s for s in sinks if s not in available]
    if missing:
        raise RoutingError(
            f"Sink(s) not found: {', '.join(missing)}",
            remediation="List connected outputs with 'speakersync devices'.",
        )

    previous_default = audio.get_default_sink()
    indices: list[int] = []
    try:
        indices.append(
            audio.load_module(
                "module-null-sink",
                sink_name=VIRTUAL_SINK_NAME,
                sink_properties=f"device.description={VIRTUAL_SINK_DESCRIPTION}",
            )
        )
        for sink, delay in zip(sinks, delays, strict=True):
            indices.append(
                audio.load_module(
                    "module-loopback",
                    source=f"{VIRTUAL_SINK_NAME}.monitor",
                    sink=sink,
                    latency_msec=int(base_ms + delay),
                    sink_dont_move="true",
                )
            )
        audio.set_default_sink(VIRTUAL_SINK_NAME)
    except Exception:
        _unload_all(indices)
        raise

    state = profiles.State(
        virtual_sink=VIRTUAL_SINK_NAME,
        module_indices=indices,
        sinks=list(sinks),
        delays=list(delays),
        base_latency_ms=base_ms,
        offsets_source=offsets_source,
        previous_default_sink=previous_default,
        profile=profile_name,
    )
    profiles.save_state(state)
    return state


def _unload_all(indices: list[int]) -> list[int]:
    """Unload in reverse order. Returns indices that were already gone."""
    stale: list[int] = []
    for index in reversed(indices):
        try:
            audio.unload_module(index)
        except PactlCommandError:
            stale.append(index)
    return stale


def teardown() -> list[int]:
    state = profiles.load_state()
    stale = _unload_all(state.module_indices)
    if state.previous_default_sink and state.previous_default_sink != VIRTUAL_SINK_NAME:
        try:
            audio.set_default_sink(state.previous_default_sink)
        except PactlCommandError:
            pass
    profiles.clear_state()
    return stale


def status() -> profiles.State:
    return profiles.load_state()
