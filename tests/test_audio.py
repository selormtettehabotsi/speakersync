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
        audio.unload_module(42)

    assert runner.call_args[0][0] == ["pactl", "unload-module", "42"]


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


def test_format_load_module_command():
    assert audio.format_load_module_command(
        "module-loopback", source="speakersync.monitor", latency_msec=200
    ) == "pactl load-module module-loopback source=speakersync.monitor latency_msec=200"
