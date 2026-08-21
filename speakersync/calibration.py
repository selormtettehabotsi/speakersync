from __future__ import annotations

from .errors import CalibrationError


def measure_offsets(sinks: list[str]) -> list[float]:
    raise CalibrationError(
        "Calibration is not implemented yet",
        remediation=(
            "Pass measured offsets by hand for now: "
            "speakersync apply --sinks A B --delays 0 180"
        ),
    )
