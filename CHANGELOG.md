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
