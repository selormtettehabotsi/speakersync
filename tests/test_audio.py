from __future__ import annotations

import subprocess
from unittest import mock

import pytest

from speakersync import audio
from speakersync.errors import PactlCommandError, PactlNotFoundError

SINK_LIST = (
    "0\talsa_output.pci-0000_00_1f.3.analog-stereo\tPipeWire\ts16le 2ch 48000Hz\tRUNNING\n"
    "1\tbluez_output.AC_12_2F_00_11_22.1\tPipeWire\ts16le 2ch 48000Hz\tSUSPENDED\n"
    "2\talsa_output.pci-0000_01_00.1.hdmi-stereo\tPipeWire\ts16le 2ch 48000Hz\tIDLE\n"
    "3\tspeakersync\tPipeWire\ts16le 2ch 48000Hz\tIDLE\n"
)


def fake_run(stdout: str = "", stderr: str = "", returncode: int = 0):
    return mock.Mock(
        return_value=subprocess.CompletedProcess(
            args=["pactl"], returncode=returncode, stdout=stdout, stderr=stderr
        )
    )


@pytest.fixture(autouse=True)
def pactl_on_path():
    with mock.patch("speakersync.audio.shutil.which", return_value="/usr/bin/pactl"):
        yield


def test_list_sinks_parses_rows_and_hides_virtual_sink():
    with mock.patch("subprocess.run", fake_run(SINK_LIST)):
        sinks = audio.list_sinks()

    assert [s.name for s in sinks] == [
        "alsa_output.pci-0000_00_1f.3.analog-stereo",
        "bluez_output.AC_12_2F_00_11_22.1",
        "alsa_output.pci-0000_01_00.1.hdmi-stereo",
    ]
    assert [s.kind for s in sinks] == ["wired", "bluetooth", "hdmi"]


def test_list_sinks_can_include_virtual_sink():
    with mock.patch("subprocess.run", fake_run(SINK_LIST)):
        names = [s.name for s in audio.list_sinks(include_virtual=True)]

    assert "speakersync" in names


def test_list_sinks_skips_malformed_rows():
    malformed = "\n".join(
        [
            "0\talsa_output.analog-stereo\tPipeWire",
            "",
            "garbage-with-no-tabs",
            "\t",
            "1\tbluez_output.speaker\tPipeWire",
        ]
    )
    with mock.patch("subprocess.run", fake_run(malformed)):
        sinks = audio.list_sinks()

    assert [s.name for s in sinks] == ["alsa_output.analog-stereo", "bluez_output.speaker"]


def test_list_sinks_handles_empty_output():
    with mock.patch("subprocess.run", fake_run("")):
        assert audio.list_sinks() == []


def test_load_module_captures_index():
    runner = fake_run("536870913\n")
    with mock.patch("subprocess.run", runner):
        index = audio.load_module("module-null-sink", sink_name="speakersync")

    assert index == 536870913
    assert runner.call_args[0][0] == [
        "pactl",
        "load-module",
        "module-null-sink",
        "sink_name=speakersync",
    ]


def test_unload_module_passes_index_as_string():
    runner = fake_run("")
    with mock.patch("subprocess.run", runner):
        audio.unload_module(536870914)

    assert runner.call_args[0][0] == ["pactl", "unload-module", "536870914"]


def test_nonzero_exit_raises_with_remediation():
    runner = fake_run(stderr="Connection failure: Connection refused", returncode=1)
    with mock.patch("subprocess.run", runner), pytest.raises(PactlCommandError) as excinfo:
        audio.list_sinks()

    assert "Connection refused" in excinfo.value.message
    assert excinfo.value.remediation


def test_missing_pactl_raises_with_install_hint():
    with mock.patch("speakersync.audio.shutil.which", return_value=None):
        with pytest.raises(PactlNotFoundError) as excinfo:
            audio.list_sinks()

    assert "pulseaudio-utils" in (excinfo.value.remediation or "")


def test_get_default_sink_reads_pactl_info():
    info = "Server Name: PulseAudio (on PipeWire 1.0.5)\nDefault Sink: alsa_output.analog-stereo\n"
    with mock.patch("subprocess.run", fake_run(info)):
        assert audio.get_default_sink() == "alsa_output.analog-stereo"


# Verbatim from `pactl info` on Ubuntu 24.04 running PipeWire 1.0.5.
PIPEWIRE_INFO = """Server String: /run/user/1000/pulse/native
Library Protocol Version: 35
Server Protocol Version: 35
Server Name: PulseAudio (on PipeWire 1.0.5)
Server Version: 15.0.0
Default Sink: alsa_output.pci-0000_00_1f.3.analog-stereo
"""

PULSEAUDIO_INFO = """Server Name: pulseaudio
Server Version: 16.1
Default Sink: alsa_output.pci-0000_00_1f.3.analog-stereo
"""


def test_pipewire_is_detected_despite_announcing_itself_as_pulseaudio():
    """pipewire-pulse reports "PulseAudio (on PipeWire ...)".

    A substring search for PulseAudio matches first and misclassifies every
    PipeWire machine, so the PipeWire test has to come first.
    """
    info = audio.parse_server_info(PIPEWIRE_INFO)

    assert info.kind == audio.SERVER_PIPEWIRE
    assert info.is_pipewire


def test_genuine_pulseaudio_is_still_detected():
    info = audio.parse_server_info(PULSEAUDIO_INFO)

    assert info.kind == audio.SERVER_PULSEAUDIO
    assert not info.is_pipewire


def test_pipewire_version_comes_from_the_parenthetical():
    info = audio.parse_server_info(PIPEWIRE_INFO)

    assert info.pipewire_version == "1.0.5"


def test_server_version_field_is_the_emulated_protocol_not_pipewires():
    """15.0.0 is the PulseAudio protocol version, not PipeWire 1.0.5."""
    info = audio.parse_server_info(PIPEWIRE_INFO)

    assert info.protocol_version == "15.0.0"
    assert info.protocol_version != info.pipewire_version


def test_pulseaudio_reports_no_pipewire_version():
    assert audio.parse_server_info(PULSEAUDIO_INFO).pipewire_version == ""


def test_unrecognised_server_is_not_guessed_at():
    info = audio.parse_server_info("Server Name: something else\n")

    assert info.kind == audio.SERVER_UNKNOWN


def test_server_info_survives_missing_fields():
    info = audio.parse_server_info("")

    assert info.kind == audio.SERVER_UNKNOWN
    assert info.default_sink == ""


def test_server_info_reads_default_sink():
    info = audio.parse_server_info(PIPEWIRE_INFO)

    assert info.default_sink == "alsa_output.pci-0000_00_1f.3.analog-stereo"


def test_format_load_module_command():
    assert audio.format_load_module_command(
        "module-loopback", source="speakersync.monitor", latency_msec=200
    ) == "pactl load-module module-loopback source=speakersync.monitor latency_msec=200"


MODULES_SHORT = (
    "536870913\tmodule-null-sink\tsink_name=speakersync\n"
    "536870914\tmodule-loopback\tsource=speakersync.monitor\n"
    "\n"
    "malformed-row-without-index\n"
)


def test_parse_module_indices_reads_the_first_field():
    assert audio.parse_module_indices(MODULES_SHORT) == {536870913, 536870914}


def test_parse_module_indices_ignores_malformed_rows():
    assert audio.parse_module_indices("not-a-number\tx\n\n") == set()


def test_list_module_indices_queries_pactl():
    runner = fake_run(MODULES_SHORT)
    with mock.patch("subprocess.run", runner):
        indices = audio.list_module_indices()

    assert indices == {536870913, 536870914}
    assert runner.call_args[0][0] == ["pactl", "list", "short", "modules"]
