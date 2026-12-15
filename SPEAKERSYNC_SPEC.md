# SpeakerSync: Complete Build Specification

You are building a project from scratch in the current empty repository. Read
this entire document before writing any code. Work through the milestones in
order and stop for review after each one.

---

## 1. What you are building

**SpeakerSync** is a Linux CLI that routes one audio stream to multiple output
devices at once, measures the latency offset between those devices
automatically, and stores working setups as reusable profiles.

The problem it solves: PipeWire can already fan one stream out to several sinks,
but doing it means looking up sink names, loading modules by hand, guessing a
delay value until the echo disappears, and repeating all of it after every
reboot. SpeakerSync reduces that to one command and a saved profile.

The tool must be installable on a fresh Ubuntu 24.04 or Kali machine with a
`git clone` followed by a single install command.

---

## 2. Hard constraints

These are not stylistic preferences. Ignoring any of them produces a tool that
does not work.

**2.1 PipeWire already does the mixing and the per-device delay.** The entire
value of this project is the orchestration layer around it: device discovery,
latency calibration, profile persistence, reconnection handling. Do not write an
audio mixing engine. Do not write a virtual audio driver. Do not bind
`libpipewire` or use ctypes against it. Shell out to `pactl` via `subprocess`.

**2.2 Multiple Bluetooth outputs are bandwidth-limited, not impossible.** BlueZ
supports multiple simultaneous A2DP connections. The limit is radio airtime: one
controller has one radio and time-slices between connections, so concurrent
streams share a practical throughput ceiling of roughly 1.5 Mbps under EDR,
lower with interference.

Approximate per-stream bitrates:

| Codec    | Bitrate    | Two streams on one radio |
|----------|------------|--------------------------|
| SBC      | ~328 kbps  | Usually fine             |
| SBC XQ   | ~452 kbps  | Marginal                 |
| AAC      | ~250 kbps  | Usually fine             |
| aptX     | ~352 kbps  | Marginal                 |
| aptX HD  | ~576 kbps  | Unreliable               |
| LDAC     | up to 990  | Exceeds ceiling          |

A2DP is jitter-sensitive, so failure presents as dropouts and stuttering rather
than a connection error.

SBC XQ is a high-bitrate SBC variant PipeWire negotiates when both endpoints
support it, and it is what modern devices actually get rather than plain SBC.
Nothing may pattern match the literal string `sbc`, because `sbc_xq` starts with
it while carrying roughly 450 to 550 kbps.

**Codec state is dynamic and must never be cached.** Negotiation changes when
another device connects: on the reference hardware a speaker reporting `sbc`
alone renegotiated to `sbc_xq` once a second device joined the adapter. Read
codecs live at the moment of each check, never once at `apply` time and reused
for the life of a route.

Practical guidance the tool should encode:

- Two SBC or AAC streams on one adapter: generally workable.
- Two high-bitrate streams on one adapter: expect dropouts.
- Three or more on one adapter: rarely acceptable.
- Any number across multiple adapters: fine, since each radio carries its own
  stream without contention.

Do not refuse or cap the number of Bluetooth targets. Detect the risky
configurations, warn clearly, and apply the mitigations in R1 to R5 below.

**2.3 A one-shot latency measurement drifts.** Bluetooth device clocks wander
relative to the host clock, so an alignment that is correct now will be audibly
off in an hour. Do not claim continuous synchronisation anywhere in the code,
docs, or CLI help text. Provide a fast recalibration path instead. The README
must point users who need genuine continuous sync at Snapcast, which solves that
problem properly by time-synchronising clients against a server clock.

**2.4 Linux only.** There is no `pactl` on Windows and no equivalent module
system. Do not add Windows code paths, platform conditionals, or WSL special
cases.

**2.5 Core routing must work with the standard library alone.** Calibration
needs `numpy`, `scipy`, and `sounddevice`, but those must be an optional extra.
Import them lazily inside the calibration module and fail with an actionable
message if they are absent. Someone who only wants routing should not need a
compiler or PortAudio.

---

## 3. Repository layout

Create exactly this structure:

```
speakersync/
├── speakersync/
│   ├── __init__.py          # version string only
│   ├── __main__.py          # enables `python -m speakersync`
│   ├── cli.py               # argparse surface, dispatch, exit codes
│   ├── audio.py             # pactl wrapper, sink discovery, module load/unload
│   ├── routing.py           # apply/teardown logic, virtual sink construction
│   ├── profiles.py          # profile and state persistence under XDG
│   ├── calibration.py       # chirp generation, capture, cross-correlation
│   ├── doctor.py            # environment checks
│   └── errors.py            # exception types with actionable messages
├── tests/
│   ├── test_audio.py
│   ├── test_routing.py
│   ├── test_profiles.py
│   └── test_calibration.py
├── .github/
│   └── workflows/
│       └── ci.yml
├── pyproject.toml
├── README.md
├── LICENSE                  # GPL-3.0
├── .gitignore
└── CHANGELOG.md
```

---

## 4. Core mechanics

This is the exact behaviour of the routing layer. Get this right before
anything else.

### Discovering outputs

`pactl list short sinks` returns tab-separated rows. Field 0 is the module index,
field 1 is the sink name. Filter out any sink whose name starts with the
virtual sink prefix so SpeakerSync never routes into itself.

Classify each sink for display by inspecting its name: `bluez` indicates
Bluetooth, `hdmi` indicates HDMI, `analog` or `pci` indicates a wired jack.

### Building the route

```
pactl load-module module-null-sink \
  sink_name=speakersync \
  sink_properties=device.description=SpeakerSync
```

Then for each target device:

```
pactl load-module module-loopback \
  source=speakersync.monitor \
  sink=<target_sink_name> \
  latency_msec=<BASE + offset> \
  sink_dont_move=true
```

`BASE` is a floor of 20ms applied to every loopback. The per-device offset is
added on top. Finally `pactl set-default-sink speakersync` so applications
route through it automatically.

`pactl load-module` prints the new module index on stdout. Capture every one of
those indices and persist them, because clean teardown depends on unloading them
in reverse order.

### Why offsets rather than a combine sink

`module-combine-sink` exists and is simpler, but it gives no per-device delay
control. The whole point of this tool is aligning devices with very different
latencies, so `module-loopback` per target is the correct primitive.

---

## 5. CLI surface

```
speakersync devices                  List available outputs with type labels
speakersync doctor                   Check the environment and report problems
speakersync apply --sinks A B        Route to the named sinks
       [--delays 0 180]              Per-sink offsets in ms, order matches --sinks
       [--calibrate]                 Measure offsets instead of using --delays
       [--name desk]                 Save the result as a profile
       [--dry-run]                   Print pactl commands without running them
speakersync load <name>              Apply a saved profile
speakersync calibrate <name>         Re-measure offsets for an existing profile
speakersync profiles                 List saved profiles
speakersync status                   Show active virtual sink, targets, delays
speakersync watch <name>             Reapply the profile when a device reconnects
speakersync stop                     Tear down and restore normal output
```

Profiles live at `$XDG_CONFIG_HOME/speakersync/profiles.json`, falling back to
`~/.config/speakersync/`. Active module indices live in `state.json` beside it.

---

## 6. Calibration specification

This is the feature that makes the project worth using. Implement it carefully.

1. Generate a linear chirp sweeping 500Hz to 8kHz over 40ms at 48kHz. Apply a
   short fade in and out so it does not click.
2. For each target sink in turn, play the chirp to that sink **only**, bypassing
   the virtual sink, while recording from the default input device.
3. Cross-correlate the recording against the emitted chirp using
   `scipy.signal.correlate`. The index of the correlation peak gives the
   round-trip lag in samples.
4. Repeat five times per device and take the **median**, not the mean. A single
   bad capture must not skew the result.
5. Convert samples to milliseconds. Normalise so the slowest device receives
   `delay_ms = 0` and every faster device receives a positive offset.
6. Reject any measured offset outside the range 0 to 500ms as implausible.
   Report a clear failure rather than writing a garbage profile.

Only the *relative* offset between devices matters, so microphone latency and
the acoustic path cancel out provided the microphone does not move between
measurements. Sound travels roughly 1ms per 34cm, which is negligible against
Bluetooth's typical 150 to 200ms. Warn the user to keep the room quiet and the
laptop still, and to set playback volume high enough to be picked up.

---

## 7. Cross-distro support

The tool must behave identically on Ubuntu 24.04 and current Kali. Both are
Debian-based, and both may run either PipeWire or PulseAudio. Do not branch on
which one is running: `pipewire-pulse` implements the same module API, so the
same `pactl` commands work on both.

`speakersync doctor` must check and report:

- Is `pactl` on PATH? If not, the fix is `sudo apt install pulseaudio-utils`.
- Is a sound server reachable? Run `pactl info` and report the server name and
  whether it is PipeWire or PulseAudio.
- Are we running as root? This is the most common failure. The sound server is a
  per-user session service, so `pactl` under `sudo` fails with an opaque
  connection error. Detect `os.geteuid() == 0` and tell the user to either run
  unprivileged or export `XDG_RUNTIME_DIR=/run/user/$(id -u)`. Kali users hit
  this constantly because root shells are common there.
- Are the calibration extras importable, and is `libportaudio2` present?
  `sounddevice` fails at import without it; the fix is
  `sudo apt install libportaudio2`.
- Are any Bluetooth sinks currently connected, and how many? If two or more,
  print the bandwidth warning from constraint 2.2.

Report each check as pass or fail with the remediation command inline. Exit
non-zero if any hard requirement fails.

---

## 8. Testing

All tests must pass in a container with no sound server at all, so mock
`subprocess.run` throughout. CI has no audio device.

- `test_audio.py`: sink list parsing including malformed rows, module index
  capture, error propagation when `pactl` exits non-zero.
- `test_routing.py`: correct command sequence for one, two, and three targets;
  teardown unloads in reverse order; stale state referencing dead module indices
  recovers instead of raising.
- `test_profiles.py`: round-trip save and load, XDG path resolution, corrupt JSON
  handled gracefully.
- `test_calibration.py`: feed a synthetic signal with a known injected delay
  through the correlation function and assert it recovers that delay within one
  sample. This tests the maths without hardware.

For manual testing without speakers, create fake outputs:

```bash
pactl load-module module-null-sink sink_name=fake_bt \
  sink_properties=device.description=FakeBT
pactl load-module module-null-sink sink_name=fake_jack \
  sink_properties=device.description=FakeJack
```

These behave like real sinks for routing purposes. `pw-link -l` shows the
resulting graph so you can verify the monitor feeds both targets. Only
calibration and drift need real hardware.

CI workflow: run `pytest`, `ruff check`, and `mypy` on Python 3.11 and 3.12.

---

## 9. Packaging and install

`pyproject.toml` with a `speakersync` console script entry point, no required
runtime dependencies, and a `calibration` extra pulling in `numpy`, `scipy`, and
`sounddevice`.

The README install section must cover exactly this flow, since it is how the
tool will be used:

```bash
git clone https://github.com/<user>/speakersync.git
cd speakersync
pipx install .                  # or: pipx install '.[calibration]'
speakersync doctor
```

Include the `apt` prerequisites for each distro and note that `pipx` itself
comes from `sudo apt install pipx`.

`.gitignore` must cover `__pycache__/`, `*.egg-info/`, `.venv/`, `dist/`,
`build/`, `.pytest_cache/`, `.mypy_cache/`, and `.ruff_cache/`.

---

## 10. Milestones

Stop after each for review.

**M1: Skeleton and routing.** Full repo structure, `pyproject.toml`, `.gitignore`,
LICENSE, CI workflow. Working `devices`, `apply`, `load`, `profiles`, `status`,
`stop`, `--dry-run`. Tests for audio, routing, and profiles passing.

*Acceptance:* `pipx install .` succeeds on a clean machine; `apply --dry-run`
prints a correct command sequence for two targets; `pytest` passes with no sound
server.

**M2: Doctor.** The environment checks from section 7, with actionable
remediation for every failure.

*Acceptance:* running under `sudo` produces a clear explanation and the
`XDG_RUNTIME_DIR` fix rather than a `pactl` connection error.

**M3: Calibration.** Section 6 implemented, wired into `apply --calibrate` and
`calibrate <name>`.

*Acceptance:* the synthetic-delay test recovers a known offset to within one
sample. On real hardware with one Bluetooth and one wired speaker, repeated runs
agree within roughly 10ms and the result is audibly aligned.

*Reference measurement:* on a Dell Latitude 5490 running Ubuntu 24.04 with
PipeWire 1.0.5, a BTK10 speaker over SBC measured approximately **180ms** behind
the analog output. This was established by ear: `--delays 0 180` produced no
audible echo, `--delays 0 0` produced an obvious one.

Calibration run against that pair must return a value near 180. A result near 40
or 400 is a bug in the chirp generation, the cross-correlation, or the
sample-to-millisecond conversion, and it is detectable on the first run rather
than after weeks of trusting a number nobody can check. Treat this as a
pass/fail gate on M3, not a note.

*Loopback verification, third session:* the gate was exercised without
speakers by routing a `module-null-sink` through a `module-loopback` with a
known `latency_msec` and correlating the capture of the second sink's monitor
against the chirp. Injected 60ms measured 49.8, 180ms measured 194.2, and 300ms
measured 317.5. The relationship is proportional with no constant offset, which
is what the 40-or-400 reading was meant to expose; the residual is
capture-start jitter in the harness rather than the correlation. This verifies
the chirp, the WAV write, `paplay --device` targeting, the correlation and the
sample-to-millisecond conversion against a real sound server. It says nothing
about a room or a microphone, which remains the one part of M3 that only
hardware can settle.

*A capture must be checked before it is used.* A capture that never contained
the chirp returns a lag of exactly `-(chirp samples - 1)`, which is -39.98ms at
the default chirp length and sample rate, because the correlation peaks at
index 0. Observed twice in five captures on a real stack. Such a reading is not
a measurement and must never reach the median: a single device's failed run
normalises to a plausible-looking 0.0ms, and two devices failing identically
cancel out of the normalised differences entirely, so a plausibility check on
the *result* cannot see either case. Each capture therefore carries a
prominence score, the correlation peak over its median background, and is used
only when the lag is non-negative and the peak clears the floor. The floor is a
ratio and so does not move with microphone gain: measured, noise containing no
chirp scores 5.9 to 7.8 at every level tried, a chirp at the edge of audibility
scores 43 and up, and a clean one scores in the hundreds.

**M4: Persistence.** A systemd **user** unit that restores a chosen profile on
login, plus `watch` using `pw-mon` or the BlueZ D-Bus interface to reapply a
profile when a target sink reappears.

*Acceptance:* power-cycling a Bluetooth speaker restores multi-output routing
with no manual command.

*`stop` must beat a running watcher, and the ordering is the whole problem.*
Teardown unloads modules through `pactl`, and those unloads fire the very
`pactl subscribe` events that wake a watcher. So `stop` systematically wakes
the watcher it is racing. The pause marker must therefore be written **before**
teardown, never after; `apply` must not clear the marker when a watcher is the
caller, or the watcher's own reapply erases the pause that `stop` just wrote;
and the loop must re-read the marker immediately before applying, because the
sink probes between the top of a tick and the apply take several `pactl` round
trips. If the marker still appears while a route is being built, the watcher
tears that route back down: the user asked for silence once and should not
have to ask twice. Verified under systemd, where `ExecStop` genuinely overlaps
a live watcher, and by hand with a two-second poll interval.

*Uninstalling must leave systemd with nothing pointing at the unit.*
`systemctl disable` reads the unit file's `[Install]` section to learn which
symlinks it owns, so the file has to still exist when the disable runs.
Removing it first strands `default.target.wants/speakersync.service` pointing
at nothing, and systemd then reports the unit as not-found while the symlink
sits there, logging a missing unit on every `daemon-reload` and every login.
The stop-and-disable is part of uninstalling, not a flag to opt into.

*D1, resolved in M4: `load` failed outright when a target device was offline.*

Observed on hardware. With the speaker powered off, `load desk` returns:

```
error: Sink(s) not found: bluez_output.55_A1_73_84_EE_6F.1
fix: List connected outputs with 'speakersync devices'.
```

Refusing to build a partial route is correct. Two things about the shape of it
are not, for a tool whose M4 is auto-reapply on reconnect:

1. The remediation is unhelpful. `devices` will not list the sink, because the
   device is genuinely absent. A known-but-offline device is being reported the
   same way as a typo.
2. There is no partial-apply path. With one of three targets offline, routing to
   the two present and warning about the third is more useful than refusing.

Distinguish a sink named in a saved profile but not currently present from a
sink name that was never valid. For the former, say the device is known but not
connected and suggest reconnecting it. Consider a `--allow-missing` flag that
routes to whatever is available and warns about the rest.

Both are now implemented. A sink named in a profile that is not present reports
the device as known but disconnected and offers `--allow-missing` and `watch`;
a sink name that was never valid still points at `devices`. `--allow-missing`
routes to whatever is connected, records the rest in `skipped_sinks`, and
fails only when nothing at all is available.

`watch` deliberately does *not* use `--allow-missing` semantics: it waits for
every device in the profile before reapplying, because silently settling for a
subset and never revisiting it is worse than waiting.

---

## 11. Conventions

- Type hints throughout; `mypy` clean.
- Every user-facing error states what to do next, not only what went wrong. This
  is the single most important quality bar for this tool, because almost every
  failure mode is an environment problem with a specific fix.
- Custom exceptions in `errors.py` carrying a `remediation` field the CLI prints.
- Respect XDG paths; no hardcoded home directories.
- No emoji anywhere in output or docs.
- Commit at each milestone with a conventional-commit message. Do not commit
  until that milestone's tests pass.

---

## 12. Non-goals for v1

- No GUI. The CLI with working calibration is the product.
- No network or multi-host streaming. Snapcast does that better; point at it.
- No streaming service integration.
- No attempt to defeat the Bluetooth radio bandwidth limit. Detecting contention
  and mitigating it per section 13 is in scope; pretending the ceiling is not
  there is not.
- No Windows or macOS support.

---

## 13. Bluetooth requirements

### R1: Automatic latency floor for multiple Bluetooth targets

The base loopback latency is a fixed 20ms. When a route contains more than one
Bluetooth sink on the same adapter, raise the floor to 80ms. Extra buffering
absorbs scheduling jitter and is the single most effective in-tool mitigation.

Make the floor configurable via `--base-latency`, defaulting to the automatic
behaviour above. Report the chosen value in `status` and in `--dry-run` output.

### R2: Multi-adapter awareness

Enumerate Bluetooth adapters (`hciconfig`, or `bluetoothctl list`, or the BlueZ
D-Bus interface at `org.bluez`) and determine which adapter each connected
Bluetooth sink is associated with.

`devices` should show the adapter alongside each Bluetooth sink. `doctor` should
report the adapter count and how connected sinks are distributed across them.

When `apply` receives two or more Bluetooth targets on a single adapter, warn
that adding a second USB Bluetooth adapter removes the contention entirely,
since BlueZ exposes additional adapters as `hci1`, `hci2` and so on and each
carries its own stream.

### R3: Codec reporting and guidance

Detect the negotiated codec for each connected Bluetooth sink. PipeWire exposes
this in `pactl list sinks` output under the sink's properties; parse it there.

`doctor` should report the codec per device, and where two or more Bluetooth
sinks share an adapter while using a codec above roughly 400 kbps, recommend
constraining to SBC via PipeWire configuration:

```
# ~/.config/pipewire/pipewire.conf.d/99-bluetooth-codec.conf
context.properties = {
    bluez5.codecs = [ sbc ]
}
```

Print this as a suggestion with the file path. Do not write the file
automatically; it changes system-wide Bluetooth behaviour beyond this tool's
scope.

### R4: Interference check

2.4GHz WiFi and Bluetooth share spectrum, and contention on that band is a
common cause of dropouts that looks like a SpeakerSync bug. In `doctor`, detect
whether the active WiFi connection is on 2.4GHz (`iw dev` or `nmcli -f
IN-USE,FREQ dev wifi`). If it is, and multiple Bluetooth sinks are connected,
note that moving the access point to 5GHz may resolve stuttering.

### R5: README revision

The README must give an accurate account: the codec table above, the
multi-adapter solution, and the SBC configuration snippet. Frame it as a tuning
guide rather than a limitation, and keep the note that genuine continuous
multi-room sync is Snapcast's problem.
