# Operating with the remote

While the service holds the house, the SoundTouch remote (or the keys on a speaker) is its control.
Every key below works at any speaker that is in multiroom; what a key does at a speaker that is
asleep, out of multiroom, or while the house is switched off is in
[Key mappings](../../keymappings.md), state by state.

Two timings decide every gesture. A **pause** of 0.8 s after a key comes back up ends a number or
a run of steps. A key held down for 1.0 s is a **hold**, and acts at that moment; anything shorter
is a **tap**. Both can be measured on your own hand (calibration, below) or set in
`[dialling]`.

## Preset keys 1 to 6: dial a number

The six preset keys are the digits of a channel number. Press the digits one after another and
wait: the number is read once the pause has passed.

| Number                                      | What plays                                                                                  |
|---------------------------------------------|---------------------------------------------------------------------------------------------|
| `1` to `6`, then `11` to `66`, `111` and up | The house's own channels, each under the number its channel list gives it. `1` `1` is 11.   |
| four or more digits starting with `2`       | The station library, by music style: `2` + the style's shelf + a rank. `2111` is the first. |
| four or more digits starting with `3`       | The station library, by country: `3` + the country's shelf + a rank. `3111` is the first.   |

On a library shelf, ranks `1` to `6` are the shelf's current top six, so `2111` is always the
style's best station today. Longer numbers are a station's permanent number on that shelf and never
change. `soundtouch-zonemaster-service library status` says which library the house holds (its
commit in the data repo, when it was loaded, how many stations), and `library show 2111` says what
a number plays now. Which music style sits on which style shelf is set by `styles.json` in the
[data repo](https://github.com/bitranox/soundtouch-zonemaster-stations); the country numbers are
given at the house's first library update. `library shelves` lists both kinds of shelf with their
numbers. A library station is listened to before the house switches to it; one that gives no sound
within 5 s is passed over for another station of its shelf: the one before it when Previous led
there, the one after it for Next and for a dialled number.

A dialled number switches the WHOLE house. A number no channel has, or the channel already
playing, does nothing. At a speaker in standby, a preset key wakes it: it joins what the house is
playing, or chooses the channel when nothing plays yet.

**Do not hold a preset key.** About 2 s down makes the speaker's own firmware store what is playing
into that preset, and on real speakers this has also emptied or rewritten another preset slot. The
changed preset list the speaker sends afterwards dials nothing; the log names it. Whether the hold
also counts as a tap of that digit has not been confirmed on a real speaker.

## Next and previous

| Playing           | Tap                                                                | Hold                                                                                                    |
|-------------------|--------------------------------------------------------------------|---------------------------------------------------------------------------------------------------------|
| a radio channel   | The next or previous channel in the rotation, for the whole house. | The same as a tap.                                                                                      |
| an MPD channel    | The next or previous file of its playlist or directory.            | Next: the first file of the next directory. Previous: the start of this directory, then the one before. |
| a library station | The next or previous station on its shelf.                         | The same as a tap.                                                                                      |

Taps inside one pause add up: three taps of next jump three ahead, next then previous does nothing.
Every list wraps at both ends. On an MPD channel, next and previous never leave the channel: dial a
number to leave it. While MPD does not answer, for example in the middle of a channel start, a step
pressed is given up after about 2 seconds, and the log says so.

## Thumbs up and thumbs down

| Gesture   | Thumbs up                                                              | Thumbs down                                                 |
|-----------|------------------------------------------------------------------------|-------------------------------------------------------------|
| tap once  | The volume keys turn the whole house for the next few seconds (below). | The same.                                                   |
| tap twice | Takes this speaker back into multiroom, if the house still hears it.   | Takes THIS speaker out of multiroom: it plays on by itself. |
| hold      | Puts the playing channel back into the rotation.                       | Takes the playing channel out of the rotation.              |

The **rotation** is the set of channels next and previous step through. A channel taken out keeps
its number and can still be dialled. A library station has no rotation, so a held thumb there
changes nothing.

A speaker taken **out of multiroom** leaves the group and plays the same channel on its own; its
preset keys then dial for that room alone. An MPD channel cannot be dialled there: MPD plays one
thing for the whole house, so the number is refused, the log says why, and the service changes
nothing in that room. The speaker itself still reacts to its preset keys: it starts its own preset
for a key pressed, so the room may be playing that afterwards. Its thumbs no longer reach the house,
so the way back is to **switch it off and on again**: a speaker switched on is in multiroom again.

## Volume, mute, power and source

| Key                     | What happens                                                                                                                       |
|-------------------------|------------------------------------------------------------------------------------------------------------------------------------|
| volume up / down        | That room only. Within 4 s of a single thumb tap, the step moves every speaker in the house.                                       |
| mute                    | That room only.                                                                                                                    |
| power on                | The speaker wakes and, playing internet radio, joins what the house plays; a speaker that had been taken out is back in multiroom. |
| power off               | The speaker goes to standby and leaves the group; the rest of the house plays on.                                                  |
| source (AUX, Bluetooth) | The speaker leaves the group and is left alone, so nobody listening on an input is overridden.                                     |

**House volume, step by step:** tap thumbs up (or down) once, then use volume up or down at the
same speaker. Every other speaker moves by the same step from its own level, so a quieter room
stays quieter. Each volume press keeps the house volume active for another 3 s; after that the
volume keys belong to the room again. Pressing both keys at once does not work, because the remote
sends only the first key held. A speaker that is off is owed the step and takes it when it next
joins.

## While the house is paused

A pause comes from the web page: every speaker in the group is quiet and a music channel stands
where it was. The remote still works at every speaker:

- **A number, next or previous** ends the pause and plays it, each speaker at its own volume. The
  music channel that was paused goes on a little before its place; any other channel starts as usual.
- **Power on** at a speaker that is off ends the pause for the whole house.
- **Volume up** at a quiet speaker ends the pause for the whole house too. The first press only brings
  the music back, every speaker at the volume it had before the pause. Keep the key down, or press
  again, and that speaker gets louder from there as usual; after a tapped thumb the others move
  with it. Volume down at a quiet speaker does not end the pause.
- **Thumbs** do what they always do. A speaker taken out of multiroom while the house is paused gets
  its own volume back; the others stay quiet. On a music channel it stays silent until the pause
  ends, because the house has one player for it.
- **Power off** sends that speaker to standby, as always; the others stay paused.

## Calibration: next, previous, next, previous

At a speaker in the group, press next, previous, next, previous within 4 s. The music restarts:
the calibration has begun. Now press preset keys the way you would dial a number; nothing is
dialled. 3 s after the last press (or 30 s after the start) the music restarts again, and the pause
and the hold time are set from how you pressed. `soundtouch-zonemaster-service prefs` shows the
values, and `prefs unset` gives them back to the configuration files.
