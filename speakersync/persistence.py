"""Keeping a route alive: reconnect handling and a systemd user unit.

The watcher treats sound-server events as a hint and the sink list as the
truth. `pactl subscribe` under pipewire-pulse is known to miss sink events and
to fire for unrelated changes, so a watcher that trusted the event stream
would sit idle through the one reconnection it exists to catch. Events only
shorten the wait; a timeout guarantees the check happens regardless.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import audio, profiles, routing
from .errors import SpeakerSyncError

SERVICE_NAME = "speakersync.service"
DEFAULT_POLL_SECONDS = 3.0


@dataclass(frozen=True)
class WatchResult:
    """What a watch loop did, for reporting and for tests."""

    checks: int = 0
    reapplied: int = 0


def config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def unit_path() -> Path:
    return config_home() / "systemd" / "user" / SERVICE_NAME


def executable() -> str:
    """How the unit should invoke this tool.

    Prefers the console script, since a pipx install puts it on PATH. Falls
    back to the interpreter running now, which keeps a venv install working.
    """
    found = shutil.which("speakersync")
    if found:
        return found
    return f"{sys.executable} -m speakersync"


def unit_text(profile_name: str, command: str | None = None) -> str:
    """A user unit, never a system one: the sound server is per-user.

    ExecStart runs `watch`, which applies the profile once at startup and then
    keeps reapplying it on reconnect, so login restore and reconnect handling
    are the same process rather than two things that can disagree.
    """
    run = command or executable()
    return f"""[Unit]
Description=SpeakerSync multi-output audio routing ({profile_name})
Documentation=https://github.com/selormtettehabotsi/speakersync
After=pipewire.service pipewire-pulse.service wireplumber.service
PartOf=graphical-session.target

[Service]
Type=simple
ExecStart={run} watch {profile_name}
ExecStop={run} stop
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
"""


def install_unit(profile_name: str, command: str | None = None) -> Path:
    profiles.get_profile(profile_name)  # fail early if the profile is unknown
    path = unit_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(unit_text(profile_name, command), encoding="utf-8")
    return path


def uninstall_unit() -> tuple[Path | None, list[str]]:
    """Remove the unit, leaving systemd with nothing pointing at it.

    Returns the removed path and any systemctl steps that did not succeed.
    Disabling has to happen while the unit file still exists: `systemctl
    disable` reads the file's [Install] section to know which symlinks to
    remove, so unlinking first strands them. A stranded symlink makes systemd
    log a missing unit on every daemon-reload and every login.
    """
    path = unit_path()
    if not path.exists():
        return None, []

    problems: list[str] = []
    try:
        code, output = systemctl("disable", "--now", SERVICE_NAME)
        # Not enabled, or never loaded, is the state we wanted anyway.
        if code != 0 and not _already_absent(output):
            problems.append(f"systemctl --user disable --now {SERVICE_NAME}: {output}")
    except SpeakerSyncError:
        # No systemd here, so nothing is pointing at the file. Removing it is
        # the whole job, and the caller says so.
        path.unlink()
        return path, problems

    path.unlink()

    code, output = systemctl("daemon-reload")
    if code != 0:
        problems.append(f"systemctl --user daemon-reload: {output}")
    return path, problems


def _already_absent(output: str) -> bool:
    """systemctl reporting a unit it cannot find is success for our purposes."""
    lowered = output.lower()
    return "not loaded" in lowered or "not found" in lowered or "no such file" in lowered


def systemctl(*args: str) -> tuple[int, str]:
    if shutil.which("systemctl") is None:
        raise SpeakerSyncError(
            "systemctl was not found on PATH",
            remediation=(
                "This system does not appear to use systemd. The unit file has been "
                f"written to {unit_path()}; start it however your init system expects."
            ),
        )
    result = subprocess.run(
        ["systemctl", "--user", *args],
        capture_output=True,
        text=True,
    )
    return result.returncode, (result.stderr or result.stdout).strip()


def _subscribe(wake: threading.Event, stop: threading.Event) -> None:
    """Set `wake` whenever the sound server mentions a sink.

    Any failure here is survivable: the loop still polls on its timeout, so a
    missing or crashing `pactl subscribe` costs reaction time, not correctness.
    """
    try:
        process = subprocess.Popen(
            ["pactl", "subscribe"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            bufsize=1,
        )
    except (OSError, subprocess.SubprocessError):
        return

    try:
        for line in process.stdout or ():
            if stop.is_set():
                break
            if "sink" in line.lower():
                wake.set()
    finally:
        process.terminate()


def needs_reapply(
    profile: profiles.Profile,
    available: set[str],
    state: profiles.State,
    live: bool,
    paused: bool = False,
) -> bool:
    """Whether the profile can and should be routed right now.

    Reapply only when every target is back. Routing to a subset here would
    silently turn a two-speaker setup into a one-speaker one and then never
    revisit it, which is worse than waiting.

    A user-requested stop wins over everything: without that, `speakersync
    stop` would be undone within one interval and there would be no way to
    silence a watched route short of killing the watcher.
    """
    if paused:
        return False
    if any(sink not in available for sink in profile.sinks):
        return False
    if state.profile == profile.name and live and list(state.sinks) == list(profile.sinks):
        return False
    return True


def watch_profile(
    name: str,
    poll_seconds: float = DEFAULT_POLL_SECONDS,
    max_checks: int | None = None,
    waiter: Callable[[float], None] | None = None,
    on_event: Callable[[str], None] | None = None,
) -> WatchResult:
    """Reapply a profile whenever all of its devices are present.

    Runs until interrupted. `max_checks` and `waiter` exist so the loop can be
    driven deterministically in tests rather than by wall-clock sleeping.
    """
    profile = profiles.get_profile(name)
    report = on_event or (lambda message: print(message, flush=True))
    # Asking for a watch is itself intent to route, so it lifts an earlier stop.
    profiles.set_paused(False)

    wake = threading.Event()
    stop = threading.Event()
    thread: threading.Thread | None = None
    if waiter is None:
        thread = threading.Thread(target=_subscribe, args=(wake, stop), daemon=True)
        thread.start()

        def default_waiter(timeout: float) -> None:
            wake.wait(timeout)
            wake.clear()

        waiter = default_waiter

    checks = 0
    reapplied = 0
    was_paused = False
    report(f"Watching '{name}' for {len(profile.sinks)} device(s). Press Ctrl+C to stop.")
    try:
        while max_checks is None or checks < max_checks:
            checks += 1
            try:
                paused = profiles.is_paused()
                if paused and not was_paused:
                    report("Routing stopped by hand; holding off until you route again.")
                was_paused = paused

                available = {s.name for s in audio.list_sinks(include_virtual=True)}
                state = profiles.load_state()
                if needs_reapply(
                    profile, available, state, routing.route_is_live(state), paused=paused
                ):
                    # The probes above take several pactl round trips, which is
                    # long enough for `stop` to land. Re-read the marker rather
                    # than acting on a reading from before them.
                    if profiles.is_paused():
                        if not was_paused:
                            report("Routing stopped by hand; holding off until you route again.")
                        was_paused = True
                        waiter(poll_seconds)
                        continue
                    routing.apply(
                        profile.sinks,
                        profile.delays,
                        base_ms=routing.resolve_base_latency(
                            profile.sinks, profile.base_latency_ms
                        ).base_ms,
                        profile_name=profile.name,
                        offsets_source=profile.offsets_source,
                        clear_pause=False,
                        from_saved_profile=True,
                    )
                    if profiles.is_paused():
                        # `stop` landed while the route was being built. Undo it:
                        # the user asked for silence and must not have to ask twice.
                        routing.teardown()
                        report("Routing stopped by hand; holding off until you route again.")
                        was_paused = True
                        waiter(poll_seconds)
                        continue
                    reapplied += 1
                    report(f"Reapplied '{name}' to {len(profile.sinks)} output(s).")
            except SpeakerSyncError as exc:
                # A transient failure must not kill a long-running watcher.
                report(f"warning: {exc.message}")
            waiter(poll_seconds)
    except KeyboardInterrupt:
        report("Stopped watching.")
    finally:
        stop.set()
        wake.set()

    return WatchResult(checks=checks, reapplied=reapplied)
