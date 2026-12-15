"""Doctor checks.

`is_root` wraps os.geteuid so these tests can patch the concept rather than a
platform-specific symbol, keeping the production path Linux-only per the spec.
"""

from __future__ import annotations

from contextlib import ExitStack
from unittest import mock

from speakersync import audio, doctor
from speakersync.errors import PactlCommandError, PactlNotFoundError

BTK10 = "bluez_output.55_A1_73_84_EE_6F.1"
BUDS = "bluez_output.28_52_E0_30_FA_02.1"
WIRED = "alsa_output.pci-0000_00_1f.3.analog-stereo"
ONE_ADAPTER = {"55_A1_73_84_EE_6F": "hci0", "28_52_E0_30_FA_02": "hci0"}
TWO_ADAPTERS = {"55_A1_73_84_EE_6F": "hci0", "28_52_E0_30_FA_02": "hci1"}

PIPEWIRE_INFO = audio.ServerInfo(
    server_name="PulseAudio (on PipeWire 1.0.5)",
    kind=audio.SERVER_PIPEWIRE,
    pipewire_version="1.0.5",
    protocol_version="15.0.0",
    default_sink=WIRED,
)


def test_running_as_root_fails_with_the_xdg_runtime_fix():
    with mock.patch.object(doctor, "is_root", return_value=True):
        check = doctor.check_root()

    assert check.status == doctor.FAIL
    assert "XDG_RUNTIME_DIR=/run/user/$(id -u)" in check.remediation


def test_running_unprivileged_passes():
    with mock.patch.object(doctor, "is_root", return_value=False):
        assert doctor.check_root().status == doctor.PASS


def test_missing_pactl_names_the_package():
    with mock.patch.object(doctor.shutil, "which", return_value=None):
        check = doctor.check_pactl()

    assert check.status == doctor.FAIL
    assert "pulseaudio-utils" in check.remediation


def test_pactl_remediation_explains_it_does_not_replace_pipewire():
    """The package name alarms anyone running PipeWire."""
    with mock.patch.object(doctor.shutil, "which", return_value=None):
        assert "does not replace pipewire-pulse" in doctor.check_pactl().remediation


def test_pipewire_behind_the_pulseaudio_interface_is_reported_as_pipewire():
    with mock.patch.object(audio, "server_info", return_value=PIPEWIRE_INFO):
        check = doctor.check_server()

    assert check.status == doctor.PASS
    assert "PipeWire 1.0.5" in check.detail


def test_genuine_pulseaudio_is_reported_as_pulseaudio():
    info = audio.ServerInfo(server_name="pulseaudio", kind=audio.SERVER_PULSEAUDIO)
    with mock.patch.object(audio, "server_info", return_value=info):
        check = doctor.check_server()

    assert check.status == doctor.PASS
    assert "PulseAudio" in check.detail


def test_unreachable_server_fails_and_keeps_the_underlying_remediation():
    error = PactlCommandError(["info"], "Connection refused")
    with mock.patch.object(audio, "server_info", side_effect=error):
        check = doctor.check_server()

    assert check.status == doctor.FAIL
    assert "Connection refused" in check.detail
    assert check.remediation


def test_unrecognised_server_warns_rather_than_failing():
    info = audio.ServerInfo(server_name="something else", kind=audio.SERVER_UNKNOWN)
    with mock.patch.object(audio, "server_info", return_value=info):
        assert doctor.check_server().status == doctor.WARN


def test_missing_calibration_extras_only_warns():
    """Routing must work without them, so this can never fail the command."""
    with mock.patch.object(doctor, "_import_error", return_value="No module named 'numpy'"):
        check = doctor.check_calibration_extras()

    assert check.status == doctor.WARN
    assert "calibration" in check.remediation


def test_portaudio_import_failure_recommends_both_system_packages():
    """sounddevice raises at import when the C library is absent.

    It names both packages because installing only libportaudio2 gets the
    import working and then finds no capture device, which is the state this
    project actually hit.
    """

    def missing_portaudio(module: str) -> str:
        return "PortAudio library not found" if module == "sounddevice" else ""

    with mock.patch.object(doctor, "_import_error", side_effect=missing_portaudio):
        check = doctor.check_calibration_extras()

    assert check.status == doctor.WARN
    assert "libportaudio2" in (check.remediation or "")
    assert "libasound2-plugins" in (check.remediation or "")


def test_absent_extras_name_the_system_packages_too():
    """Installing the Python packages alone is not enough to record."""
    with mock.patch.object(doctor, "_import_error", return_value="No module named 'numpy'"):
        check = doctor.check_calibration_extras()

    assert "pipx install" in (check.remediation or "")
    assert "libasound2-plugins" in (check.remediation or "")


def test_present_calibration_extras_pass():
    with (
        mock.patch.object(doctor, "_import_error", return_value=""),
        mock.patch.object(doctor, "_input_device_count", return_value=1),
    ):
        check = doctor.check_calibration_extras()

    assert check.status == doctor.PASS
    assert "1 capture device" in check.detail


def test_importable_extras_with_no_capture_device_warn():
    """Found on a real system: sounddevice imported fine and saw nothing.

    libportaudio2 alone is enough to import. Recording also needs the
    ALSA-to-PulseAudio bridge, and without it rec() fails with a PortAudio
    error that says nothing about what to install. Reporting PASS here sends
    the user to calibrate and let it break there.
    """
    with (
        mock.patch.object(doctor, "_import_error", return_value=""),
        mock.patch.object(doctor, "_input_device_count", return_value=0),
    ):
        check = doctor.check_calibration_extras()

    assert check.status == doctor.WARN
    assert "no capture device" in check.detail
    assert "libasound2-plugins" in check.remediation


def test_a_failing_input_probe_never_breaks_doctor():
    """The probe is advisory, so an exception in it must not escape."""
    with mock.patch.object(
        doctor.calibration, "count_input_devices", side_effect=RuntimeError("portaudio")
    ):
        assert doctor._input_device_count() == 0


def test_adapters_are_counted_and_named():
    check = doctor.check_adapters(["hci0", "hci1"])

    assert check.status == doctor.PASS
    assert "2 present" in check.detail
    assert "hci0, hci1" in check.detail


def test_no_adapters_warns_without_failing():
    assert doctor.check_adapters([]).status == doctor.WARN


def test_no_bluetooth_sinks_passes():
    checks = doctor.check_bluetooth_sinks([], {}, {})

    assert [c.status for c in checks] == [doctor.PASS]


def test_each_sink_reports_its_adapter_and_codec():
    checks = doctor.check_bluetooth_sinks([BTK10], ONE_ADAPTER, {BTK10: "sbc"})

    assert "hci0" in checks[0].detail
    assert "sbc" in checks[0].detail


def test_sink_with_unknown_adapter_and_codec_still_reports():
    checks = doctor.check_bluetooth_sinks([BTK10], {}, {})

    assert "adapter unknown" in checks[0].detail
    assert "codec unknown" in checks[0].detail


def test_two_sinks_on_separate_adapters_do_not_warn():
    checks = doctor.check_bluetooth_sinks([BTK10, BUDS], TWO_ADAPTERS, {})

    assert all(c.status == doctor.PASS for c in checks)


def test_two_sinks_on_one_adapter_warn_about_bandwidth():
    checks = doctor.check_bluetooth_sinks([BTK10, BUDS], ONE_ADAPTER, {})
    bandwidth = [c for c in checks if c.name == "bluetooth bandwidth"]

    assert bandwidth[0].status == doctor.WARN
    assert "adapter hci0" in bandwidth[0].detail


def test_high_bitrate_pair_recommends_the_sbc_config():
    """The configuration observed on hardware: two sbc_xq streams on hci0."""
    codecs = {BTK10: "sbc_xq", BUDS: "sbc_xq"}

    checks = doctor.check_bluetooth_sinks([BTK10, BUDS], ONE_ADAPTER, codecs)
    bandwidth = [c for c in checks if c.name == "bluetooth bandwidth"][0]

    assert bandwidth.status == doctor.WARN
    assert "sbc_xq" in bandwidth.detail
    assert "bluez5.codecs = [ sbc ]" in bandwidth.remediation


def test_low_bitrate_pair_warns_without_the_codec_advice():
    checks = doctor.check_bluetooth_sinks([BTK10, BUDS], ONE_ADAPTER, {BTK10: "sbc", BUDS: "aac"})
    bandwidth = [c for c in checks if c.name == "bluetooth bandwidth"][0]

    assert bandwidth.status == doctor.WARN
    assert "bluez5.codecs" not in bandwidth.remediation


def test_wifi_check_only_warns_when_streams_actually_contend():
    assert doctor.check_wifi_band(True, 2).status == doctor.WARN
    assert doctor.check_wifi_band(True, 1).status == doctor.PASS
    assert doctor.check_wifi_band(False, 2).status == doctor.PASS
    assert doctor.check_wifi_band(None, 2).status == doctor.PASS


def test_missing_pactl_skips_the_checks_that_depend_on_it():
    """One cause, not a cascade of symptoms."""
    with (
        mock.patch.object(doctor, "is_root", return_value=False),
        mock.patch.object(doctor.shutil, "which", return_value=None),
    ):
        checks = doctor.collect_checks()

    assert [c.name for c in checks] == ["privileges", "pactl", "sound server"]
    assert "skipped" in checks[-1].detail


def test_format_check_indents_multiline_remediation():
    check = doctor.Check("x", doctor.FAIL, "broke", "line one\nline two")

    lines = doctor.format_check(check).splitlines()

    assert lines[0] == "[fail] x: broke"
    assert lines[1].endswith("fix: line one")
    assert lines[2].strip() == "line two"


def _known_good_environment() -> list:
    """The reference machine: PipeWire 1.0.5, one adapter, one speaker, no root."""
    return [
        mock.patch.object(doctor, "is_root", return_value=False),
        mock.patch.object(doctor.shutil, "which", return_value="/usr/bin/pactl"),
        mock.patch.object(audio, "server_info", return_value=PIPEWIRE_INFO),
        mock.patch.object(
            audio,
            "list_sinks",
            return_value=[audio.Sink(index="1", name=BTK10), audio.Sink(index="2", name=WIRED)],
        ),
        mock.patch.object(doctor.bluetooth, "device_adapters", return_value=ONE_ADAPTER),
        mock.patch.object(doctor.bluetooth, "list_adapters", return_value=["hci0"]),
        mock.patch.object(doctor.bluetooth, "sink_codecs", return_value={BTK10: "sbc"}),
        mock.patch.object(doctor.bluetooth, "wifi_on_24ghz", return_value=None),
        mock.patch.object(doctor, "_import_error", return_value=""),
        # A laptop has a built-in microphone, so PortAudio sees one input.
        mock.patch.object(doctor, "_input_device_count", return_value=1),
    ]


def test_known_good_machine_reports_no_failures(capsys):
    """If doctor flags a problem on the reference configuration, doctor is wrong."""
    with ExitStack() as stack:
        for patch in _known_good_environment():
            stack.enter_context(patch)
        checks = doctor.collect_checks()
        exit_code = doctor.run_checks()

    assert [c for c in checks if c.status == doctor.FAIL] == []
    assert exit_code == 0
    assert "All checks passed." in capsys.readouterr().out


def test_root_makes_doctor_exit_non_zero(capsys):
    with ExitStack() as stack:
        for patch in _known_good_environment():
            stack.enter_context(patch)
        stack.enter_context(mock.patch.object(doctor, "is_root", return_value=True))
        exit_code = doctor.run_checks()

    assert exit_code == 1
    assert "must be fixed" in capsys.readouterr().out


def test_pactl_not_found_error_carries_the_install_hint():
    assert "pulseaudio-utils" in (PactlNotFoundError().remediation or "")


def test_missing_paplay_warns_because_only_calibration_needs_it():
    """Routing works without it, so this must not fail the command."""
    def which(name):
        return None if name == "paplay" else f"/usr/bin/{name}"

    with mock.patch.object(doctor.shutil, "which", side_effect=which):
        check = doctor.check_paplay()

    assert check.status == doctor.WARN
    assert "pulseaudio-utils" in check.remediation
    assert "calibration" in check.detail


def test_present_paplay_passes():
    with mock.patch.object(doctor.shutil, "which", return_value="/usr/bin/paplay"):
        assert doctor.check_paplay().status == doctor.PASS
