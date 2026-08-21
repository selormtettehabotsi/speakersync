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

### Changed

- Corrected the Bluetooth constraint. Multiple simultaneous A2DP streams are
  bandwidth-limited and codec-dependent, not impossible, so the tool detects
  and mitigates contention rather than declaring two speakers unsupported.
