from __future__ import annotations

import json

import pytest

from speakersync import profiles
from speakersync.errors import ProfileError


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    return tmp_path


def test_config_dir_uses_xdg_config_home(isolated_config):
    assert profiles.config_dir() == isolated_config / "speakersync"


def test_config_dir_falls_back_to_dot_config(monkeypatch, tmp_path):
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr(profiles.Path, "home", classmethod(lambda cls: tmp_path))

    assert profiles.config_dir() == tmp_path / ".config" / "speakersync"


def test_save_and_load_round_trip():
    profile = profiles.Profile(name="desk", sinks=["bt", "jack"], delays=[0.0, 182.5])

    profiles.save_profile(profile)
    loaded = profiles.get_profile("desk")

    assert loaded.sinks == ["bt", "jack"]
    assert loaded.delays == [0.0, 182.5]


def test_saving_a_second_profile_keeps_the_first():
    profiles.save_profile(profiles.Profile(name="desk", sinks=["a"], delays=[0]))
    profiles.save_profile(profiles.Profile(name="couch", sinks=["b"], delays=[10]))

    assert sorted(profiles.load_profiles()) == ["couch", "desk"]


def test_saving_the_same_name_overwrites():
    profiles.save_profile(profiles.Profile(name="desk", sinks=["a"], delays=[0]))
    profiles.save_profile(profiles.Profile(name="desk", sinks=["b", "c"], delays=[0, 90]))

    assert profiles.get_profile("desk").sinks == ["b", "c"]


def test_load_profiles_is_empty_when_no_file_exists():
    assert profiles.load_profiles() == {}


def test_unknown_profile_names_the_saved_ones():
    profiles.save_profile(profiles.Profile(name="desk", sinks=["a"], delays=[0]))

    with pytest.raises(ProfileError) as excinfo:
        profiles.get_profile("kitchen")

    assert "desk" in (excinfo.value.remediation or "")


def test_corrupt_json_reports_the_path_and_a_fix():
    path = profiles.profiles_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not valid json", encoding="utf-8")

    with pytest.raises(ProfileError) as excinfo:
        profiles.load_profiles()

    assert str(path) in excinfo.value.message
    assert "rm" in (excinfo.value.remediation or "")


def test_profile_with_mismatched_lengths_is_rejected():
    path = profiles.profiles_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"desk": {"sinks": ["a", "b"], "delays": [0]}}), encoding="utf-8")

    with pytest.raises(ProfileError):
        profiles.load_profiles()


def test_delete_profile():
    profiles.save_profile(profiles.Profile(name="desk", sinks=["a"], delays=[0]))

    profiles.delete_profile("desk")

    assert profiles.load_profiles() == {}


def test_state_round_trip():
    state = profiles.State(
        virtual_sink="speakersync",
        module_indices=[10, 11],
        sinks=["a", "b"],
        delays=[0.0, 180.0],
        previous_default_sink="a",
        profile="desk",
    )

    profiles.save_state(state)
    loaded = profiles.load_state()

    assert loaded == state


def test_load_state_is_empty_when_nothing_is_active():
    assert profiles.load_state().module_indices == []


def test_clear_state_is_safe_when_no_state_exists():
    profiles.clear_state()

    assert profiles.load_state().module_indices == []


def test_profiles_default_to_manual_offsets():
    """Hand-typed offsets are the only kind that exist until calibration lands."""
    profile = profiles.Profile(name="desk", sinks=["a"], delays=[0.0])

    assert profile.offsets_source == profiles.OFFSETS_MANUAL
    assert not profile.is_calibrated


def test_offsets_source_round_trips():
    profiles.save_profile(
        profiles.Profile(
            name="desk",
            sinks=["a", "b"],
            delays=[0.0, 180.0],
            offsets_source=profiles.OFFSETS_CALIBRATED,
        )
    )

    loaded = profiles.get_profile("desk")

    assert loaded.is_calibrated


def test_profiles_written_before_calibration_existed_read_as_manual():
    """Older profiles.json files have no offsets_source key at all."""
    profile = profiles.Profile.from_dict("desk", {"sinks": ["a"], "delays": [0.0]})

    assert profile.offsets_source == profiles.OFFSETS_MANUAL


def test_forget_removes_a_profile():
    profiles.save_profile(profiles.Profile(name="desk", sinks=["a"], delays=[0.0]))

    profiles.delete_profile("desk")

    assert "desk" not in profiles.load_profiles()


def test_forget_an_unknown_profile_is_an_error_with_remediation():
    with pytest.raises(ProfileError) as excinfo:
        profiles.delete_profile("nope")

    assert excinfo.value.remediation
