# soundtouch-zonemaster

<!-- Badges -->
[![CI](https://github.com/bitranox/soundtouch-zonemaster/actions/workflows/default_cicd_public.yml/badge.svg)](https://github.com/bitranox/soundtouch-zonemaster/actions/workflows/default_cicd_public.yml)
[![CodeQL](https://github.com/bitranox/soundtouch-zonemaster/actions/workflows/codeql.yml/badge.svg)](https://github.com/bitranox/soundtouch-zonemaster/actions/workflows/codeql.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://github.com/bitranox/soundtouch-zonemaster/blob/main/LICENSE)
[![Open in Codespaces](https://img.shields.io/badge/Codespaces-Open-blue?logo=github&logoColor=white&style=flat-square)](https://codespaces.new/bitranox/soundtouch-zonemaster?quickstart=1)
[![PyPI](https://img.shields.io/pypi/v/soundtouch-zonemaster.svg)](https://pypi.org/project/soundtouch-zonemaster/)
[![PyPI - Downloads](https://img.shields.io/pypi/dm/soundtouch-zonemaster.svg)](https://pypi.org/project/soundtouch-zonemaster/)
[![Python](https://img.shields.io/badge/python-3.15-blue.svg)](https://www.python.org/)
[![Code Style: Ruff](https://img.shields.io/badge/Code%20Style-Ruff-46A3FF?logo=ruff&labelColor=000)](https://docs.astral.sh/ruff/)
[![Types: pyright strict](https://img.shields.io/badge/types-pyright%20strict-2A6DB2.svg)](https://microsoft.github.io/pyright/)
[![codecov](https://codecov.io/gh/bitranox/soundtouch-zonemaster/branch/main/graph/badge.svg?token=e6FXPF11l5)](https://codecov.io/gh/bitranox/soundtouch-zonemaster)
[![security: bandit](https://img.shields.io/badge/security-bandit-yellow.svg)](https://github.com/PyCQA/bandit)

**A software zone master for Bose SoundTouch speakers, and the measured protocol description behind it**

A Python program that plays the master's part in a SoundTouch zone, so that Bose speakers play
together again without the Bose cloud, and the zone protocol behind it: Bose never documented how a
master feeds synchronised audio to its slaves, so it is written down here from captures of real
speakers.

## Why soundtouch-zonemaster?

Bose switched off the SoundTouch cloud, and with it the app that grouped speakers into rooms and
the internet radio behind the presets. The speakers themselves still work. soundtouch-zonemaster
runs on a small Linux machine in your home and gives them back what the cloud took away, and more:

- **Multiroom again.** Every speaker you switch on joins the same stream, in sync, and a speaker
  that joins later fits in without an echo. A speaker you set to AUX or Bluetooth is left alone.
- **Radio stations by country and by genre.** A station library of tens of thousands of internet
  radio stations, sorted onto shelves by music style and by country. It lives in its own public
  data repo, [soundtouch-zonemaster-stations](https://github.com/bitranox/soundtouch-zonemaster-stations),
  and the service fetches the newest version every day. Dial a
  shelf and rank on the remote's preset keys; every station is checked for sound before the house
  switches to it. The library comes with the next release; see the [changelog](https://github.com/bitranox/soundtouch-zonemaster/blob/main/CHANGELOG.md).
- **Your own channels.** Your favourite stations get channel numbers of their own, 1 to 6 and on up
  to 666, in the order you choose.
- **Your own music and audiobooks, through MPD.** The [Music Player Daemon](https://www.musicpd.org/)
  on the same machine plays your own collection to every speaker: a playlist or a whole folder is
  one channel number, next and previous step through its files, a held key jumps to the next
  album or book, and every channel remembers where you stopped, so an audiobook carries on where
  it left off.
- **The remote does it all, with no app and no phone.** Any number of radio stations, playlists
  and audiobooks is a number dialled on the preset keys. The same remote steps through channels and
  chapters, turns the whole house louder or quieter, and takes a room out of the group or brings it
  back. So the whole house is usable by people who do not use smartphone apps or are not at ease
  with technology: see [Operating with the remote](https://github.com/bitranox/soundtouch-zonemaster/blob/main/docs/guide/remote.md).
- **A web interface for phone and tablet**: browse, search and play the stations, keep favourites
  and turn the house on, off, louder or quieter from the sofa. See [Web interface](#web-interface).

Nothing is installed on the speakers and no firmware is changed. How the master does it, the
protocol and the measurements behind it, is in [How it works](https://github.com/bitranox/soundtouch-zonemaster/blob/main/docs/guide/how-it-works.md).

## Planned

**Planned: any non-bose speaker can join the zone.** The same protocol works in the other direction too. A
Raspberry Pi or any small Linux box with speakers attached will be able to act as a SoundTouch
device of its own: it shows up like a real speaker, joins the zone and plays in sync with the
others. That gives a Bose speaker with broken electronics a second life on new hardware, and it
lets your stereo or an old boom box play along with the rest of the
house. This is not built yet.

**Planned: stereo, and maybe 5.1, from several speakers in one room.** Today every speaker in the
zone plays the same full mix. With two speakers in one room, one will play the left channel and
the other the right, kept in step by the same timeline that keeps the rooms together; with enough
speakers, a surround layout such as 5.1 may follow. This is not built yet either.

## Quick start

The master runs on Python 3.15 and Linux, and must be on the same LAN as the speakers. uv installs
it with a Python 3.15 of its own. Nothing is installed on the speakers and no firmware is changed.

```bash
uv tool install --python 3.15 --managed-python soundtouch-zonemaster   # both commands on the PATH
soundtouch-zonemaster-service config-deploy --target user              # your own copy of every setting
soundtouch-zonemaster-service --bind-ip 192.0.2.10 --database ~/house.sqlite
```

The service does not take speaker addresses: it asks a self-hosted SoundTouch cloud replacement
who the speakers are, so that replacement has to run first. The service is built against
[AfterTouch](https://github.com/gesellix/Bose-SoundTouch) by gesellix, which stands in for the
Bose cloud the speakers talk to and keeps the device list the service reads (`[registry] url`,
`http://127.0.0.1:8000` unless you change it). To set AfterTouch up and point your speakers at it,
use [soundtouch-decloud](https://github.com/bitranox/soundtouch-decloud): a guided setup that an AI
assistant runs with you step by step. It checks what your machine is missing, explains each step in
plain words, and asks before it changes anything on a speaker, so that internet radio and the presets work again. The service holds the
zone until it is stopped. [Installation](https://github.com/bitranox/soundtouch-zonemaster/blob/main/docs/guide/installation.md) has the PostgreSQL extra, a development clone,
and a cooldown against hijacked releases; [Usage](https://github.com/bitranox/soundtouch-zonemaster/blob/main/docs/guide/usage.md) runs the prototype master and the service under
systemd.

## Operating with the remote

The SoundTouch remote (or the keys on a speaker) controls the whole house, no app needed:

- **Preset keys 1 to 6** dial a channel number: `1` to `666` are your own channels, four digits
  starting with `2` or `3` a station from the library by style or by country.
- **Next and previous** step through the channels, or through the files of an MPD channel; held,
  they jump to the next album or book.
- **Thumbs up or down**, tapped once, then volume: the whole house louder or quieter. Tapped
  twice: this room out of the group, or back in. Held: the channel into or out of the rotation.

[Operating with the remote](https://github.com/bitranox/soundtouch-zonemaster/blob/main/docs/guide/remote.md) describes every key, and
[Key mappings](https://github.com/bitranox/soundtouch-zonemaster/blob/main/keymappings.md) what each one does in every state of the speaker and the house.

## Web interface

The service serves a web page for phone and tablet: browse the station library by country and by
genre, search, play a station, keep favorites, switch the house and turn its volume, and switch
each speaker on or off, into multiroom or on its own, louder or quieter. It is off until `[web] allowed_subnets` names your network.

![Now playing, on a phone](https://raw.githubusercontent.com/bitranox/soundtouch-zonemaster/main/docs/images/web-interface/now-playing.png)

[Web interface](https://github.com/bitranox/soundtouch-zonemaster/blob/main/docs/guide/web-interface.md) shows every screen and how to turn the page on.

## Documentation

| Page                                                                                                          | What it covers                                                                                        |
|---------------------------------------------------------------------------------------------------------------|-------------------------------------------------------------------------------------------------------|
| [How it works](https://github.com/bitranox/soundtouch-zonemaster/blob/main/docs/guide/how-it-works.md)        | how the master stands in for a SoundTouch speaker, where the protocol description comes from, scope   |
| [Installation](https://github.com/bitranox/soundtouch-zonemaster/blob/main/docs/guide/installation.md)        | uv with its own Python 3.15, a development clone, and the protection a lock file and a cooldown give  |
| [Configuration](https://github.com/bitranox/soundtouch-zonemaster/blob/main/docs/guide/configuration.md)      | the six configuration layers, one file per scope, private values, the house database and its password |
| [Usage](https://github.com/bitranox/soundtouch-zonemaster/blob/main/docs/guide/usage.md)                      | running the prototype master and the service under systemd, reserved ports, the remote's keys         |
| [Operating with the remote](https://github.com/bitranox/soundtouch-zonemaster/blob/main/docs/guide/remote.md) | every key on the remote, and what it does for the whole house                                         |
| [Key mappings](https://github.com/bitranox/soundtouch-zonemaster/blob/main/keymappings.md)                    | what every remote key does, in every state of the box and the house                                   |
| [Web interface](https://github.com/bitranox/soundtouch-zonemaster/blob/main/docs/guide/web-interface.md)      | the web page: turning it on, who may open it, every screen and the JSON behind it                     |
| [Testing](https://github.com/bitranox/soundtouch-zonemaster/blob/main/docs/guide/testing.md)                  | the gate, pytest alone, the hardware and PostgreSQL tests, the guards, and what CI runs               |
| [Development](https://github.com/bitranox/soundtouch-zonemaster/blob/main/docs/guide/development.md)          | the recovered protobuf schemas, the repository layout, protocol rules, regenerating the protobuf code |
| [Changelog](https://github.com/bitranox/soundtouch-zonemaster/blob/main/CHANGELOG.md)                         | what changed, and why                                                                                 |

The protocol research report, the measured description of the zone protocol and how each claim was
measured, is kept on the development machine while development continues and is published in
anonymized form when it is finished.

## Acknowledgements

The speakers, and the people who kept using them after the service they were sold with was switched
off.

## License

This software is licensed under the [MIT License](https://github.com/bitranox/soundtouch-zonemaster/blob/main/LICENSE). The recovered schemas are Bose's,
included here as the interface description a second implementation needs.
