"""Reconnect handling and the systemd user unit.

The watch loop is driven by an injected waiter rather than wall-clock sleeping,
so these run instantly and deterministically.
"""

from __future__ import annotations

from unittest import mock

import pytest

from speakersync import audio, persistence, profiles, routing
from speakersync.errors import PactlCommandError, ProfileError, SpeakerSyncError

BT = "bluez_output.55_A1_73_84_EE_6F.1"
WIRED = "alsa_output.pci-0000_00_1f.3.analog-stereo"


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))


@pytest.fixture
def desk():
    profile = profiles.Profile(name="desk", sinks=[BT, WIRED], delays=[0.0, 180.0])
    profiles.save_profile(profile)
    return profile


def routed_state(profile, indices=(1, 2, 3)):
    return profiles.State(
        virtual_sink="speakersync",
        module_indices=list(indices),
        sinks=list(profile.sinks),
        delays=list(profile.delays),
        profile=profile.name,
    )


# --- unit file ------------------------------------------------------------


def test_unit_is_a_user_unit_not_a_system_one(desk):
    text = persistence.unit_text("desk", command="/usr/bin/speakersync")

    assert "WantedBy=default.target" in text
    assert "multi-user.target" not in text


def test_unit_waits_for_the_sound_server(desk):
    text = persistence.unit_text("desk", command="/usr/bin/speakersync")

    assert "After=pipewire.service pipewire-pulse.service wireplumber.service" in text


def test_unit_runs_watch_so_login_and_reconnect_are_one_process(desk):
    text = persistence.unit_text("desk", command="/usr/bin/speakersync")

    assert "ExecStart=/usr/bin/speakersync watch desk" in text
    assert "ExecStop=/usr/bin/speakersync stop" in text


def test_unit_restarts_on_failure(desk):
    assert "Restart=on-failure" in persistence.unit_text("desk", command="x")


def test_install_writes_the_unit_under_xdg_config(desk, tmp_path):
    path = persistence.install_unit("desk", command="/usr/bin/speakersync")

    assert path == tmp_path / "systemd" / "user" / "speakersync.service"
    assert "watch desk" in path.read_text(encoding="utf-8")


def test_install_refuses_an_unknown_profile():
    with pytest.raises(ProfileError):
        persistence.install_unit("nope")


def test_install_is_idempotent(desk):
    first = persistence.install_unit("desk", command="/usr/bin/speakersync")
    second = persistence.install_unit("desk", command="/usr/bin/speakersync")

    assert first == second


def test_uninstall_removes_the_unit(desk):
    persistence.install_unit("desk", command="x")

    with mock.patch.object(persistence, "systemctl", return_value=(0, "")):
        removed, problems = persistence.uninstall_unit()

    assert removed is not None
    assert not removed.exists()
    assert problems == []


def test_uninstall_is_safe_when_nothing_is_installed():
    assert persistence.uninstall_unit() == (None, [])


def test_uninstall_disables_before_unlinking(desk):
    """Found by loading the unit for real: it left a stranded symlink.

    `systemctl disable` reads the file's [Install] section to know which
    symlinks to remove. Unlinking first leaves default.target.wants pointing
    at nothing, and systemd then logs a missing unit on every daemon-reload.
    """
    persistence.install_unit("desk", command="x")
    order: list[str] = []

    def record(*args):
        order.append(args[0])
        return 0, ""

    with mock.patch.object(persistence, "systemctl", side_effect=record):
        removed, problems = persistence.uninstall_unit()

    assert order == ["disable", "daemon-reload"]
    assert removed is not None
    assert problems == []


def test_uninstall_does_not_warn_about_a_unit_systemd_never_had(desk):
    """Disabling something already absent is the state we wanted, not a fault."""
    persistence.install_unit("desk", command="x")

    def not_loaded(*args):
        if args[0] == "disable":
            return 1, "Failed to disable unit: Unit speakersync.service not loaded."
        return 0, ""

    with mock.patch.object(persistence, "systemctl", side_effect=not_loaded):
        _removed, problems = persistence.uninstall_unit()

    assert problems == []


def test_uninstall_reports_a_real_systemctl_failure(desk):
    persistence.install_unit("desk", command="x")

    with mock.patch.object(persistence, "systemctl", return_value=(1, "Access denied")):
        removed, problems = persistence.uninstall_unit()

    assert removed is not None, "the file still goes, so the user is not stuck"
    assert any("Access denied" in p for p in problems)


def test_executable_prefers_the_console_script():
    with mock.patch.object(persistence.shutil, "which", return_value="/usr/bin/speakersync"):
        assert persistence.executable() == "/usr/bin/speakersync"


def test_executable_falls_back_to_the_running_interpreter():
    with mock.patch.object(persistence.shutil, "which", return_value=None):
        assert persistence.executable().endswith("-m speakersync")


def test_systemctl_missing_explains_where_the_unit_is():
    with mock.patch.object(persistence.shutil, "which", return_value=None):
        with pytest.raises(SpeakerSyncError) as excinfo:
            persistence.systemctl("daemon-reload")

    assert "speakersync.service" in (excinfo.value.remediation or "")


# --- reapply decision -----------------------------------------------------


def test_reapplies_once_every_device_is_back(desk):
    assert persistence.needs_reapply(desk, {BT, WIRED}, profiles.State(), live=False)


def test_waits_while_a_device_is_still_missing(desk):
    """Routing to a subset here would silently drop a speaker for good."""
    assert not persistence.needs_reapply(desk, {WIRED}, profiles.State(), live=False)


def test_does_not_reapply_a_route_that_is_already_live(desk):
    assert not persistence.needs_reapply(desk, {BT, WIRED}, routed_state(desk), live=True)


def test_reapplies_when_the_modules_have_died(desk):
    """Stored indices do not mean audio is still flowing."""
    assert persistence.needs_reapply(desk, {BT, WIRED}, routed_state(desk), live=False)


def test_reapplies_when_a_different_profile_is_active(desk):
    other = profiles.State(
        virtual_sink="speakersync", module_indices=[1], sinks=[WIRED], profile="other"
    )

    assert persistence.needs_reapply(desk, {BT, WIRED}, other, live=True)


def test_reapplies_when_the_live_route_covers_different_sinks(desk):
    partial = profiles.State(
        virtual_sink="speakersync", module_indices=[1], sinks=[WIRED], profile="desk"
    )

    assert persistence.needs_reapply(desk, {BT, WIRED}, partial, live=True)


# --- watch loop -----------------------------------------------------------


def _watch(desk, available_per_check, live=False, **kwargs):
    """Drive the loop deterministically over a scripted sequence of sink states."""
    states = iter(available_per_check)

    def list_sinks(include_virtual=False):
        return [audio.Sink(index="0", name=n) for n in next(states)]

    with (
        mock.patch.object(audio, "list_sinks", side_effect=list_sinks),
        mock.patch.object(routing, "route_is_live", return_value=live),
        mock.patch.object(routing, "apply") as apply_mock,
    ):
        result = persistence.watch_profile(
            "desk",
            max_checks=len(available_per_check),
            waiter=lambda _: None,
            on_event=lambda _: None,
            **kwargs,
        )
    return result, apply_mock


def test_watch_reapplies_when_the_device_returns(desk):
    """The acceptance case: a speaker is off, then comes back."""
    result, apply_mock = _watch(desk, [[WIRED], [WIRED], [WIRED, BT]])

    assert result.checks == 3
    assert result.reapplied == 1
    assert apply_mock.call_count == 1
    assert apply_mock.call_args.args[0] == [BT, WIRED]


def test_watch_does_nothing_while_the_device_stays_away(desk):
    result, apply_mock = _watch(desk, [[WIRED], [WIRED]])

    assert result.reapplied == 0
    apply_mock.assert_not_called()


def test_watch_does_not_reapply_a_healthy_route_every_tick(desk):
    profiles.save_state(routed_state(desk))

    result, apply_mock = _watch(desk, [[BT, WIRED], [BT, WIRED]], live=True)

    assert result.reapplied == 0
    apply_mock.assert_not_called()


def test_watch_passes_the_profile_offsets_through(desk):
    _, apply_mock = _watch(desk, [[BT, WIRED]])

    assert apply_mock.call_args.args[1] == [0.0, 180.0]
    assert apply_mock.call_args.kwargs["profile_name"] == "desk"


def test_watch_survives_a_transient_pactl_failure(desk):
    """A long-running watcher must not die because the server blipped."""
    messages: list[str] = []

    with (
        mock.patch.object(audio, "list_sinks", side_effect=PactlCommandError(["x"], "boom")),
        mock.patch.object(routing, "apply") as apply_mock,
    ):
        result = persistence.watch_profile(
            "desk", max_checks=3, waiter=lambda _: None, on_event=messages.append
        )

    assert result.checks == 3
    apply_mock.assert_not_called()
    assert any("warning" in m for m in messages)


def test_watch_recovers_after_a_transient_failure(desk):
    calls = iter(
        [
            PactlCommandError(["x"], "boom"),
            [audio.Sink(index="0", name=BT), audio.Sink(index="1", name=WIRED)],
        ]
    )

    def list_sinks(include_virtual=False):
        value = next(calls)
        if isinstance(value, Exception):
            raise value
        return value

    with (
        mock.patch.object(audio, "list_sinks", side_effect=list_sinks),
        mock.patch.object(routing, "route_is_live", return_value=False),
        mock.patch.object(routing, "apply") as apply_mock,
    ):
        result = persistence.watch_profile(
            "desk", max_checks=2, waiter=lambda _: None, on_event=lambda _: None
        )

    assert result.reapplied == 1
    assert apply_mock.call_count == 1


def test_watch_refuses_an_unknown_profile():
    with pytest.raises(ProfileError):
        persistence.watch_profile("nope", max_checks=1, waiter=lambda _: None)


def test_watch_waits_the_configured_interval(desk):
    waits: list[float] = []

    with (
        mock.patch.object(audio, "list_sinks", return_value=[]),
        mock.patch.object(routing, "route_is_live", return_value=False),
    ):
        persistence.watch_profile(
            "desk",
            poll_seconds=7.5,
            max_checks=2,
            waiter=waits.append,
            on_event=lambda _: None,
        )

    assert waits == [7.5, 7.5]


# --- stop must beat the watcher ------------------------------------------


def test_a_user_stop_holds_the_watcher_off(desk):
    """Without this, 'speakersync stop' is undone within one interval."""
    profiles.set_paused(True)

    assert not persistence.needs_reapply(
        desk, {BT, WIRED}, profiles.State(), live=False, paused=True
    )


def _watch_with_stop_after_first_tick(desk, max_checks, messages=None):
    """Simulate `speakersync stop` landing while the watcher is already running."""
    ticks = {"n": 0}

    def waiter(_seconds):
        ticks["n"] += 1
        if ticks["n"] == 1:
            profiles.set_paused(True)

    with (
        mock.patch.object(
            audio,
            "list_sinks",
            return_value=[audio.Sink(index="0", name=BT), audio.Sink(index="1", name=WIRED)],
        ),
        mock.patch.object(routing, "route_is_live", return_value=False),
        mock.patch.object(routing, "apply") as apply_mock,
    ):
        result = persistence.watch_profile(
            "desk",
            max_checks=max_checks,
            waiter=waiter,
            on_event=messages.append if messages is not None else (lambda _: None),
        )
    return result, apply_mock


def test_watch_does_not_fight_a_stop(desk):
    """The whole bug in one test.

    The watcher routes on its first tick, the user then runs stop, and the
    watcher must leave it stopped instead of reapplying a tick later.
    """
    result, apply_mock = _watch_with_stop_after_first_tick(desk, max_checks=4)

    assert result.reapplied == 1
    assert apply_mock.call_count == 1


def test_watch_announces_the_hold_once_not_every_tick(desk):
    messages: list[str] = []

    _watch_with_stop_after_first_tick(desk, max_checks=5, messages=messages)

    assert sum("holding off" in m for m in messages) == 1


def test_starting_a_watch_lifts_an_earlier_stop(desk):
    """Asking for a watch is itself intent to route."""
    profiles.set_paused(True)

    _watch(desk, [[BT, WIRED]])

    assert not profiles.is_paused()


def test_routing_again_lifts_the_pause(desk):
    profiles.set_paused(True)

    with (
        mock.patch.object(
            audio,
            "list_sinks",
            return_value=[audio.Sink(index="0", name=BT)],
        ),
        mock.patch.object(audio, "load_module", side_effect=iter(range(536870913, 536871000))),
        mock.patch.object(audio, "set_default_sink"),
        mock.patch.object(audio, "get_default_sink", return_value=BT),
    ):
        routing.apply([BT], [0])

    assert not profiles.is_paused()


def test_pause_is_off_by_default():
    assert not profiles.is_paused()


def test_pause_round_trips():
    profiles.set_paused(True)
    assert profiles.is_paused()

    profiles.set_paused(False)
    assert not profiles.is_paused()


def test_clearing_a_pause_that_was_never_set_is_safe():
    profiles.set_paused(False)

    assert not profiles.is_paused()


def test_pause_survives_state_being_cleared(desk):
    """stop clears state.json, so the marker cannot live inside it."""
    profiles.set_paused(True)
    profiles.clear_state()

    assert profiles.is_paused()


# --- the three windows a stop can land in (found on hardware) -------------


def test_stop_landing_during_the_sink_probe_is_honoured(desk):
    """The window that actually failed on hardware.

    `stop` tears down by calling pactl, and those unloads fire the subscribe
    events that wake this watcher. So the marker regularly appears *after*
    the top-of-tick read but *before* apply. Reading it once per tick let the
    watcher reapply the route the user had just stopped.
    """
    messages: list[str] = []

    def list_sinks_then_stop(**_kwargs):
        profiles.set_paused(True)
        return [audio.Sink(index="0", name=BT), audio.Sink(index="1", name=WIRED)]

    with (
        mock.patch.object(audio, "list_sinks", side_effect=list_sinks_then_stop),
        mock.patch.object(routing, "route_is_live", return_value=False),
        mock.patch.object(routing, "apply") as apply_mock,
    ):
        result = persistence.watch_profile(
            "desk", max_checks=3, waiter=lambda _s: None, on_event=messages.append
        )

    assert apply_mock.call_count == 0
    assert result.reapplied == 0
    assert profiles.is_paused()
    assert sum("holding off" in m for m in messages) == 1


def test_stop_landing_mid_apply_tears_the_route_back_down(desk):
    """The narrowest window: the marker appears while apply is building."""
    messages: list[str] = []

    def apply_then_stop(*_args, **_kwargs):
        profiles.set_paused(True)
        return routed_state(desk)

    with (
        mock.patch.object(
            audio,
            "list_sinks",
            return_value=[audio.Sink(index="0", name=BT), audio.Sink(index="1", name=WIRED)],
        ),
        mock.patch.object(routing, "route_is_live", return_value=False),
        mock.patch.object(routing, "apply", side_effect=apply_then_stop),
        mock.patch.object(routing, "teardown") as teardown_mock,
    ):
        result = persistence.watch_profile(
            "desk", max_checks=2, waiter=lambda _s: None, on_event=messages.append
        )

    assert teardown_mock.call_count == 1
    assert result.reapplied == 0
    assert any("holding off" in m for m in messages)


def test_the_watcher_reapply_never_clears_a_pause_marker(desk):
    """apply() lifts a pause for the user. It must not do so for a watcher."""
    with (
        mock.patch.object(
            audio,
            "list_sinks",
            return_value=[audio.Sink(index="0", name=BT), audio.Sink(index="1", name=WIRED)],
        ),
        mock.patch.object(routing, "route_is_live", return_value=False),
        mock.patch.object(routing, "apply", return_value=routed_state(desk)) as apply_mock,
    ):
        persistence.watch_profile(
            "desk", max_checks=1, waiter=lambda _s: None, on_event=lambda _: None
        )

    assert apply_mock.call_args.kwargs["clear_pause"] is False
