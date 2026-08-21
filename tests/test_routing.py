from __future__ import annotations

from unittest import mock

import pytest

from speakersync import audio, profiles, routing
from speakersync.errors import PactlCommandError, RoutingError


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))


@pytest.fixture
def fake_pactl():
    """Patch the audio layer so routing can run with no sound server."""
    available = [
        "alsa_output.analog-stereo",
        "bluez_output.speaker",
        "alsa_output.hdmi-stereo",
    ]
    indices = iter(range(100, 200))

    with (
        mock.patch(
            "speakersync.audio.list_sinks",
            side_effect=lambda include_virtual=False: [
                audio.Sink(index=str(i), name=n) for i, n in enumerate(available)
            ],
        ),
        mock.patch("speakersync.audio.load_module", side_effect=lambda *a, **k: next(indices)),
        mock.patch("speakersync.audio.unload_module") as unload,
        mock.patch("speakersync.audio.set_default_sink") as set_default,
        mock.patch("speakersync.audio.get_default_sink", return_value="alsa_output.analog-stereo"),
    ):
        yield mock.Mock(unload=unload, set_default=set_default)


def test_plan_for_one_target():
    commands = routing.plan(["alsa_output.analog-stereo"], [0])

    assert commands == [
        "pactl load-module module-null-sink sink_name=speakersync "
        "sink_properties=device.description=SpeakerSync",
        "pactl load-module module-loopback source=speakersync.monitor "
        "sink=alsa_output.analog-stereo latency_msec=20 sink_dont_move=true",
        "pactl set-default-sink speakersync",
    ]


def test_plan_for_two_targets_applies_base_plus_offset():
    commands = routing.plan(["bluez_output.speaker", "alsa_output.analog-stereo"], [0, 180])

    assert "sink=bluez_output.speaker latency_msec=20 " in commands[1]
    assert "sink=alsa_output.analog-stereo latency_msec=200 " in commands[2]
    assert commands[-1] == "pactl set-default-sink speakersync"


def test_plan_for_three_targets_has_one_loopback_each():
    sinks = ["a", "b", "c"]
    commands = routing.plan(sinks, [0, 50, 100])

    assert len(commands) == 5
    assert sum("module-loopback" in c for c in commands) == 3


def test_plan_rejects_mismatched_delays():
    with pytest.raises(RoutingError) as excinfo:
        routing.plan(["a", "b"], [0])

    assert excinfo.value.remediation


def test_plan_rejects_empty_sinks():
    with pytest.raises(RoutingError):
        routing.plan([], [])


def test_apply_records_module_indices_and_state(fake_pactl):
    state = routing.apply(["bluez_output.speaker", "alsa_output.analog-stereo"], [0, 180])

    assert state.module_indices == [100, 101, 102]
    assert state.sinks == ["bluez_output.speaker", "alsa_output.analog-stereo"]
    assert state.previous_default_sink == "alsa_output.analog-stereo"
    assert profiles.load_state().module_indices == [100, 101, 102]
    fake_pactl.set_default.assert_called_once_with("speakersync")


def test_apply_rejects_unknown_sink(fake_pactl):
    with pytest.raises(RoutingError) as excinfo:
        routing.apply(["no_such_sink"], [0])

    assert "no_such_sink" in excinfo.value.message
    assert profiles.load_state().module_indices == []


def test_teardown_unloads_in_reverse_order(fake_pactl):
    routing.apply(["bluez_output.speaker", "alsa_output.analog-stereo"], [0, 180])

    routing.teardown()

    assert [c.args[0] for c in fake_pactl.unload.call_args_list] == [102, 101, 100]
    assert profiles.load_state().module_indices == []


def test_teardown_restores_previous_default_sink(fake_pactl):
    routing.apply(["bluez_output.speaker"], [0])
    fake_pactl.set_default.reset_mock()

    routing.teardown()

    fake_pactl.set_default.assert_called_once_with("alsa_output.analog-stereo")


def test_teardown_recovers_from_stale_module_indices(fake_pactl):
    routing.apply(["bluez_output.speaker"], [0])
    fake_pactl.unload.side_effect = PactlCommandError(["unload-module", "101"], "No such entity")

    stale = routing.teardown()

    assert stale == [101, 100]
    assert profiles.load_state().module_indices == []


def test_apply_tears_down_an_existing_route_first(fake_pactl):
    routing.apply(["bluez_output.speaker"], [0])

    routing.apply(["alsa_output.hdmi-stereo"], [0])

    assert [c.args[0] for c in fake_pactl.unload.call_args_list] == [101, 100]
    assert profiles.load_state().sinks == ["alsa_output.hdmi-stereo"]


def test_apply_unloads_partial_route_when_a_module_fails(fake_pactl):
    with mock.patch(
        "speakersync.audio.load_module",
        side_effect=[100, PactlCommandError(["load-module"], "boom")],
    ):
        with pytest.raises(PactlCommandError):
            routing.apply(["bluez_output.speaker", "alsa_output.analog-stereo"], [0, 180])

    assert [c.args[0] for c in fake_pactl.unload.call_args_list] == [100]
    assert profiles.load_state().module_indices == []
