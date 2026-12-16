from __future__ import annotations

import argparse
import shutil
import sys

from . import audio, bluetooth, calibration, doctor, persistence, profiles, routing
from .errors import SpeakerSyncError

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="speakersync",
        description=(
            "Route one audio stream to several outputs at once, with a "
            "per-device delay offset to align them."
        ),
    )
    from . import __version__

    parser.add_argument("--version", action="version", version=f"speakersync {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("devices", help="List available outputs with type labels")
    sub.add_parser("doctor", help="Check the environment and report problems")

    apply_parser = sub.add_parser("apply", help="Route audio to the named sinks")
    apply_parser.add_argument("--sinks", nargs="+", required=True, metavar="NAME")
    apply_parser.add_argument(
        "--delays",
        nargs="+",
        type=float,
        metavar="MS",
        help="Per-sink offsets in ms, in the same order as --sinks. Defaults to zeros.",
    )
    apply_parser.add_argument(
        "--calibrate",
        action="store_true",
        help="Measure the offsets instead of using --delays",
    )
    apply_parser.add_argument("--name", metavar="PROFILE", help="Save the result as a profile")
    apply_parser.add_argument(
        "--base-latency",
        type=float,
        metavar="MS",
        help=(
            "Loopback latency floor in ms, added to every offset. Defaults to "
            f"{routing.BASE_LATENCY_MS}, rising to {routing.CONTENDED_BASE_LATENCY_MS} "
            "when one Bluetooth adapter carries more than one stream."
        ),
    )
    apply_parser.add_argument(
        "--allow-missing",
        action="store_true",
        help="Route to the sinks that are connected and warn about the rest",
    )
    apply_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the pactl commands without running them",
    )

    load_parser = sub.add_parser("load", help="Apply a saved profile")
    load_parser.add_argument("name")
    load_parser.add_argument("--base-latency", type=float, metavar="MS")
    load_parser.add_argument(
        "--allow-missing",
        action="store_true",
        help="Route to the sinks that are connected and warn about the rest",
    )
    load_parser.add_argument("--dry-run", action="store_true")

    calibrate_parser = sub.add_parser(
        "calibrate", help="Re-measure the offsets for an existing profile"
    )
    calibrate_parser.add_argument("name")
    calibrate_parser.add_argument(
        "--apply",
        action="store_true",
        help="Apply the profile with the new offsets once measured",
    )

    watch_parser = sub.add_parser(
        "watch", help="Reapply a profile whenever its devices reconnect"
    )
    watch_parser.add_argument("name")
    watch_parser.add_argument(
        "--interval",
        type=float,
        default=persistence.DEFAULT_POLL_SECONDS,
        metavar="SECONDS",
        help="How long to wait between checks when no event arrives",
    )

    install_parser = sub.add_parser(
        "install-service", help="Write a systemd user unit that restores a profile on login"
    )
    install_parser.add_argument("name")
    install_parser.add_argument(
        "--enable", action="store_true", help="Enable and start the unit immediately"
    )

    sub.add_parser("uninstall-service", help="Remove the systemd user unit")
    # No --disable flag: removing the unit while systemd still has it enabled
    # strands a symlink in default.target.wants, so the stop-and-disable is
    # part of uninstalling rather than something to opt into.

    forget_parser = sub.add_parser("forget", help="Delete a saved profile")
    forget_parser.add_argument("name")

    sub.add_parser("profiles", help="List saved profiles")
    sub.add_parser("status", help="Show the active virtual sink, targets, and delays")
    sub.add_parser("stop", help="Tear down routing and restore normal output")

    return parser


def cmd_devices() -> int:
    sinks = audio.list_sinks()
    if not sinks:
        print("No outputs found. Check that a sound server is running.")
        return EXIT_OK
    mapping = bluetooth.device_adapters()
    width = max(len(s.name) for s in sinks)
    for sink in sinks:
        adapter = bluetooth.adapter_for_sink(sink.name, mapping)
        suffix = f"  {adapter}" if adapter else ""
        print(f"{sink.name:<{width}}  {sink.kind}{suffix}")
    return EXIT_OK


def _print_advisories(sinks: list[str]) -> None:
    for message in bluetooth.collect_advisories(sinks):
        print(f"warning: {message}", file=sys.stderr)


def _run_route(
    sinks: list[str],
    delays: list[float],
    override: float | None,
    dry_run: bool,
    name: str,
    offsets_source: str = profiles.OFFSETS_MANUAL,
    allow_missing: bool = False,
    from_saved_profile: bool = False,
) -> profiles.State | None:
    """Resolve the latency floor, then either print the plan or apply it."""
    floor = routing.resolve_base_latency(sinks, override)
    if dry_run:
        print(f"# base latency: {floor.base_ms:g}ms ({floor.reason})")
        for command in routing.plan(sinks, delays, floor.base_ms):
            print(command)
        _print_advisories(sinks)
        return None

    state = routing.apply(
        sinks,
        delays,
        base_ms=floor.base_ms,
        profile_name=name,
        offsets_source=offsets_source,
        allow_missing=allow_missing,
        from_saved_profile=from_saved_profile,
    )
    print(f"Routing to {len(state.sinks)} output(s) via '{state.virtual_sink}'.")
    for sink, delay in zip(state.sinks, state.delays, strict=True):
        print(f"  {sink}  +{delay:g}ms")
    print(f"Base latency: {floor.base_ms:g}ms ({floor.reason})")
    for sink in state.skipped_sinks:
        print(f"warning: skipped {sink}, which is not connected", file=sys.stderr)
    _print_advisories(state.sinks)
    return state


def _announce_calibration(sinks: list[str]) -> None:
    print(f"Measuring offsets for {len(sinks)} output(s). This plays a short chirp at each.")
    print("Keep the room quiet and the laptop still, and raise the volume enough to be heard.")


def cmd_apply(args: argparse.Namespace) -> int:
    if args.calibrate and args.delays is not None:
        raise SpeakerSyncError(
            "--calibrate and --delays cannot be used together",
            remediation="Drop --delays to measure the offsets, or drop --calibrate to use yours.",
        )

    if args.calibrate:
        _announce_calibration(args.sinks)
        delays = calibration.measure_offsets(args.sinks, on_note=print)
        offsets_source = profiles.OFFSETS_CALIBRATED
        for sink, delay in zip(args.sinks, delays, strict=True):
            print(f"  measured {sink}  +{delay:g}ms")
    else:
        delays = args.delays if args.delays is not None else [0.0] * len(args.sinks)
        offsets_source = profiles.OFFSETS_MANUAL

    state = _run_route(
        args.sinks,
        delays,
        args.base_latency,
        args.dry_run,
        args.name or "",
        offsets_source=offsets_source,
        allow_missing=args.allow_missing,
    )
    if state is not None and args.name:
        profiles.save_profile(
            profiles.Profile(
                name=args.name,
                sinks=list(args.sinks),
                delays=list(delays),
                base_latency_ms=args.base_latency,
                offsets_source=offsets_source,
            )
        )
        print(f"Saved profile '{args.name}'.")
    return EXIT_OK


def cmd_calibrate(args: argparse.Namespace) -> int:
    profile = profiles.get_profile(args.name)
    _announce_calibration(profile.sinks)

    delays = calibration.measure_offsets(profile.sinks, on_note=print)
    profiles.save_profile(
        profiles.Profile(
            name=profile.name,
            sinks=list(profile.sinks),
            delays=list(delays),
            base_latency_ms=profile.base_latency_ms,
            offsets_source=profiles.OFFSETS_CALIBRATED,
        )
    )
    print(f"Updated profile '{profile.name}':")
    for sink, old, new in zip(profile.sinks, profile.delays, delays, strict=True):
        print(f"  {sink}  +{old:g}ms -> +{new:g}ms")

    if args.apply:
        _run_route(
            profile.sinks,
            delays,
            profile.base_latency_ms,
            dry_run=False,
            name=profile.name,
            offsets_source=profiles.OFFSETS_CALIBRATED,
            from_saved_profile=True,
        )
    else:
        print(f"Apply it with: speakersync load {profile.name}")
    return EXIT_OK


def cmd_load(args: argparse.Namespace) -> int:
    profile = profiles.get_profile(args.name)
    override = args.base_latency if args.base_latency is not None else profile.base_latency_ms
    state = _run_route(
        profile.sinks,
        profile.delays,
        override,
        args.dry_run,
        profile.name,
        offsets_source=profile.offsets_source,
        allow_missing=args.allow_missing,
        from_saved_profile=True,
    )
    if state is not None:
        print(f"Applied profile '{profile.name}'.")
    return EXIT_OK


def cmd_profiles() -> int:
    saved = profiles.load_profiles()
    if not saved:
        print("No profiles saved yet. Create one with 'speakersync apply --sinks ... --name NAME'.")
        return EXIT_OK
    for name in sorted(saved):
        profile = saved[name]
        pairs = zip(profile.sinks, profile.delays, strict=True)
        targets = ", ".join(f"{sink} +{delay:g}ms" for sink, delay in pairs)
        print(f"{name}: {targets}")
    return EXIT_OK


def cmd_status() -> int:
    state = routing.status()
    if not state.module_indices:
        print("Not routing. Start with 'speakersync apply --sinks NAME [NAME ...]'.")
        return EXIT_OK
    print(f"Virtual sink: {state.virtual_sink}")
    if state.profile:
        print(f"Profile: {state.profile}")
    for sink, delay in zip(state.sinks, state.delays, strict=True):
        print(f"  {sink}  +{delay:g}ms")
    print(f"Base latency: {state.base_latency_ms:g}ms")
    for sink in state.skipped_sinks:
        print(f"  (skipped) {sink}  not connected when this route was applied")
    print(f"Modules: {', '.join(str(i) for i in state.module_indices)}")
    if not routing.route_is_live(state):
        print(
            "warning: some modules are no longer loaded, so this route is not fully active. "
            "Reapply it, or run 'speakersync stop' to clear the state."
        )
    if state.offsets_source == profiles.OFFSETS_CALIBRATED:
        # Only measured offsets drift against a device clock. Saying this about
        # hand-typed numbers is advice about a measurement nobody took.
        print(
            "Offsets were measured once and drift over time. "
            "Re-run calibration if they slip out of sync."
        )
    return EXIT_OK


def cmd_watch(args: argparse.Namespace) -> int:
    persistence.watch_profile(args.name, poll_seconds=args.interval)
    return EXIT_OK


def cmd_install_service(args: argparse.Namespace) -> int:
    path = persistence.install_unit(args.name)
    print(f"Wrote {path}")

    if not args.enable:
        print("Enable it with:")
        print("  systemctl --user daemon-reload")
        print(f"  systemctl --user enable --now {persistence.SERVICE_NAME}")
        return EXIT_OK

    for command in (("daemon-reload",), ("enable", "--now", persistence.SERVICE_NAME)):
        code, output = persistence.systemctl(*command)
        if code != 0:
            raise SpeakerSyncError(
                f"systemctl --user {' '.join(command)} failed: {output}",
                remediation=(
                    "Check the unit with: systemctl --user status "
                    f"{persistence.SERVICE_NAME}. On a headless login you may need: "
                    "loginctl enable-linger $USER"
                ),
            )
    print(f"Enabled and started {persistence.SERVICE_NAME}.")
    return EXIT_OK


def cmd_uninstall_service(_args: argparse.Namespace) -> int:
    path, problems = persistence.uninstall_unit()
    if path is None:
        print("No unit file installed.")
        return EXIT_OK
    for problem in problems:
        print(f"warning: {problem}", file=sys.stderr)
    print(f"Removed {path}")
    if shutil.which("systemctl") is None:
        print("systemctl was not found; remove any references to the unit by hand.")
    return EXIT_OK


def cmd_stop() -> int:
    state = routing.status()
    watched = state.profile or ""
    if not state.module_indices:
        # Still pause: a watcher may be about to route something.
        profiles.set_paused(True)
        print("Nothing to stop. Watchers will hold off until you route again.")
        return EXIT_OK

    # Pause first: teardown's own pactl unloads wake a watching subscriber,
    # so the marker has to be on disk before the events that wake it.
    profiles.set_paused(True)
    stale = routing.teardown()
    print("Routing torn down; default output restored.")
    if stale:
        print(f"Note: {len(stale)} module(s) were already gone and have been cleared from state.")
    resume = f"speakersync load {watched}" if watched else "speakersync apply --sinks ..."
    print(f"Any watcher is now holding off. Resume with: {resume}")
    return EXIT_OK


def cmd_forget(args: argparse.Namespace) -> int:
    profiles.delete_profile(args.name)
    print(f"Deleted profile '{args.name}'.")
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "doctor":
            return doctor.run_checks()
        if args.command == "devices":
            return cmd_devices()
        if args.command == "apply":
            return cmd_apply(args)
        if args.command == "calibrate":
            return cmd_calibrate(args)
        if args.command == "forget":
            return cmd_forget(args)
        if args.command == "watch":
            return cmd_watch(args)
        if args.command == "install-service":
            return cmd_install_service(args)
        if args.command == "uninstall-service":
            return cmd_uninstall_service(args)
        if args.command == "load":
            return cmd_load(args)
        if args.command == "profiles":
            return cmd_profiles()
        if args.command == "status":
            return cmd_status()
        if args.command == "stop":
            return cmd_stop()
    except SpeakerSyncError as exc:
        print(f"error: {exc.message}", file=sys.stderr)
        if exc.remediation:
            print(f"fix: {exc.remediation}", file=sys.stderr)
        return EXIT_ERROR
    parser.error(f"unknown command: {args.command}")
    return EXIT_USAGE
