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
