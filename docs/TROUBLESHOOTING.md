# Troubleshooting

Problems encountered in practice, and what fixed them. Roughly ordered from most
to least common.

---

## Pairing

### The speaker never appears in `scan on`

A scan picks up a lot of noise. Most entries look like
`[NEW] Device 4A:10:03:9A:56:F7 4A-10-03-9A-56-F7`, where the name is just the
MAC repeated. Those are phones, wearables, and BLE beacons around you. **A real
audio device broadcasts its model name.** If you do not see a name you
recognise, your speaker is not advertising.

Almost always this means it is powered on but not in pairing mode. Those are
different states: a speaker that is merely on will try to reconnect to whatever
it used last and will not accept new connections.

Hold the Bluetooth button until the LED changes from a slow pulse to a rapid
flash. Many devices chirp when they enter pairing mode. A device already paired
to a phone may need a longer hold, five seconds or more.

To see the current list without the scrolling noise:

```
scan off
devices
```

### The speaker connects to your phone instead

Turn Bluetooth off on every phone in the room before you start. A speaker in
pairing mode will still accept a device it already knows, and it will do so
silently while you are typing.

### Pasted commands get mangled

Symptoms look like this:

```
connect 55:A1:73:84:EE:6F1:73:84:EE:6F
exitetooth]# exit
```

`bluetoothctl` prints scan results asynchronously, and that output interrupts
whatever you are typing. Pasting a multi-line block into it produces duplicated
or truncated commands, and lines can execute after you have already exited,
landing in your shell instead.

Type one command at a time and wait for the response. If you must reduce the
noise, run `scan off` first.

### `br-connection-page-timeout`

```
Failed to connect: org.bluez.Error.Failed br-connection-page-timeout
```

Pairing succeeded over BLE, but the classic Bluetooth (BR/EDR) link that A2DP
needs could not be established. The device is not answering on the classic
radio.

Usual causes, in order:

1. The device dropped out of pairing mode during the exchange.
2. It reconnected to a phone mid-negotiation.
3. It is BLE-only for pairing and needs a power cycle before the classic link
   will come up.

Fix: power cycle the device (for earbuds, back in the case and out again), then
retry `connect`. It is already trusted, so it does not need pairing mode again.

If it persists:

```bash
systemctl --user restart pipewire pipewire-pulse wireplumber
sudo systemctl restart bluetooth
```

Then retry.

### Rapid Connected: yes / Connected: no flapping

```
[CHG] Device ... Connected: yes
[CHG] Device ... Connected: no
[CHG] Device ... Connected: yes
```

The device links, finds no usable audio profile, and drops. Remove and re-pair:

```
remove 55:A1:73:84:EE:6F
```

Then factory-reset the device before pairing again. For most earbuds: both in
the case, lid open, hold both touch panels about ten seconds until the LEDs
alternate red and white.

### Earbuds are harder than speakers

If you have a choice, use an ordinary Bluetooth speaker. Earbuds stack
dual-bud synchronisation, BLE-versus-classic negotiation, and case-based power
management on top of everything else, and any one of those can prevent an A2DP
connection. A plain speaker usually pairs on the first attempt.

### The MAC changes between sessions

If the second hex digit of the address is odd (`55:A1:...`, `4A:10:...`), it is
a random address rather than a fixed hardware one. Some devices rotate these.
If a device gets a new MAC after a power cycle, `trust` will not bring it back
automatically and saved profiles referencing the old sink name will break.

---

## Audio routing

### `pactl: command not found`

```bash
sudo apt install pulseaudio-utils
```

Not installed by default on Ubuntu 24.04. Check the apt output before
confirming: `pulseaudio` should be listed under "Suggested" and **not**
installed. If apt proposes removing `pipewire-pulse`, stop, because that would
replace your audio server rather than add a CLI to it.

### Only one output produces sound

First confirm audio is actually reaching both:

```bash
pactl list short sinks
```

All three (your two targets plus `speakersync`) should read `RUNNING`. If they
do, the routing works and the problem is volume or output port.

```bash
pactl set-sink-mute alsa_output.pci-0000_00_1f.3.analog-stereo 0
pactl set-sink-volume alsa_output.pci-0000_00_1f.3.analog-stereo 100%
```

Also check the hardware mute key on your keyboard, which overrides software
volume and usually has its own LED.

If the sink is RUNNING and unmuted at full volume with no sound, audio may be
going to the headphone jack instead of the internal speakers:

```bash
pactl list sinks | grep -A4 "Active Port"
pactl set-sink-port alsa_output.pci-0000_00_1f.3.analog-stereo analog-output-speaker
```

### A sink shows IDLE or SUSPENDED instead of RUNNING

The loopback is not feeding it. Tear down and reapply:

```bash
speakersync stop
speakersync load <profile>
```

### The music bypasses SpeakerSync entirely

Some players remember a specific output device and ignore the system default.

```bash
pactl list short sink-inputs
```

The sink named there should be `speakersync`. If it names a device directly, set
it in the player's own audio settings, or move the stream:

```bash
pactl move-sink-input <input-index> speakersync
```

### Mono, telephone-quality sound

The device negotiated the headset profile (HSP/HFP) instead of A2DP. Common with
anything that has a microphone, so earbuds especially.

```bash
pactl list short cards | grep bluez
pactl set-card-profile bluez_card.55_A1_73_84_EE_6F a2dp-sink
```

Note the card name uses underscores where the MAC uses colons.

### Stuttering or dropouts on Bluetooth

Ordered by how much they help:

1. **Two Bluetooth devices on one adapter.** They share radio airtime. Two SBC
   streams (~328 kbps each) usually fit; aptX HD (576) or LDAC (990) will not.
   Force SBC in `~/.config/pipewire/pipewire.conf.d/99-bluetooth-codec.conf`:

   ```
   context.properties = {
       bluez5.codecs = [ sbc ]
   }
   ```

   Then `systemctl --user restart pipewire pipewire-pulse wireplumber`.

2. **Raise the base latency.** More buffer absorbs scheduling jitter:
   `--base-latency 80` or higher.

3. **Move your WiFi to 5GHz.** 2.4GHz WiFi and Bluetooth share spectrum. A
   MiFi or router sitting next to the laptop is a common cause.

4. **Add a second Bluetooth adapter.** A USB dongle appears as `hci1` and
   carries its own stream with no contention. This is the real fix for three or
   more devices.

5. **Turn off scanning.** An active `scan on` consumes radio time you need for
   audio.

### The two outputs echo

Your delay offset is wrong. The wired device needs the larger value, since it
must wait for Bluetooth. Adjust in 40ms steps, then narrow.

If both `--delays 0 0` and `--delays 0 180` sound the same, you probably cannot
hear the second output clearly enough to judge. Raise its volume or use wired
headphones on one ear so both signals reach you distinctly.

---

## Recovery

### Audio is broken and you are not sure why

```bash
speakersync stop
pactl set-default-sink alsa_output.pci-0000_00_1f.3.analog-stereo
```

If that is not enough, restart the whole audio stack:

```bash
systemctl --user restart pipewire pipewire-pulse wireplumber
```

This is safe, takes a second, and clears any state regardless of what caused it.

### Orphaned modules left behind

```bash
pactl list short modules | grep -E "speakersync|loopback"
pactl unload-module <index>
```

Unload in reverse order, loopbacks before the null sink. A PipeWire restart also
clears them, since modules do not survive it.

### Everything looks wrong after editing the code

If you installed with `pipx` and then edited the source, you are running two
different copies. `pipx` does not pick up changes:

```bash
pipx reinstall speakersync
```

Or install editable in a venv for development.

A plain `pip install .` into a venv has the same problem in a form that is
harder to spot, because it can look fixed from the project directory. The
console script runs with its own directory on `sys.path`, not yours, so it
loads the copy in `site-packages`. A `python -c` check run from the project
directory loads your source instead, because the current directory comes
first. The two then disagree, and the import check says the edit is live while
the command keeps the old behaviour.

Ask the command itself, from somewhere else:

```bash
cd /tmp && python -c "import speakersync.routing as r; print(r.__file__)"
```

A path inside `site-packages` means a stale copy. Reinstall it editable:

```bash
pip install -e . --no-deps --force-reinstall
```

### The systemd unit does not start at login

```bash
systemctl --user status speakersync.service
journalctl --user -u speakersync.service -n 50
```

It must be a **user** unit, never a system one: the sound server is a per-user
session service and a system unit cannot reach it.

If it works when you start it by hand but not at login, the usual cause is that
your user session does not linger:

```bash
loginctl enable-linger $USER
```

If it starts before the audio stack is ready, it will log a failure and retry,
because the unit sets `Restart=on-failure`. Repeated restarts that never settle
usually mean the profile names a device that is not connected.

### Audio comes back a few seconds after `speakersync stop`

This should not happen. `stop` records that you meant it, and any running
watcher holds off until you route again. If audio does return, something other
than `watch` is reapplying it, or the pause marker cannot be written:

```bash
ls ~/.config/speakersync/
systemctl --user status speakersync.service
```

To resume after a stop, route again:

```bash
speakersync load desk
```

### `watch` is running but nothing happens when the speaker returns

`watch` only reapplies when **every** device in the profile is present. Check
what it is waiting for:

```bash
speakersync profiles
pactl list short sinks
```

A Bluetooth device whose MAC rotates comes back under a different sink name, so
the profile no longer matches. See "The MAC changes between sessions" above.

Note also that `pactl subscribe` events are unreliable under pipewire-pulse, so
`watch` may take up to its interval (3 seconds by default) to notice. Shorten
it with `--interval` if that matters.

### Routing covers fewer devices than expected

```bash
speakersync status
```

Anything listed as `(skipped)` was not connected when the route was applied,
which happens with `--allow-missing`. Reconnect it and reapply.

If `status` warns that some modules are no longer loaded, a device went away
and took its loopback with it. Reapply the profile, or `speakersync stop` to
clear the stale state.

### Calibration says it cannot record, or finds no capture device

`sounddevice` imports successfully as soon as `libportaudio2` is present, but
PortAudio reaches a PulseAudio or PipeWire server through the ALSA bridge,
which is a separate package. Without it PortAudio sees no devices at all and
recording fails from inside the library.

```bash
speakersync doctor
```

The calibration-extras line reports the count, so a healthy machine says how
many capture devices it found. If it says none:

```bash
sudo apt install libasound2-plugins
```

Confirm the server itself has a source, which is a different question from
whether PortAudio can reach it:

```bash
pactl list short sources
```

### Calibration returns 0ms, or a suspiciously round number

A capture that never contained the chirp used to be averaged in with the good
ones. It is now discarded, and a run that discards any says so:

```
note: discarded 2 of 5 captures for bluez_output.55_A1_73_84_EE_6F.1 as
unusable; measured from the remaining 3
```

An occasional discard is normal. Most or all of them discarded means the
microphone is not hearing the speaker: raise the playback volume, move the
microphone nearer, and keep the room quiet. The command stops with that advice
rather than saving a profile marked calibrated that carries a number nothing
measured.

To check the maths without speakers, route a null sink through a loopback with
a known delay and calibrate against that. Injected 60ms, 180ms and 300ms should
come back proportional; a constant offset or a wrong scale points at the chirp,
the correlation, or the sample-to-millisecond conversion.

### `systemctl --user` reports the unit as not-found but it is still listed

An older build of `uninstall-service` removed the unit file without disabling
it first, stranding a symlink that points at nothing:

```bash
ls -l ~/.config/systemd/user/default.target.wants/speakersync.service
```

Remove it and reload:

```bash
rm ~/.config/systemd/user/default.target.wants/speakersync.service
```

```bash
systemctl --user daemon-reload
```

Current builds disable before removing, so this cannot recur.

### Running as root

`pactl` fails under `sudo`, because the audio server is a per-user session
service and root is not that user. Run unprivileged. If you genuinely need root:

```bash
XDG_RUNTIME_DIR=/run/user/$(id -u) pactl info
```

---

## Useful diagnostics

```bash
pactl info                                    # server type and default sink
pactl list short sinks                        # all outputs and their state
pactl list short modules                      # what is currently loaded
pactl list short sink-inputs                  # which sink each app feeds
pactl list sinks | grep -E "Name:|api.bluez5" # codecs per device
bluetoothctl devices Connected                # connected Bluetooth devices
busctl tree org.bluez --list                  # adapters and device paths
pw-link -l                                    # the live PipeWire graph
journalctl --user -u pipewire -n 50           # recent audio server logs
pactl list short sources                      # capture devices the server has
systemctl --user status speakersync.service   # the watcher unit, if installed
journalctl --user -u speakersync -n 50        # what the watcher has been doing
```
