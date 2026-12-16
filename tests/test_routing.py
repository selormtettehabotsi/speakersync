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
    # PipeWire allocates module indices from 0x20000001, not the small integers
    # PulseAudio uses. Kept realistic so nothing assumes a small-integer range.
    indices = iter(range(536870913, 536871013))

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


BT_A = "bluez_output.AC_12_2F_00_11_22.1"
BT_B = "bluez_output.00_1B_66_AA_BB_CC.1"
WIRED = "alsa_output.analog-stereo"
ONE_ADAPTER = {"AC_12_2F_00_11_22": "hci0", "00_1B_66_AA_BB_CC": "hci0"}
TWO_ADAPTERS = {"AC_12_2F_00_11_22": "hci0", "00_1B_66_AA_BB_CC": "hci1"}


def test_base_latency_defaults_to_20ms():
    floor = routing.resolve_base_latency([BT_A, WIRED], mapping=ONE_ADAPTER)

    assert floor.base_ms == 20
    assert floor.reason == "default"


def test_base_latency_rises_when_one_adapter_carries_two_streams():
    floor = routing.resolve_base_latency([BT_A, BT_B], mapping=ONE_ADAPTER)

    assert floor.base_ms == 80
    assert "hci0" in floor.reason


def test_base_latency_stays_low_across_two_adapters():
    floor = routing.resolve_base_latency([BT_A, BT_B], mapping=TWO_ADAPTERS)

    assert floor.base_ms == 20


def test_base_latency_rises_when_the_adapter_cannot_be_identified():
    floor = routing.resolve_base_latency([BT_A, BT_B], mapping={})

    assert floor.base_ms == 80


def test_explicit_override_wins_over_automatic_floor():
    floor = routing.resolve_base_latency([BT_A, BT_B], override=15, mapping=ONE_ADAPTER)

    assert floor.base_ms == 15
    assert floor.reason == "set with --base-latency"


def test_override_of_zero_is_respected():
    floor = routing.resolve_base_latency([BT_A, BT_B], override=0, mapping=ONE_ADAPTER)

    assert floor.base_ms == 0


def test_plan_uses_the_given_base_latency():
    commands = routing.plan([BT_A, BT_B], [0, 40], base_ms=80)

    assert "latency_msec=80 " in commands[1]
    assert "latency_msec=120 " in commands[2]


def test_apply_persists_the_base_latency(fake_pactl):
    with mock.patch(
        "speakersync.audio.list_sinks",
        side_effect=lambda include_virtual=False: [audio.Sink(index="0", name=n) for n in [BT_A]],
    ):
        routing.apply([BT_A], [0], base_ms=80)

    assert profiles.load_state().base_latency_ms == 80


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

    assert state.module_indices == [536870913, 536870914, 536870915]
    assert state.sinks == ["bluez_output.speaker", "alsa_output.analog-stereo"]
    assert state.previous_default_sink == "alsa_output.analog-stereo"
    assert profiles.load_state().module_indices == [536870913, 536870914, 536870915]
    fake_pactl.set_default.assert_called_once_with("speakersync")


def test_apply_rejects_unknown_sink(fake_pactl):
    with pytest.raises(RoutingError) as excinfo:
        routing.apply(["no_such_sink"], [0])

    assert "no_such_sink" in excinfo.value.message
    assert profiles.load_state().module_indices == []


def test_teardown_unloads_in_reverse_order(fake_pactl):
    routing.apply(["bluez_output.speaker", "alsa_output.analog-stereo"], [0, 180])

    routing.teardown()

    assert [c.args[0] for c in fake_pactl.unload.call_args_list] == [
        536870915,
        536870914,
        536870913,
    ]
    assert profiles.load_state().module_indices == []


def test_teardown_restores_previous_default_sink(fake_pactl):
    routing.apply(["bluez_output.speaker"], [0])
    fake_pactl.set_default.reset_mock()

    routing.teardown()

    fake_pactl.set_default.assert_called_once_with("alsa_output.analog-stereo")


def test_teardown_recovers_from_stale_module_indices(fake_pactl):
    routing.apply(["bluez_output.speaker"], [0])
    fake_pactl.unload.side_effect = PactlCommandError(
        ["unload-module", "536870914"], "No such entity"
    )

    stale = routing.teardown()

    assert stale == [536870914, 536870913]
    assert profiles.load_state().module_indices == []


def test_apply_tears_down_an_existing_route_first(fake_pactl):
    routing.apply(["bluez_output.speaker"], [0])

    routing.apply(["alsa_output.hdmi-stereo"], [0])

    assert [c.args[0] for c in fake_pactl.unload.call_args_list] == [536870914, 536870913]
    assert profiles.load_state().sinks == ["alsa_output.hdmi-stereo"]


def test_apply_unloads_partial_route_when_a_module_fails(fake_pactl):
    with mock.patch(
        "speakersync.audio.load_module",
        side_effect=[536870913, PactlCommandError(["load-module"], "boom")],
    ):
        with pytest.raises(PactlCommandError):
            routing.apply(["bluez_output.speaker", "alsa_output.analog-stereo"], [0, 180])

    assert [c.args[0] for c in fake_pactl.unload.call_args_list] == [536870913]
    assert profiles.load_state().module_indices == []


def test_missing_sink_from_a_profile_says_the_device_is_offline(fake_pactl):
    """D1: a known device that is switched off is not a typo."""
    with pytest.raises(RoutingError) as excinfo:
        routing.apply(
            ["bluez_output.gone"], [0], profile_name="desk", from_saved_profile=True
        )

    assert "not connected" in excinfo.value.message
    assert "desk" in excinfo.value.message
    assert "--allow-missing" in (excinfo.value.remediation or "")
    assert "watch desk" in (excinfo.value.remediation or "")


def test_missing_sink_without_a_profile_still_suggests_devices(fake_pactl):
    with pytest.raises(RoutingError) as excinfo:
        routing.apply(["typo_sink"], [0])

    assert "not connected" in excinfo.value.message
    assert "typo_sink" in excinfo.value.message
    assert "speakersync devices" in (excinfo.value.remediation or "")


def test_allow_missing_routes_to_what_is_connected(fake_pactl):
    state = routing.apply(
        ["bluez_output.speaker", "bluez_output.gone", "alsa_output.analog-stereo"],
        [0, 50, 180],
        allow_missing=True,
    )

    assert state.sinks == ["bluez_output.speaker", "alsa_output.analog-stereo"]
    assert state.delays == [0, 180]
    assert state.skipped_sinks == ["bluez_output.gone"]


def test_allow_missing_still_fails_when_nothing_is_connected(fake_pactl):
    with pytest.raises(RoutingError) as excinfo:
        routing.apply(["gone_a", "gone_b"], [0, 0], allow_missing=True)

    assert "None of the requested sinks" in excinfo.value.message
    assert profiles.load_state().module_indices == []


def test_skipped_sinks_round_trip_through_state(fake_pactl):
    routing.apply(
        ["bluez_output.speaker", "bluez_output.gone"], [0, 50], allow_missing=True
    )

    assert profiles.load_state().skipped_sinks == ["bluez_output.gone"]


def test_route_is_live_when_every_module_is_loaded(fake_pactl):
    state = routing.apply(["bluez_output.speaker"], [0])

    with mock.patch.object(audio, "list_module_indices", return_value=set(state.module_indices)):
        assert routing.route_is_live(state)


def test_route_is_not_live_when_a_module_has_gone(fake_pactl):
    """A Bluetooth loopback dies with the device it fed."""
    state = routing.apply(["bluez_output.speaker"], [0])
    survivors = set(state.module_indices[:-1])

    with mock.patch.object(audio, "list_module_indices", return_value=survivors):
        assert not routing.route_is_live(state)


def test_route_is_not_live_when_nothing_is_routed():
    assert not routing.route_is_live(profiles.State())


def test_route_is_not_live_when_pactl_fails(fake_pactl):
    state = routing.apply(["bluez_output.speaker"], [0])

    with mock.patch.object(
        audio, "list_module_indices", side_effect=PactlCommandError(["x"], "boom")
    ):
        assert not routing.route_is_live(state)


def test_apply_lifts_a_pause_for_a_user_but_not_for_a_watcher(fake_pactl):
    """clear_pause distinguishes the two callers of apply()."""
    profiles.set_paused(True)
    routing.apply(["alsa_output.analog-stereo", "bluez_output.speaker"], [0.0, 180.0])
    assert not profiles.is_paused()

    profiles.set_paused(True)
    routing.apply(
        ["alsa_output.analog-stereo", "bluez_output.speaker"], [0.0, 180.0], clear_pause=False
    )
    assert profiles.is_paused()


def test_apply_with_a_name_does_not_advise_loading_a_profile_it_never_saved() -> None:
    """`apply --name desk` aborting on an absent device must not point at `load desk`.

    The profile is saved only after a successful apply, so naming it in the
    remediation sends the user to two commands that both fail with "No profile
    named 'desk'". Observed on a real PulseAudio server.
    """
    with mock.patch.object(audio, "list_sinks", return_value=[]):
        with pytest.raises(RoutingError) as caught:
            routing.apply(["gone"], [0.0], profile_name="desk")

    message = f"{caught.value} {caught.value.remediation}"
    assert "load desk" not in message
    assert "watch desk" not in message
    assert "profile 'desk'" not in message
    assert "--allow-missing" in message
    assert "gone" in message


def test_loading_a_saved_profile_still_names_it_in_the_remediation() -> None:
    with mock.patch.object(audio, "list_sinks", return_value=[]):
        with pytest.raises(RoutingError) as caught:
            routing.apply(["gone"], [0.0], profile_name="desk", from_saved_profile=True)

    message = f"{caught.value} {caught.value.remediation}"
    assert "profile 'desk'" in message
    assert "speakersync load desk --allow-missing" in message
    assert "speakersync watch desk" in message


def test_an_unnamed_apply_still_explains_both_causes() -> None:
    """A bare `apply --sinks` can fail from a typo or from a switched-off speaker."""
    with mock.patch.object(audio, "list_sinks", return_value=[]):
        with pytest.raises(RoutingError) as caught:
            routing.apply(["gone"], [0.0])

    message = f"{caught.value} {caught.value.remediation}"
    assert "--allow-missing" in message
    assert "speakersync devices" in message
