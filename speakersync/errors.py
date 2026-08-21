from __future__ import annotations


class SpeakerSyncError(Exception):
    """Base error for all user-facing failures.

    Every instance carries a `remediation` string so the CLI can always tell
    the user what to do next, not just what went wrong.
    """

    def __init__(self, message: str, remediation: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.remediation = remediation


class PactlNotFoundError(SpeakerSyncError):
    def __init__(self) -> None:
        super().__init__(
            "pactl was not found on PATH",
            remediation="Install it with: sudo apt install pulseaudio-utils",
        )


class PactlCommandError(SpeakerSyncError):
    def __init__(self, args: list[str], stderr: str) -> None:
        self.args_ = args
        self.stderr = stderr
        super().__init__(
            f"pactl {' '.join(args)} failed: {stderr}",
            remediation="Run 'speakersync doctor' to check your audio environment.",
        )


class RoutingError(SpeakerSyncError):
    pass


class ProfileError(SpeakerSyncError):
    pass


class CalibrationError(SpeakerSyncError):
    pass
