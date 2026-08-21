from __future__ import annotations

from .errors import SpeakerSyncError


def run_checks() -> int:
    raise SpeakerSyncError(
        "The doctor command is not implemented yet",
        remediation="Check the environment by hand for now: run 'pactl info'.",
    )
