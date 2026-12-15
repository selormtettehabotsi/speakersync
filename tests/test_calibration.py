"""Calibration maths, tested without hardware.

The correlation tests inject a known delay into a synthetic signal and assert
it comes back out, which exercises the arithmetic that no amount of listening
can verify. Anything needing numpy or scipy skips when the calibration extra
is absent, so the suite still passes on a routing-only install.
"""

from __future__ import annotations

from argparse import Namespace
from unittest import mock

import pytest

from speakersync import calibration
from speakersync.errors import CalibrationError

np = pytest.importorskip("numpy", reason="calibration extra not installed")
pytest.importorskip("scipy", reason="calibration extra not installed")

SR = calibration.SAMPLE_RATE


def delayed_capture(chirp, delay_samples: int, total_samples: int, noise: float = 0.0):
    """Place the chirp at a known offset inside a longer buffer."""
    buffer = np.zeros(total_samples, dtype=np.float64)
    buffer[delay_samples : delay_samples + chirp.size] = chirp
    if noise:
        rng = np.random.default_rng(seed=1234)
        buffer += rng.normal(0.0, noise, total_samples)
    return buffer


def test_chirp_has_the_specified_length_and_rate():
    chirp = calibration.generate_chirp()

    assert chirp.size == int(SR * calibration.CHIRP_DURATION_S)
    assert chirp.size == 1920


def test_chirp_fades_in_and_out_so_it_does_not_click():
    chirp = calibration.generate_chirp()

    assert abs(float(chirp[0])) < 1e-6
    assert abs(float(chirp[-1])) < 0.05
    assert float(np.max(np.abs(chirp))) > 0.5


def test_chirp_sweeps_upward_in_frequency():
    """First half should hold lower frequencies than the second."""
    chirp = calibration.generate_chirp()
    half = chirp.size // 2

    def dominant_hz(segment):
        spectrum = np.abs(np.fft.rfft(segment))
        return float(np.fft.rfftfreq(segment.size, 1 / SR)[int(np.argmax(spectrum))])

    assert dominant_hz(chirp[:half]) < dominant_hz(chirp[half:])


def test_correlation_recovers_a_known_delay_exactly():
    """The acceptance criterion for M3: within one sample."""
    chirp = calibration.generate_chirp()
    injected = 8_640  # 180ms at 48kHz, the hardware reference offset
    capture = delayed_capture(chirp, injected, SR)

    recovered = calibration.lag_samples(capture, chirp)

    assert abs(recovered - injected) <= 1


@pytest.mark.parametrize("injected", [0, 1, 480, 4_800, 9_600, 24_000])
def test_correlation_recovers_delays_across_the_range(injected):
    chirp = calibration.generate_chirp()
    capture = delayed_capture(chirp, injected, SR + chirp.size)

    assert abs(calibration.lag_samples(capture, chirp) - injected) <= 1


def test_correlation_survives_noise():
    """A quiet room is not a silent one."""
    chirp = calibration.generate_chirp()
    injected = 8_640
    capture = delayed_capture(chirp, injected, SR, noise=0.05)

    assert abs(calibration.lag_samples(capture, chirp) - injected) <= 1


def test_lag_ms_converts_samples_correctly():
    chirp = calibration.generate_chirp()
    capture = delayed_capture(chirp, 8_640, SR)

    assert calibration.lag_ms(capture, chirp, SR) == pytest.approx(180.0, abs=0.05)


def test_lag_ms_scales_with_sample_rate():
    """Pins the conversion: a result near 40 or 400 instead of 180 means this."""
    assert calibration.lag_ms(np.array([0, 0, 1.0]), np.array([1.0]), 48_000) == pytest.approx(
        2 * 1000 / 48_000
    )


def test_empty_signal_fails_with_remediation():
    with pytest.raises(CalibrationError) as excinfo:
        calibration.lag_samples(np.array([]), np.array([1.0]))

    assert excinfo.value.remediation


def test_slowest_device_gets_zero_and_faster_ones_wait():
    """Bluetooth lags, so the wired output is the one that must be delayed."""
    offsets = calibration.normalise_offsets([180.0, 0.0])

    assert offsets == [0.0, 180.0]


def test_normalise_handles_three_devices():
    assert calibration.normalise_offsets([200.0, 50.0, 180.0]) == [0.0, 150.0, 20.0]


def test_normalise_of_identical_lags_is_all_zero():
    assert calibration.normalise_offsets([120.0, 120.0]) == [0.0, 0.0]


def test_normalise_of_nothing_is_nothing():
    assert calibration.normalise_offsets([]) == []


def test_implausible_offset_is_rejected_rather_than_saved():
    with pytest.raises(CalibrationError) as excinfo:
        calibration.validate_offsets(["bluez_output.x"], [900.0])

    assert "900ms" in excinfo.value.message
    assert "failed capture" in (excinfo.value.remediation or "")


def test_offset_at_the_boundary_is_accepted():
    calibration.validate_offsets(["a", "b"], [0.0, 500.0])


def test_nan_offset_is_rejected():
    with pytest.raises(CalibrationError):
        calibration.validate_offsets(["a"], [float("nan")])


def test_measure_offsets_takes_the_median_of_repeats():
    """One bad capture out of five must not move the answer."""
    lags = iter([180.0, 181.0, 20.0, 179.0, 180.0])

    with (
        mock.patch.object(calibration, "lag_ms", side_effect=lambda *a, **k: next(lags)),
        mock.patch.object(calibration, "_require", side_effect=_fake_require),
        mock.patch.object(calibration, "_play_to_sink") as play,
    ):
        median = calibration.measure_sink_lag_ms("sink", calibration.generate_chirp())

    assert median == 180.0
    assert play.call_count == 5


def _fake_require(module: str):
    """numpy and scipy are real here; only sounddevice is stubbed out."""
    if module == "sounddevice":
        return mock.Mock(rec=mock.Mock(return_value=np.zeros((SR, 1))), wait=mock.Mock())
    return __import__(module)


def test_measure_offsets_rejects_an_empty_sink_list():
    with pytest.raises(CalibrationError) as excinfo:
        calibration.measure_offsets([])

    assert excinfo.value.remediation


def test_missing_sounddevice_fails_with_an_actionable_message():
    """Routing-only installs must get a fix, not an ImportError traceback."""
    with mock.patch.dict("sys.modules", {"sounddevice": None}):
        with pytest.raises(CalibrationError) as excinfo:
            calibration._require("sounddevice")

    assert "libportaudio2" in (excinfo.value.remediation or "")
    assert "calibration" in (excinfo.value.remediation or "")


def test_missing_paplay_fails_with_the_package_name(tmp_path):
    with mock.patch.object(calibration.shutil, "which", return_value=None):
        with pytest.raises(CalibrationError) as excinfo:
            calibration._play_to_sink(tmp_path / "chirp.wav", "sink")

    assert "pulseaudio-utils" in (excinfo.value.remediation or "")


def test_playback_failure_names_the_sink(tmp_path):
    failed = mock.Mock(returncode=1, stderr="No such sink")

    with (
        mock.patch.object(calibration.shutil, "which", return_value="/usr/bin/paplay"),
        mock.patch.object(calibration.subprocess, "run", return_value=failed),
    ):
        with pytest.raises(CalibrationError) as excinfo:
            calibration._play_to_sink(tmp_path / "chirp.wav", "bluez_output.x")

    assert "bluez_output.x" in excinfo.value.message


def test_playback_targets_the_named_sink_directly(tmp_path):
    """Measurement must bypass the virtual sink, or every device reads the same."""
    ok = mock.Mock(returncode=0, stderr="")

    with (
        mock.patch.object(calibration.shutil, "which", return_value="/usr/bin/paplay"),
        mock.patch.object(calibration.subprocess, "run", return_value=ok) as run,
    ):
        calibration._play_to_sink(tmp_path / "chirp.wav", "bluez_output.x")

    assert run.call_args[0][0][:3] == ["paplay", "--device", "bluez_output.x"]


def test_written_wav_round_trips_at_the_right_rate(tmp_path):
    import wave

    path = tmp_path / "chirp.wav"
    calibration._write_wav(path, calibration.generate_chirp(), SR)

    with wave.open(str(path), "rb") as handle:
        assert handle.getframerate() == SR
        assert handle.getnchannels() == 1
        assert handle.getnframes() == 1920


def test_end_to_end_recovers_the_reference_offset():
    """A full measure_offsets run against synthetic captures.

    The Bluetooth sink lags 180ms behind the wired one, so the wired sink is
    the one that must wait. This is the hardware reference case from the spec.
    """
    chirp = calibration.generate_chirp()
    base = 2_400  # shared microphone and playback-path latency, which cancels
    captures = {
        "bluez_output.x": delayed_capture(chirp, base + 8_640, SR),
        "alsa_output.y": delayed_capture(chirp, base, SR),
    }

    def fake_measure(sink, chirp_arg, **kwargs):
        return calibration.lag_ms(captures[sink], chirp_arg, SR)

    with mock.patch.object(calibration, "measure_sink_lag_ms", side_effect=fake_measure):
        offsets = calibration.measure_offsets(["bluez_output.x", "alsa_output.y"])

    assert offsets[0] == 0.0
    assert offsets[1] == pytest.approx(180.0, abs=0.1)


def test_apply_rejects_calibrate_with_explicit_delays():
    """Two sources of truth for the same numbers is a user error, not a merge."""
    from speakersync import cli
    from speakersync.errors import SpeakerSyncError

    args = Namespace(sinks=["a", "b"], delays=[0.0, 180.0], calibrate=True)

    with pytest.raises(SpeakerSyncError) as excinfo:
        cli.cmd_apply(args)

    assert excinfo.value.remediation


def test_apply_calibrate_marks_the_profile_as_calibrated(tmp_path, monkeypatch):
    from speakersync import cli, profiles

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    args = Namespace(
        sinks=["bluez_output.x", "alsa_output.y"],
        delays=None,
        calibrate=True,
        base_latency=None,
        dry_run=False,
        allow_missing=False,
        name="desk",
    )

    with (
        mock.patch.object(cli.calibration, "measure_offsets", return_value=[0.0, 180.0]),
        mock.patch.object(cli, "_run_route", return_value=mock.Mock()),
    ):
        cli.cmd_apply(args)

    saved = profiles.get_profile("desk")
    assert saved.is_calibrated
    assert saved.delays == [0.0, 180.0]


def test_calibrate_command_updates_an_existing_profile(tmp_path, monkeypatch, capsys):
    from speakersync import cli, profiles

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    profiles.save_profile(
        profiles.Profile(
            name="desk",
            sinks=["bluez_output.x", "alsa_output.y"],
            delays=[0.0, 150.0],
        )
    )

    with mock.patch.object(cli.calibration, "measure_offsets", return_value=[0.0, 182.5]):
        cli.cmd_calibrate(Namespace(name="desk", apply=False))

    updated = profiles.get_profile("desk")
    assert updated.delays == [0.0, 182.5]
    assert updated.is_calibrated
    assert "+150ms -> +182.5ms" in capsys.readouterr().out


def test_calibrate_preserves_a_saved_base_latency(tmp_path, monkeypatch):
    from speakersync import cli, profiles

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    profiles.save_profile(
        profiles.Profile(name="desk", sinks=["a"], delays=[0.0], base_latency_ms=120.0)
    )

    with mock.patch.object(cli.calibration, "measure_offsets", return_value=[0.0]):
        cli.cmd_calibrate(Namespace(name="desk", apply=False))

    assert profiles.get_profile("desk").base_latency_ms == 120.0
