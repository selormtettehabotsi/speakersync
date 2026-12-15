# Using SpeakerSync

A walkthrough from a clean machine to audio playing through two outputs at once.

Tested on Ubuntu 24.04 with PipeWire 1.0.5. Should work on any Debian-based
system running PipeWire or PulseAudio.

---

## 1. Install the prerequisites

```bash
sudo apt update
sudo apt install pulseaudio-utils pipx git
```

`pulseaudio-utils` provides `pactl`, which every command in this tool depends
on. It is not installed by default on Ubuntu 24.04. Installing it does **not**
replace PipeWire; it only adds the client tools. Check the apt output before
confirming: `pulseaudio` should appear under "Suggested" and not be installed.

```bash
pipx ensurepath
```

Open a new terminal afterwards so the PATH change takes effect.

## 2. Install SpeakerSync

```bash
git clone https://github.com/<your-user>/speakersync.git
cd speakersync
pipx install .
speakersync --help
```

## 3. Check your audio server

```bash
speakersync doctor
```

This reports privileges, `pactl`, the sound server, Bluetooth adapters and the
codec each connected sink negotiated, WiFi band, and whether the calibration
extras are importable. Each failure prints the command that fixes it. It exits
non-zero only if something will actually stop routing from working; warnings
are worth reading but do not block you.

To see the raw server details yourself:

```bash
pactl info | grep -E "Server Name|Default Sink"
```

`Server Name` will read something like `PulseAudio (on PipeWire 1.0.5)`. That is
PipeWire announcing itself through its PulseAudio compatibility layer, which is
what you want. Note the `Default Sink` value; you may need it later to restore
normal audio.

## 4. Connect a Bluetooth speaker

Turn Bluetooth off on any phones nearby first, or they will grab the speaker
before your laptop can.

Put the speaker in pairing mode. On most devices this means holding the
Bluetooth button until the LED flashes rapidly rather than pulsing slowly.

```bash
bluetoothctl
```

Then, **typing each line separately** and waiting for the response:

```
power on
scan on
```

Watch the output for a named device. A speaker shows its model name; bare MAC
addresses are phones and wearables you can ignore. When yours appears, copy its
address:

```
pair 55:A1:73:84:EE:6F
trust 55:A1:73:84:EE:6F
connect 55:A1:73:84:EE:6F
scan off
exit
```

Do not paste all of these at once. `bluetoothctl` prints scan results
asynchronously, which interrupts the input line and mangles pasted commands.

Confirm it registered as an audio sink:

```bash
pactl list short sinks | grep bluez
```

## 5. See what outputs you have

```bash
speakersync devices
```

Example output:

```
alsa_output.pci-0000_00_1f.3.analog-stereo  wired
bluez_output.55_A1_73_84_EE_6F.1            bluetooth  hci0
```

The third column on Bluetooth devices is the adapter carrying that connection.
Copy the full sink names; you need them for the next step.

## 6. Route audio to both

Preview first, which changes nothing:

```bash
speakersync apply \
  --sinks bluez_output.55_A1_73_84_EE_6F.1 alsa_output.pci-0000_00_1f.3.analog-stereo \
  --delays 0 180 \
  --dry-run
```

Then run it for real by dropping `--dry-run` and adding a name:

```bash
speakersync apply \
  --sinks bluez_output.55_A1_73_84_EE_6F.1 alsa_output.pci-0000_00_1f.3.analog-stereo \
  --delays 0 180 \
  --name desk
```

Your default output switches to the `speakersync` virtual sink, and anything you
play now feeds both devices.

## 7. Tune the delay

`--delays` sets a per-device offset in milliseconds, in the same order as
`--sinks`. Bluetooth typically runs 150 to 250ms behind a wired output, so the
**wired** device needs the larger number to wait for it.

Play something percussive. Handclaps or drums, not something with a soft attack.
Listen to both outputs in the same room:

- Sounds like one source: you are aligned.
- Distinct echo, wired output leading: raise its delay.
- Distinct echo, wired output trailing: lower its delay.

Re-run the same command with a new value each time. `apply` tears down the
previous route automatically.

Work in 40ms steps first, then narrow to 20 and 10 once it is close.

To confirm your tuning is real rather than imagined, try `--delays 0 0`. You
should hear an obvious echo. If both settings sound identical, you probably
cannot hear the second output well enough to judge, and need to raise its
volume.

Measured reference: on a Latitude 5490 with an SBC speaker, 180ms was correct.

### Measuring it instead

If you installed the calibration extra, SpeakerSync can measure the offsets for
you rather than making you guess:

```bash
speakersync apply --sinks bluez_output.55_A1_73_84_EE_6F.1 alsa_output.pci-0000_00_1f.3.analog-stereo --calibrate --name desk
```

It plays a short chirp at each output in turn and records through your
microphone, five times per device, taking the median so one bad capture cannot
skew the result. Keep the room quiet and the laptop still while it runs, and
turn the volume up enough that the microphone actually hears each output.

Only the difference between devices matters, so microphone latency and the
distance to each speaker cancel out, provided you do not move the laptop
between measurements.

To re-measure a profile you already have, which is the thing to do when
alignment has drifted:

```bash
speakersync calibrate desk
```

Add `--apply` to route with the new numbers immediately. If a measurement comes
back outside 0 to 500ms, SpeakerSync refuses it rather than saving a bad
profile: that is a failed capture, not a real latency.

## 8. Save and reuse

Any `apply` with `--name` saves a profile:

```bash
speakersync profiles
speakersync load desk
```

## 9. Keep it working across reconnects

Power-cycling a Bluetooth speaker destroys its loopback. Instead of rerunning
`load` each time:

```bash
speakersync watch desk
```

This applies the profile straight away if everything is connected, then keeps
checking and reapplies the moment all of the devices are back. It waits for
*all* of them deliberately: routing to a subset would silently leave you with
one speaker and never revisit it.

Leave it running in a terminal, or install it so it starts at login:

```bash
speakersync install-service desk --enable
```

Check on it with:

```bash
systemctl --user status speakersync.service
```

If the device is off and you want sound through the rest meanwhile:

```bash
speakersync load desk --allow-missing
```

Anything skipped is listed in `speakersync status`, so a partial route never
looks like a complete one.

## 10. Check and tear down

```bash
speakersync status
speakersync stop
```

`stop` unloads every module SpeakerSync created and restores your previous
default output. Verify with:

```bash
pactl info | grep "Default Sink"
```

---

## Testing without speakers

You can exercise everything except actual sound using fake outputs:

```bash
pactl load-module module-null-sink sink_name=fake_a
pactl load-module module-null-sink sink_name=fake_b

speakersync devices
speakersync apply --sinks fake_a fake_b --delays 0 180 --dry-run
speakersync apply --sinks fake_a fake_b --delays 0 180 --name test
pactl list short modules | tail -5
speakersync status
speakersync stop
pactl list short modules | tail -5
```

The two `list short modules` calls are the real check: three new entries after
apply, all gone after stop. Null sinks discard audio, so expect silence while
the route is active.

Clean up with `pactl unload-module <index>` for each fake sink.

---

## Command reference

| Command | What it does |
|---|---|
| `speakersync doctor` | Check the environment and report problems |
| `... --calibrate` | Measure the offsets instead of passing `--delays` |
| `speakersync calibrate desk` | Re-measure offsets for a saved profile |
| `speakersync devices` | List outputs with type and adapter |
| `speakersync apply --sinks A B` | Route to the named sinks |
| `... --delays 0 180` | Per-sink offset in ms, order matches `--sinks` |
| `... --name desk` | Save as a profile |
| `... --dry-run` | Print the commands without running them |
| `speakersync load desk` | Apply a saved profile |
| `speakersync profiles` | List saved profiles |
| `speakersync forget desk` | Delete a saved profile |
| `speakersync status` | Show active route and delays |
| `speakersync stop` | Tear down and restore normal output |
| `... --allow-missing` | Route to connected sinks only, warn about the rest |
| `speakersync watch desk` | Reapply a profile whenever its devices reconnect |
| `speakersync install-service desk` | Restore a profile on login via systemd |
| `speakersync uninstall-service` | Remove that unit |

Profiles live in `~/.config/speakersync/profiles.json`.
