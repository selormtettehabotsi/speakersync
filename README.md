# SpeakerSync

Route one audio stream to several Linux outputs at once, align them with a
per-device delay offset, and save the result as a reusable profile.

PipeWire can already fan a stream out to multiple sinks. Doing it by hand means
looking up sink names, loading modules one at a time, guessing a delay value
until the echo goes away, and repeating all of it after every reboot.
SpeakerSync reduces that to one command and a saved profile.

## Read this before you start

**Two Bluetooth speakers at once will stutter.** A single Bluetooth radio cannot
carry two A2DP streams reliably. On typical laptop hardware (an Intel
Wireless-AC 8265 with Bluetooth 4.2, for example) the result is audible
dropouts. This is a hardware bandwidth limit, not a software problem, and
SpeakerSync makes no attempt to work around it. The supported reliable
configuration is **one Bluetooth device plus one wired device**.

**Alignment is measured once, and it drifts.** Bluetooth device clocks wander
relative to the host clock, so an offset that is correct now will be audibly off
in an hour or two. SpeakerSync does not do continuous synchronisation and does
not claim to. It gives you a fast path to re-measure instead. If you need
genuine continuous sync, use [Snapcast](https://github.com/badaix/snapcast),
which time-synchronises clients against a server clock and solves that problem
properly.

**Linux only.** SpeakerSync drives `pactl`, which has no Windows or macOS
equivalent.

## Install

Prerequisites on Ubuntu 24.04 and current Kali:

```bash
sudo apt install pipx pulseaudio-utils
```

If you want calibration as well, add PortAudio, which `sounddevice` needs at
import time:

```bash
sudo apt install libportaudio2
```

Then:

```bash
git clone https://github.com/selormtettehabotsi/speakersync.git
cd speakersync
pipx install .                  # or: pipx install '.[calibration]'
speakersync doctor
```

Core routing needs nothing beyond the Python standard library. The
`calibration` extra pulls in `numpy`, `scipy`, and `sounddevice`, so install it
only if you want automatic offset measurement.

Do not run SpeakerSync under `sudo`. The sound server is a per-user session
service, and `pactl` under a root shell fails with an opaque connection error.

## Use

List what is connected:

```bash
speakersync devices
```

Route to two outputs, delaying the wired one to match the Bluetooth one:

```bash
speakersync apply --sinks bluez_output.AC_12_2F_00_11_22.1 alsa_output.pci-0000_00_1f.3.analog-stereo --delays 0 180 --name desk
```

`--delays` takes one value per `--sinks` entry, in the same order, in
milliseconds. The slowest device gets `0` and every faster device gets a
positive offset that holds it back to match.

See the exact `pactl` commands without running anything:

```bash
speakersync apply --sinks fake_bt fake_jack --delays 0 180 --dry-run
```

Reapply a saved profile, check what is running, and tear it down:

```bash
speakersync load desk
speakersync status
speakersync stop
```

## How it works

SpeakerSync creates one virtual sink and one loopback per target:

```
pactl load-module module-null-sink sink_name=speakersync \
  sink_properties=device.description=SpeakerSync

pactl load-module module-loopback source=speakersync.monitor \
  sink=<target> latency_msec=<20 + offset> sink_dont_move=true
```

It then sets `speakersync` as the default sink, so applications route through it
without any per-app configuration. Every module index is recorded in
`state.json` so `speakersync stop` can unload them in reverse order and restore
your previous default output.

`module-combine-sink` would be simpler, but it offers no per-device delay
control, which is the entire point of this tool. One `module-loopback` per
target is the correct primitive.

A 20ms floor is applied to every loopback on top of the offset you give.

## Configuration

Profiles are stored at `$XDG_CONFIG_HOME/speakersync/profiles.json`, falling
back to `~/.config/speakersync/profiles.json`. Active module indices live in
`state.json` beside it.

## Testing without speakers

Create fake outputs that behave like real sinks for routing purposes:

```bash
pactl load-module module-null-sink sink_name=fake_bt sink_properties=device.description=FakeBT
```

```bash
pactl load-module module-null-sink sink_name=fake_jack sink_properties=device.description=FakeJack
```

`pw-link -l` shows the resulting graph, so you can confirm the virtual sink's
monitor feeds both targets. Only calibration and drift need real hardware.

## Development

```bash
pip install -e '.[calibration,dev]'
pytest
ruff check .
mypy speakersync
```

The test suite mocks `subprocess` throughout and passes with no sound server
present, so it runs in a container.

## Status

- [x] M1: routing, profiles, and the core CLI
- [ ] M2: `doctor` environment checks
- [ ] M3: automatic latency calibration
- [ ] M4: systemd user unit and reconnect handling

## Licence

GPL-3.0-or-later. See [LICENSE](LICENSE).
