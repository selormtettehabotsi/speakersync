from __future__ import annotations

import argparse
import sys

from . import audio, profiles, routing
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

    apply_parser = sub.add_parser("apply", help="Route audio to the named sinks")
    apply_parser.add_argument("--sinks", nargs="+", required=True, metavar="NAME")
    apply_parser.add_argument(
        "--delays",
        nargs="+",
        type=float,
        metavar="MS",
        help="Per-sink offsets in ms, in the same order as --sinks. Defaults to zeros.",
    )
    apply_parser.add_argument("--name", metavar="PROFILE", help="Save the result as a profile")
    apply_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the pactl commands without running them",
    )

    load_parser = sub.add_parser("load", help="Apply a saved profile")
    load_parser.add_argument("name")
    load_parser.add_argument("--dry-run", action="store_true")

    sub.add_parser("profiles", help="List saved profiles")
    sub.add_parser("status", help="Show the active virtual sink, targets, and delays")
    sub.add_parser("stop", help="Tear down routing and restore normal output")

    return parser


def cmd_devices() -> int:
    sinks = audio.list_sinks()
    if not sinks:
        print("No outputs found. Check that a sound server is running.")
        return EXIT_OK
    width = max(len(s.name) for s in sinks)
    for sink in sinks:
        print(f"{sink.name:<{width}}  {sink.kind}")
    return EXIT_OK


def cmd_apply(args: argparse.Namespace) -> int:
    delays = args.delays if args.delays is not None else [0.0] * len(args.sinks)
    if args.dry_run:
        for command in routing.plan(args.sinks, delays):
            print(command)
        return EXIT_OK

    state = routing.apply(args.sinks, delays, profile_name=args.name or "")
    print(f"Routing to {len(state.sinks)} output(s) via '{state.virtual_sink}'.")
    for sink, delay in zip(state.sinks, state.delays, strict=True):
        print(f"  {sink}  +{delay:g}ms")
    if args.name:
        profiles.save_profile(
            profiles.Profile(name=args.name, sinks=list(args.sinks), delays=list(delays))
        )
        print(f"Saved profile '{args.name}'.")
    return EXIT_OK


def cmd_load(args: argparse.Namespace) -> int:
    profile = profiles.get_profile(args.name)
    if args.dry_run:
        for command in routing.plan(profile.sinks, profile.delays):
            print(command)
        return EXIT_OK
    state = routing.apply(profile.sinks, profile.delays, profile_name=profile.name)
    print(f"Applied profile '{profile.name}' to {len(state.sinks)} output(s).")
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
    print(f"Modules: {', '.join(str(i) for i in state.module_indices)}")
    print(
        "Alignment is measured once and drifts over time. "
        "Re-run calibration if it slips out of sync."
    )
    return EXIT_OK


def cmd_stop() -> int:
    state = routing.status()
    if not state.module_indices:
        print("Nothing to stop.")
        return EXIT_OK
    stale = routing.teardown()
    print("Routing torn down; default output restored.")
    if stale:
        print(f"Note: {len(stale)} module(s) were already gone and have been cleared from state.")
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "devices":
            return cmd_devices()
        if args.command == "apply":
            return cmd_apply(args)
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
