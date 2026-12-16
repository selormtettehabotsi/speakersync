# SpeakerSync

A Linux CLI that routes one audio stream to several outputs at once, measures
the latency offset between them, and saves working setups as profiles.

## Read these first

- `SPEAKERSYNC_SPEC.md` is the authoritative build specification: hard
  constraints, repository layout, CLI surface, calibration algorithm, and the
  milestone definitions with their acceptance criteria.
- `docs/USAGE.md` is the end-to-end walkthrough, including how to pair a speaker
  and tune the delay by ear.
- `docs/TROUBLESHOOTING.md` collects failures seen in practice and their fixes.

## Hard constraints

These are load-bearing. Violating one produces a tool that does not work.

- **Shell out to `pactl` via `subprocess`.** PipeWire already does the mixing
  and the per-device delay. Do not write a mixing engine, a virtual driver, or
  bind `libpipewire`.
- **One loopback per target, not `module-combine-sink`.** Combine gives no
  per-device delay control, which is the entire point of the tool.
- **Linux only.** No Windows paths, platform conditionals, or WSL cases.
- **Core routing uses the standard library alone.** `numpy`, `scipy`, and
  `sounddevice` are a `calibration` extra, imported lazily inside
  `calibration.py`, failing with an actionable message when absent.
- **Never claim continuous synchronisation.** Offsets are measured once and
  drift against a device clock. Point users who need real continuous sync at
  Snapcast.
- **Multiple Bluetooth outputs are bandwidth-limited, not impossible.** Detect
  contention and mitigate it; never cap the number of targets. See spec
  section 2.2 and section 13.

## Detection details that are easy to get wrong

- `pipewire-pulse` reports `Server Name: PulseAudio (on PipeWire 1.0.5)`. Test
  for PipeWire **first**; searching for PulseAudio first misclassifies every
  PipeWire machine. `Server Version` is the emulated PulseAudio protocol
  version (15.0.0), never PipeWire's; do not version-gate on it.
- `busctl tree org.bluez --list` needs `--list`. Without it busctl draws a tree
  and the line-anchored parsers silently match nothing.
- The BlueZ tree carries transient BLE scan results and A2DP endpoint children
  (`/sep1`, `/sep2`). Presence of a `dev_` path does not mean paired.
- Codecs renegotiate. A device reporting `sbc` alone became `sbc_xq` when a
  second device connected, so codec state must be read live and never cached.
  Never pattern match the literal string `sbc`; `sbc_xq` starts with it and
  carries roughly 450 to 550 kbps.
- A sink-name MAC is the speaker's, not the controller's. Resolve adapters
  through the `/org/bluez/hciN/dev_MAC` object path.
- PipeWire allocates module indices from `0x20000001`, not small integers.
- `pactl subscribe` under pipewire-pulse misses sink events and fires for
  unrelated changes. Treat events as a hint that shortens a wait, never as the
  source of truth; always re-read the sink list, and keep a timeout so a missed
  event cannot stall a watcher indefinitely.
- PipeWire's `module-loopback` documents only `source`, `sink`, `latency_msec`
  and `rate`. `adjust_time` is a PulseAudio option and is not documented for
  pipewire-pulse, so passing it risks the module failing to load.
- Stored module indices do not mean a route is alive: a Bluetooth loopback dies
  with its device. Check against `pactl list short modules`.
- `stop` must beat a running watcher, or it is undone within one interval. The
  pause marker is its own file because `stop` clears `state.json`. Any route
  the user asks for (`apply`, `load`, starting a `watch`) lifts it. The
  ordering is load-bearing: teardown's own `pactl` unloads fire the subscribe
  events that wake a watcher, so the marker goes down **before** teardown, and
  `apply` must not clear it when a watcher is the caller.
- A calibration capture that missed the chirp returns a lag of exactly
  `-(chirp samples - 1)`, which normalises to a plausible 0.0ms for a single
  device and cancels out entirely when two devices fail the same way. Check
  each capture, never only the result.
- `systemctl disable` reads the unit file to learn which symlinks it owns, so
  disable before unlinking or `default.target.wants` is left pointing at
  nothing.
- `pactl list short` lines end with a trailing tab, so a line-anchored regex
  such as `/sink_name=fake_b$/` never matches. Split on tabs and compare the
  field, which is what `audio.py` does. The `$`-anchored patterns in
  `bluetooth.py` are safe only because D-Bus paths genuinely end at the path.
- A name in `profile_name` does not mean a profile exists. `apply --name` is
  given a name to create; only `load`, `calibrate --apply` and the watcher are
  working from one already on disk, which is why `from_saved_profile` is
  explicit rather than inferred.
- `sounddevice` imports on `libportaudio2` alone but enumerates nothing without
  `libasound2-plugins`, the ALSA-to-PulseAudio bridge. With it, PortAudio
  reports one device named `pulse`. `count_input_devices` is the check that
  separates "importable" from "can record"; do not treat the import as proof.
- A non-editable `pip install .` in a venv is as misleading as the `pipx` case,
  and harder to spot: the console script loads `site-packages` while a
  `python -c` check run from the project directory loads the source, so the
  import check reports the edit is live while the command keeps the old
  behaviour. Verify from outside the project directory.

## Status

All four milestones are complete. M1 routing, M2 `doctor`, M3 calibration, M4
persistence (`watch`, the systemd user unit, and `--allow-missing`).

Validated across two hardware sessions on a Dell Latitude 5490, Ubuntu 24.04,
PipeWire 1.0.5, Intel Wireless-AC 8265 as `hci0`, with a BTK10 speaker and
oraimo SpaceBuds Lite: routing, teardown, sink classification, adapter
resolution, multi-output playback, profile backward compatibility, and the
80ms contention floor firing correctly with two Bluetooth sinks on one adapter.

A third session ran against a real PulseAudio 17.0 server (WSL Ubuntu 24.04,
systemd as PID 1, null sinks standing in for speakers). It validated the full
routing cycle, `doctor` against genuine PulseAudio, D1 and `--allow-missing`,
the watch loop reapplying on a real reconnection, the whole systemd unit
lifecycle, and the calibration arithmetic through a real audio stack against
injected delays of 60, 180 and 300ms. It found three bugs, all since fixed:
`stop` losing a race with the watcher it wakes, a failed capture being averaged
into the calibration median, and `uninstall-service` stranding a systemd
symlink.

A fourth session, on the same WSL PulseAudio 17.0 stack, installed
`libasound2-plugins` and so exercised the real `sounddevice` capture path for
the first time, end to end through `measure_offsets` and through
`apply --calibrate`. Against delays injected by `module-loopback` it measured
46.2ms for 60, 169.6ms for 180 and 288.5ms for 300: proportional, with a
near-constant bias of about 12ms that is the harness's own reference loopback,
which delivers 15.1ms when asked for 1. The prominence floor kept 5 captures of
5 on both sinks, so it does not reject genuine ones. The measured offset was
confirmed to reach the server: a 167.7ms measurement produced
`latency_msec=187` against `latency_msec=20` on the other device, which is the
offset plus the 20ms floor. A 60-point regression covering routing, D1,
`--allow-missing`, the watcher, the full systemd lifecycle and teardown passed
completely. It found one bug, since fixed: a failed `apply --name` advising
`load NAME` and `watch NAME` for a profile it had not saved.

**Not yet validated on hardware:** `nmcli` band detection, whether two
simultaneous Bluetooth streams actually stutter on this radio, and the one part
of calibration no stand-in can cover, which is whether a chirp survives a room
and a microphone. The 180ms reference remains the gate for that.

If `doctor` reports a problem on the reference configuration described above
(unprivileged, `pactl` present, PipeWire 1.0.5, one adapter, one or two
connected devices, `hciconfig` absent), `doctor` is wrong.

**Reference measurement for M3:** on that hardware the SBC speaker measured
approximately 180ms behind the analog output. Calibration returning near 40 or
400 indicates a bug in the chirp, the correlation, or the sample-to-ms
conversion. This is a pass/fail gate, not a note.

## Conventions

- Type hints throughout; `mypy` clean.
- Every user-facing error states what to do next, not only what went wrong.
  Custom exceptions in `errors.py` carry a `remediation` field the CLI prints.
  This is the single most important quality bar: almost every failure mode is
  an environment problem with a specific fix.
- Respect XDG paths; no hardcoded home directories.
- No emoji anywhere in output or documentation.
- Conventional-commit messages. Do not commit until the tests pass.
- Commits are authored by the repository owner alone. Do not add co-author
  trailers or tool attribution to commit messages or PR bodies.

## Development

```bash
pip install -e '.[dev]'
```

```bash
pytest -q
```

```bash
ruff check .
```

```bash
mypy speakersync
```

All tests mock `subprocess` and pass with no sound server, because CI has no
audio device. Keep it that way.

To exercise routing without speakers, create null sinks:

```bash
pactl load-module module-null-sink sink_name=fake_a
```

If you installed with `pipx` and then edited the source, you are running two
different copies. `pipx reinstall speakersync` or install editable in a venv.
