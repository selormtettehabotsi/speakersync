<img src="design/speakersync-mark.svg" alt="" width="64">

# SpeakerSync

Route one audio stream to several Linux outputs at once, align them with a
per-device delay offset, and save the result as a reusable profile.

PipeWire can already fan a stream out to multiple sinks. Doing it by hand means
looking up sink names, loading modules one at a time, guessing a delay value
until the echo goes away, and repeating all of it after every reboot.
SpeakerSync reduces that to one command and a saved profile.

## Read this before you start

**Alignment is measured once, and it drifts.** Bluetooth device clocks wander
relative to the host clock, so an offset that is correct now will be audibly off
in an hour or two. SpeakerSync does not do continuous synchronisation and does
not claim to. It gives you a fast path to re-measure instead. If you need
genuine continuous sync, use [Snapcast](https://github.com/badaix/snapcast),
which time-synchronises clients against a server clock and solves that problem
properly.

**Linux only.** SpeakerSync drives `pactl`, which has no Windows or macOS
equivalent.

## Tuning multiple Bluetooth speakers

Two Bluetooth speakers at once works. Whether it works *well* depends on how
much radio airtime your streams need.

BlueZ handles multiple simultaneous A2DP connections without complaint. The
constraint is that one controller has one radio and time-slices between
connections, so concurrent streams share a practical ceiling of roughly
1.5 Mbps under EDR, less with interference. A2DP is jitter-sensitive, so
exceeding that ceiling shows up as dropouts and stuttering rather than a
connection error.

| Codec   | Bitrate    | Two streams on one radio |
|---------|------------|--------------------------|
| SBC     | ~328 kbps  | Usually fine             |
| SBC XQ  | ~452 kbps  | Marginal                 |
| AAC     | ~250 kbps  | Usually fine             |
| aptX    | ~352 kbps  | Marginal                 |
| aptX HD | ~576 kbps  | Unreliable               |
| LDAC    | up to 990  | Exceeds ceiling          |

SBC XQ is the one to watch. PipeWire negotiates it automatically when both ends
support it, so it is what you are likely running rather than plain SBC, and it
can renegotiate mid-session: a speaker on `sbc` alone may switch to `sbc_xq` the
moment a second device connects.

Rules of thumb: two SBC or AAC streams on one adapter are generally workable,
two high-bitrate streams will drop out, and three or more on one adapter is
rarely acceptable. Any number spread across separate adapters is fine.

SpeakerSync does not cap the number of Bluetooth targets. It detects the risky
configurations, warns you, and applies what mitigation it can.

### What the tool does for you

When a route asks one adapter to carry more than one stream, the loopback
latency floor rises from 20ms to 80ms automatically. The extra buffering
absorbs scheduling jitter and is the most effective fix available from inside
the tool. Override it with `--base-latency` if you want to trade buffer for
responsiveness:

```bash
speakersync apply --sinks bt_one bt_two --base-latency 120
```

`speakersync devices` shows which adapter each Bluetooth sink is on, and
`status` and `--dry-run` both report the latency floor in effect.

### Fix it properly: a second adapter

A second USB Bluetooth adapter removes the contention entirely. BlueZ exposes
it as `hci1`, and each radio carries its own stream with no time-slicing
between them. This is the real solution if you want two high-quality streams.

### Or constrain the codec

If a second adapter is not an option, forcing SBC brings both streams under the
ceiling. Create `~/.config/pipewire/pipewire.conf.d/99-bluetooth-codec.conf`:

```
context.properties = {
    bluez5.codecs = [ sbc ]
}
```

Then restart PipeWire. SpeakerSync suggests this when it sees a high-bitrate
codec on a contended adapter, but never writes the file for you: it changes
Bluetooth behaviour system-wide, well beyond this tool's scope.

### Check your WiFi band

2.4GHz WiFi shares spectrum with Bluetooth, and contention there is a common
cause of stuttering that looks like a SpeakerSync bug. If your access point is
on 2.4GHz, moving it to 5GHz is worth trying before you blame the audio stack.

## Install

Prerequisites on Ubuntu 24.04 and current Kali:

```bash
sudo apt install pulseaudio-utils pipx
```

`pulseaudio-utils` provides `pactl`, which every command in this tool shells out
to. It is **not** installed by default on Ubuntu 24.04, so this is a hard
dependency rather than a nicety.

Despite the name, it does not replace `pipewire-pulse`: it installs the client
tools only, and apt lists `pulseaudio` itself under "Suggested" without pulling
it in. Read the apt output before confirming. If apt proposes *removing*
`pipewire-pulse`, stop, because that would swap out your audio server instead of
adding a CLI to it.

If you want calibration as well, add PortAudio and the ALSA bridge it reaches
the sound server through. `sounddevice` imports with `libportaudio2` alone and
then finds nothing to record from, so both are needed:

```bash
sudo apt install libportaudio2 libasound2-plugins
```

`speakersync doctor` reports how many capture devices PortAudio can see, which
is the quickest way to tell the two apart.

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

## Surviving reconnects and reboots

A Bluetooth speaker that goes to sleep takes its loopback with it. `watch`
reapplies a profile as soon as every device in it is back:

```bash
speakersync watch desk
```

It checks the sink list on an interval and also wakes early when the sound
server reports a sink event. The event is only a hint: `pactl subscribe` under
`pipewire-pulse` is known to miss sink events and to fire for unrelated
changes, so the interval is what guarantees the check actually happens.

`watch` reapplies only when *every* device in the profile is present. Routing
to whatever happens to be connected would quietly turn a two-speaker setup into
a one-speaker one and then never revisit it.

To restore a profile on login, install it as a systemd **user** unit, which is
the right scope because the sound server is a per-user session service:

```bash
speakersync install-service desk --enable
```

That writes `~/.config/systemd/user/speakersync.service` and runs `watch`, so
login restore and reconnect handling are one process rather than two things
that can disagree. Without `--enable` it writes the file and prints the
`systemctl` commands. Remove it with `speakersync uninstall-service`, which
stops and disables the unit before deleting the file: doing it the other way
round leaves systemd holding a symlink to a unit that no longer exists.

`speakersync stop` beats a running watcher. Stopping records that you meant it,
and any watcher holds off until you route again with `apply`, `load`, or a
fresh `watch`. Without that, `stop` would be undone within one interval and
there would be no way to silence a watched route short of killing the watcher.

If a device is switched off when you load a profile, SpeakerSync says so and
offers the two ways forward rather than refusing blankly:

```bash
speakersync load desk --allow-missing   # route to the rest, warn about the rest
speakersync watch desk                  # wait, and apply when it returns
```

## Documentation

- [docs/USAGE.md](docs/USAGE.md) walks from a clean machine through pairing a
  speaker to audio playing on two outputs at once, including how to tune the
  delay by ear.
- [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) collects problems hit in
  practice and what fixed them, ordered roughly by how often they come up.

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

A latency floor is applied to every loopback on top of the offset you give:
20ms normally, or 80ms when one Bluetooth adapter is carrying more than one
stream. Set it yourself with `--base-latency`.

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
- [x] M2: `doctor` environment checks
- [x] M3: automatic latency calibration
- [x] M4: systemd user unit and reconnect handling

## Licence

GPL-3.0-or-later. See [LICENSE](LICENSE).
