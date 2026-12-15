"""Latency calibration by chirp and cross-correlation.

Only the *relative* offset between devices matters, so microphone latency and
the acoustic path cancel out provided the microphone does not move between
measurements. Sound travels roughly 1ms per 34cm, negligible against
Bluetooth's typical 150 to 200ms.

`numpy`, `scipy`, and `sounddevice` are imported lazily here so that routing
keeps working on an install that has none of them.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import wave
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

from .errors import CalibrationError

# Arrays are typed as Any rather than numpy.ndarray on purpose: importing numpy
# for typing would make it a hard dependency of this module's import, and the
# whole point is that routing works without it.

SAMPLE_RATE = 48_000
CHIRP_START_HZ = 500.0
CHIRP_END_HZ = 8_000.0
CHIRP_DURATION_S = 0.040
FADE_S = 0.004
REPEATS = 5
CAPTURE_DURATION_S = 1.0

# An offset outside this range is not a measurement, it is a failed capture.
MIN_PLAUSIBLE_OFFSET_MS = 0.0
MAX_PLAUSIBLE_OFFSET_MS = 500.0

class Measurement(NamedTuple):
    """One sink's measured lag, with how many captures stood behind it."""

    lag_ms: float
    kept: int
    discarded: int


# How far a correlation peak must stand above the background to count as a
# detection. The figure is a ratio, so it does not move with microphone gain.
# Measured: noise with no chirp in it scores 5.9 to 7.8 at every level tried,
# a chirp at the edge of audibility scores 43 and up, and a clean one scores in
# the hundreds. 20 sits in the empty space between the two.
MIN_PEAK_PROMINENCE = 20.0

_EXTRAS_REMEDIATION = (
    "Install the calibration extra: pipx install '.[calibration]' "
    "(or pip install '.[calibration]' in a venv). sounddevice also needs two "
    "system packages: sudo apt install libportaudio2 libasound2-plugins "
    "(the first to import, the second to reach the sound server)"
)


def _require(module: str) -> Any:
    try:
        return __import__(module)
    except Exception as exc:
        raise CalibrationError(
            f"Calibration needs {module}, which could not be imported: {exc}",
            remediation=_EXTRAS_REMEDIATION,
        ) from exc


def generate_chirp(
    sample_rate: int = SAMPLE_RATE,
    duration_s: float = CHIRP_DURATION_S,
    start_hz: float = CHIRP_START_HZ,
    end_hz: float = CHIRP_END_HZ,
    fade_s: float = FADE_S,
) -> Any:
    """A linear sweep with short fades so it does not click."""
    numpy = _require("numpy")

    count = int(round(sample_rate * duration_s))
    t = numpy.arange(count, dtype=numpy.float64) / sample_rate
    # Linear sweep: instantaneous frequency rises from start_hz to end_hz, so
    # the phase is the integral of that, hence the t-squared term.
    rate = (end_hz - start_hz) / duration_s
    signal = numpy.sin(2 * numpy.pi * (start_hz * t + 0.5 * rate * t * t))

    fade = int(round(sample_rate * fade_s))
    if fade > 0 and 2 * fade <= count:
        ramp = numpy.linspace(0.0, 1.0, fade, endpoint=False)
        signal[:fade] *= ramp
        signal[count - fade :] *= ramp[::-1]
    return signal.astype(numpy.float32)


def _lag_and_prominence(recording: Any, reference: Any) -> tuple[int, float]:
    """Offset of `reference` within `recording`, plus how distinct the peak is.

    scipy.signal.correlate in "full" mode indexes from -(len(reference) - 1),
    so the peak index is shifted back by that to give a lag in samples.
    """
    numpy = _require("numpy")
    _require("scipy")
    from scipy import signal as scipy_signal

    rec = numpy.asarray(recording, dtype=numpy.float64).reshape(-1)
    ref = numpy.asarray(reference, dtype=numpy.float64).reshape(-1)
    if rec.size == 0 or ref.size == 0:
        raise CalibrationError(
            "Cannot correlate an empty signal",
            remediation="Check that the input device is capturing: run 'speakersync doctor'.",
        )

    correlation = numpy.abs(scipy_signal.correlate(rec, ref, mode="full"))
    peak = int(numpy.argmax(correlation))
    background = float(numpy.median(correlation))
    # A flat correlation means digital silence reached the correlator: no
    # signal, so no detection. Scoring that as infinitely prominent would let
    # a capture of nothing through on the strength of having no background.
    prominence = float(correlation[peak] / background) if background > 0 else 0.0
    return peak - (int(ref.size) - 1), prominence


def lag_samples(recording: Any, reference: Any) -> int:
    """Offset of `reference` within `recording`, by correlation peak."""
    return _lag_and_prominence(recording, reference)[0]


def lag_ms(recording: Any, reference: Any, sample_rate: int = SAMPLE_RATE) -> float:
    return lag_samples(recording, reference) * 1000.0 / sample_rate


def _usable(lag: int, prominence: float) -> bool:
    """Reject a measurement that cannot be a real arrival.

    A negative lag means the correlation peaked before the chirp could have
    been emitted, which happens when the capture missed it entirely: the peak
    lands at index 0 and the lag comes out at exactly minus the chirp length.
    Observed on a real stack, where it was silently averaged into the median.
    """
    return lag >= 0 and prominence >= MIN_PEAK_PROMINENCE


def normalise_offsets(lags_ms: list[float]) -> list[float]:
    """Turn measured lags into per-device delays.

    The slowest device is already as late as it gets, so it waits for nobody
    and receives 0. Every faster device is delayed by the difference, which is
    what makes them line up.
    """
    if not lags_ms:
        return []
    slowest = max(lags_ms)
    return [slowest - lag for lag in lags_ms]


def validate_offsets(sinks: list[str], offsets: list[float]) -> None:
    for sink, offset in zip(sinks, offsets, strict=True):
        if offset != offset:  # NaN
            raise CalibrationError(
                f"Calibration produced no usable measurement for {sink}",
                remediation=(
                    "Check the microphone is capturing and the room is quiet, "
                    "then run calibration again."
                ),
            )
        if not MIN_PLAUSIBLE_OFFSET_MS <= offset <= MAX_PLAUSIBLE_OFFSET_MS:
            raise CalibrationError(
                f"Measured offset for {sink} is {offset:.0f}ms, outside the plausible "
                f"{MIN_PLAUSIBLE_OFFSET_MS:.0f} to {MAX_PLAUSIBLE_OFFSET_MS:.0f}ms range",
                remediation=(
                    "This is a failed capture, not a real latency. Raise the playback "
                    "volume, keep the room quiet and the laptop still, then run "
                    "calibration again."
                ),
            )


def _write_wav(path: Path, signal: Any, sample_rate: int = SAMPLE_RATE) -> None:
    """Write the chirp for paplay. The stdlib covers this, so no extra dependency."""
    numpy = _require("numpy")

    clipped = numpy.clip(numpy.asarray(signal, dtype=numpy.float64), -1.0, 1.0)
    pcm = (clipped * 32767).astype(numpy.int16)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(pcm.tobytes())


def _play_to_sink(wav_path: Path, sink: str) -> None:
    """Play straight at one sink, bypassing the virtual sink entirely.

    paplay targets a sink by name, which is what makes per-device measurement
    possible; sounddevice plays to whatever the default output is.
    """
    if shutil.which("paplay") is None:
        raise CalibrationError(
            "paplay was not found on PATH",
            remediation="Install it with: sudo apt install pulseaudio-utils",
        )
    result = subprocess.run(
        ["paplay", "--device", sink, str(wav_path)],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise CalibrationError(
            f"Could not play the chirp to {sink}: {result.stderr.strip()}",
            remediation="Confirm the sink is connected with 'speakersync devices'.",
        )


NO_INPUT_REMEDIATION = (
    "PortAudio can see no capture device. On a desktop Ubuntu this usually "
    "means the ALSA-to-PulseAudio bridge is missing: sudo apt install "
    "libasound2-plugins. Confirm a source exists with: pactl list short sources"
)


def count_input_devices() -> int:
    """How many capture devices PortAudio can see.

    sounddevice imports cleanly with libportaudio2 alone, then finds nothing to
    record from when the ALSA-to-PulseAudio bridge is absent. Observed on a
    real system, where it surfaced as a PortAudio error from inside rec().
    """
    sounddevice = _require("sounddevice")
    try:
        devices = sounddevice.query_devices()
    except Exception:  # noqa: BLE001 - any failure here means no usable input
        return 0
    return sum(1 for device in devices if int(device["max_input_channels"]) > 0)


def _require_input_device() -> None:
    if count_input_devices() == 0:
        raise CalibrationError(
            "No capture device is available to record the chirp",
            remediation=NO_INPUT_REMEDIATION,
        )


def measure_sink_lag_ms(
    sink: str,
    chirp: Any,
    repeats: int = REPEATS,
    sample_rate: int = SAMPLE_RATE,
    capture_s: float = CAPTURE_DURATION_S,
) -> Measurement:
    """Median of the usable captures. A single bad one must not skew the result."""
    numpy = _require("numpy")
    sounddevice = _require("sounddevice")
    _require_input_device()

    with tempfile.TemporaryDirectory(prefix="speakersync-") as tmp:
        wav_path = Path(tmp) / "chirp.wav"
        _write_wav(wav_path, chirp, sample_rate)

        lags: list[float] = []
        discarded = 0
        for _ in range(repeats):
            recording = sounddevice.rec(
                int(capture_s * sample_rate),
                samplerate=sample_rate,
                channels=1,
                dtype="float32",
            )
            _play_to_sink(wav_path, sink)
            sounddevice.wait()
            lag, prominence = _lag_and_prominence(recording, chirp)
            if not _usable(lag, prominence):
                discarded += 1
                continue
            lags.append(lag * 1000.0 / sample_rate)

    if not lags:
        raise CalibrationError(
            f"No usable capture of the chirp on {sink} after {repeats} attempts",
            remediation=(
                "The microphone is not picking the chirp up. Raise the playback "
                "volume, move the microphone nearer the speaker, keep the room "
                "quiet, then run calibration again."
            ),
        )
    return Measurement(
        lag_ms=float(numpy.median(lags)), kept=len(lags), discarded=discarded
    )


def measure_offsets(
    sinks: list[str],
    repeats: int = REPEATS,
    on_note: Callable[[str], None] | None = None,
) -> list[float]:
    """Measure each sink in turn and return per-device delays in milliseconds."""
    if not sinks:
        raise CalibrationError(
            "No sinks to calibrate",
            remediation="Pass at least one sink: speakersync apply --sinks NAME --calibrate",
        )

    note = on_note or (lambda _message: None)
    chirp = generate_chirp()
    measurements = [measure_sink_lag_ms(sink, chirp, repeats=repeats) for sink in sinks]
    for sink, measurement in zip(sinks, measurements, strict=True):
        if measurement.discarded:
            note(
                f"note: discarded {measurement.discarded} of "
                f"{measurement.discarded + measurement.kept} captures for {sink} "
                f"as unusable; measured from the remaining {measurement.kept}"
            )
    offsets = normalise_offsets([m.lag_ms for m in measurements])
    validate_offsets(sinks, offsets)
    return [round(offset, 1) for offset in offsets]
