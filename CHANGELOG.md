# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added

- Repository skeleton, packaging, and CI workflow.
- `pactl` wrapper with sink discovery and type classification.
- Routing layer: virtual null sink plus one loopback per target with a
  per-device latency offset.
- Profile and active-state persistence under XDG paths.
- CLI commands `devices`, `apply`, `load`, `profiles`, `status`, `stop`, and a
  `--dry-run` flag for `apply` and `load`.
- Bluetooth introspection: adapter enumeration via BlueZ D-Bus with `hciconfig`
  and `bluetoothctl` fallbacks, negotiated codec parsing, and a 2.4GHz WiFi
  interference check. Every probe degrades to "unknown" rather than failing.
- Automatic loopback latency floor: 20ms normally, 80ms when one Bluetooth
  adapter carries more than one stream. Configurable with `--base-latency` and
  reported in `status` and `--dry-run`.
- `devices` shows the adapter for each Bluetooth sink, and `apply` warns about
  contended adapters, high-bitrate codecs, and 2.4GHz WiFi.
- Sound server classification that reports PipeWire, PulseAudio, or unknown,
  and reads the PipeWire version from the `Server Name` parenthetical.
- Profiles record whether their offsets were measured or typed by hand.
- `docs/USAGE.md` and `docs/TROUBLESHOOTING.md`.

### Changed

- Corrected the Bluetooth constraint. Multiple simultaneous A2DP streams are
  bandwidth-limited and codec-dependent, not impossible, so the tool detects
  and mitigates contention rather than declaring two speakers unsupported.
- README prerequisites state that `pulseaudio-utils` is absent by default on
  Ubuntu 24.04 and does not replace `pipewire-pulse`.
- The licence is declared as an SPDX expression with `license-files`, per
  PEP 639, instead of the `project.license` TOML table and a `License ::`
  classifier. setuptools has put an end date of 2027-Feb-18 on both, after
  which the build stops being supported. Requires `setuptools>=77` to build.
- `uninstall-service` always stops and disables the unit; the `--disable` flag
  is gone. Removing a file that systemd still points at is not something to
  opt into.

- `doctor` (M2): checks privileges, `pactl`, the sound server, Bluetooth
  adapters, per-sink codec, adapter contention, WiFi band, and the calibration
  extras. Each failure prints the command that fixes it, and the exit code is
  non-zero only when something will actually stop routing from working.

- Calibration (M3): a 500Hz to 8kHz chirp played at each sink in turn through
  `paplay`, captured through the default input, and cross-correlated against
  the emitted signal. Five repeats per device, median taken, offsets
  normalised so the slowest device waits for nobody, and any result outside
  0 to 500ms refused as a failed capture. Wired into `apply --calibrate` and
  `calibrate <name>`.

- Persistence (M4): `watch <name>` reapplies a profile whenever every device in
  it reconnects, and `install-service <name>` writes a systemd user unit that
  restores a profile on login by running `watch`. The watcher wakes early on
  sound-server events but re-reads the sink list every interval regardless,
  because `pactl subscribe` under pipewire-pulse is known to miss sink events.
- `--allow-missing` on `apply` and `load` routes to the connected sinks and
  records the rest in `skipped_sinks`, which `status` reports. Loading a
  profile whose device is switched off now says the device is known but
  disconnected, rather than telling you to list devices that cannot show it.
- `status` warns when a route's modules are no longer loaded, which is what a
  Bluetooth device taking its loopback with it looks like.

- `forget <name>` deletes a saved profile.
- `doctor` checks for `paplay`, which calibration needs to target one sink.
- A CI job installs without the calibration extra and exercises routing, so
  the standard-library-only guarantee is enforced rather than assumed.
- `doctor` counts the capture devices PortAudio can see. `sounddevice` imports
  successfully with `libportaudio2` alone and then finds nothing to record
  from, so importability on its own was reporting a pass for a stack that
  cannot calibrate. Calibration checks the same thing before playing anything.

### Fixed

- `speakersync stop` is no longer undone by a running watcher. Stopping records
  the intent in a marker that outlives `state.json`, and any watcher holds off
  until the user routes again. Previously a watched route came back within one
  interval, leaving no way to silence it short of killing the watcher.

- Server detection tests for PipeWire before PulseAudio. `pipewire-pulse`
  announces itself as "PulseAudio (on PipeWire 1.0.5)", so the previous order
  would have classified every PipeWire machine as PulseAudio.
- The drift warning in `status` is shown only for measured offsets. It was
  advertising a calibration feature that does not exist yet to users who had
  typed their offsets by hand.
- Codec fixtures cover `sbc_xq`, the high-bitrate SBC variant PipeWire
  negotiates with capable devices. The threshold logic already classified it
  correctly, but nothing pinned that, and code matching the literal string
  `sbc` would wave a contended pair through.
- `mypy` is pinned to `platform = "linux"` so Unix-gated symbols resolve the
  same way regardless of which machine runs it.
- A watcher no longer undoes a `stop` through a timing window. Teardown's own
  `pactl` unloads fire the subscribe events that wake a watcher, so `stop`
  systematically woke the watcher it was racing: the marker is now written
  before teardown rather than after, `apply` no longer clears it when a
  watcher is the caller, and the loop re-reads it immediately before applying.
  If a stop lands while a route is being built, the watcher tears that route
  back down. Found by running a watcher against a real sound server; the
  previous test set the marker between ticks, the one window the bug was
  never in.
- A capture that never contained the chirp is discarded instead of being
  averaged into the median. Such a capture returns a lag of exactly minus the
  chirp length, and a single device's failed run normalised to a
  plausible-looking 0.0ms, so the previous build could save a profile marked
  calibrated carrying a number it had never measured. Each capture now needs a
  non-negative lag and a correlation peak that clears a measured prominence
  floor, discards are reported, and no usable capture at all is an error that
  names the volume and placement fix.
- `uninstall-service` no longer strands a symlink in
  `default.target.wants`. `systemctl disable` reads the unit file to learn
  which symlinks it owns, so removing the file first left systemd reporting a
  unit as not-found while the symlink remained. Found by loading the unit
  under a real systemd user manager.
- A failed `apply --name NAME` no longer advises commands that cannot work.
  When a device was absent it reported the profile as the problem and pointed
  at `load NAME --allow-missing` and `watch NAME`, but the profile is written
  only after a successful apply, so both failed with "No profile named NAME".
  Whether the name refers to something on disk is now the caller's to state:
  `load`, `calibrate --apply` and the watcher say so, a direct `apply` does
  not, and `apply` gets advice about the command just typed. Found against a
  real PulseAudio server.
