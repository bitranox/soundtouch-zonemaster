# Configuration


The service reads its settings through
[`lib_layered_config`](https://github.com/bitranox/lib_layered_config). Six layers are merged in a
fixed order, and a command-line option overrides all of them:

```
defaults -> app -> host -> user -> dotenv -> env -> command line
```

The settings are split by scope, one section per file, so a change to one concern is a change to
one file:

```
config.toml                  the header: which layers exist and in what order
config.d/10-zone.toml        [zone]        what this master is on the network
config.d/25-database.toml    [database]    where the house database is, and its password
config.d/30-registry.toml    [registry]    where the speaker list comes from
config.d/40-membership.toml  [membership]  who may join, and when a box stops counting
config.d/45-library.toml     [library]     the station library: where it comes from, when it updates
config.d/50-dialling.toml    [dialling]    how a channel number is typed on the preset keys
config.d/55-volume.toml      [volume]      how long a joining box's volume takes to climb back up
config.d/60-switch.toml      [switch]      how quickly the switch row in the house database
                                           is noticed
config.d/65-web.toml         [web]         the web page: who may open it, its address and port,
                                           its names
config.d/70-observer.toml    [observer]    each speaker's notification channel
config.d/80-prototype.toml   [prototype]   the prototype master, and the boxes it must never touch
config.d/90-mpd.toml         [mpd]         the Music Player Daemon beside the service
```

Write yourself a copy of that whole tree, then read back what the merged answer is and which file
produced each value:

```bash
soundtouch-zonemaster-service config-deploy --target user   # ~/.config/soundtouch-zonemaster/: the header and every scope file
soundtouch-zonemaster-service config                        # every value, with its source
soundtouch-zonemaster-service config --section registry     # one scope
soundtouch-zonemaster-service --json config --redact        # the same, parseable, secrets masked
```

`--json` and `--json-bare` belong to the group and go BEFORE the subcommand; `--section` and
`--redact` are `config`'s own and go after it. A scope that no layer has set - `zone` and `database`
on a machine nobody has configured yet - is reported as empty rather than refused; only a name
this program does not read at all is an error.

Each file documents its own settings: what the default is, what the setting does, when to change
it, and what changing it costs. It also names the environment variable that overrides each one.
The prefix is `SOUNDTOUCH_ZONEMASTER___`, and the segments of a key are joined by double underscores, so
`registry.poll_s` is set by `SOUNDTOUCH_ZONEMASTER___REGISTRY__POLL_S`.

You are not obliged to keep that layout. The loader merges every file key by key, so a deployed
`config.d/` file may be deleted, or a section moved into `config.toml`, without changing what the
service reads.

## Private settings in a checkout

The tracked files hold public defaults only. Values that belong to one house - its addresses, its
file paths, the boxes the prototype must never touch - go into an override file in the SAME
directory, named `9N-<scope>-rnhome.toml` (for example `91-zone-rnhome.toml` beside
`10-zone.toml`). Every `*.toml` in a `.d` directory is merged in sorted order, so the higher number
wins over the default; the `-rnhome` suffix is gitignored, so the file never leaves the machine.
Each one has a tracked `*-rnhome.toml.example` beside it that shows its shape. The research
scripts read `research/defaultconfig.toml` and `research/defaultconfig.d/` the same way.

The same convention holds the private name list, `tools/public_redactions-rnhome.txt`: every name
of the house, its machines and its device ids. A test in the gate fails if any tracked file holds
one of them, and skips where the list is absent (see `tools/public_redactions.example.txt`).

## The settings every machine needs

Two settings have no default at all, because they describe one deployment: the address to bind,
and the house database (`[database] url`, a plain path for SQLite or a `postgresql+psycopg://`
URL for PostgreSQL). Give them in a config file, in the environment, or on the command line. A
setting missing from every layer is refused at startup and names itself. A third, the device id,
falls back to the host's own MAC.

## The house database

The service keeps its state, the channel list, the switch, the preferences and the station library
in one database. It creates it on its first start and brings its schema up to date on every later
one; the commands that read or change it from the command line never create one (see
[Usage](usage.md#the-commands-that-work-on-the-database)).

PostgreSQL support needs the package installed with its `postgres` extra (`uv tool install
--python 3.15 --managed-python "soundtouch-zonemaster[postgres]"`); it is built against the same schema as SQLite. How the store tests run against PostgreSQL is in [Testing](testing.md#postgresql-store-tests).

The PostgreSQL password is its own setting, `[database] password`
(`SOUNDTOUCH_ZONEMASTER___DATABASE__PASSWORD`), and never part of the URL: a URL carrying one is
refused, because the URL is shown by `config`, envelopes and logs. On a real machine put it in the
host file (mode 0600, owned by the service's user) or in a 0600 environment file the systemd unit
names with `EnvironmentFile=`. There is no command-line option for it, since a command line is
visible to every user of the machine; `--set database.password=...` overrides it for one run and
is just as visible, so it suits a test rather than a deployment.
`config` always shows it masked, with or without `--redact`, and every other key under `[database]`
but `url` too, since a stray key there is most likely the password misspelled. Left empty, nothing
is passed to the driver and the PostgreSQL client finds the password itself in `~/.pgpass`, the
file `PGPASSFILE` names, or `PGPASSWORD`. A password given for a SQLite database is refused.

The configured password goes only with the configured database: a `--database` typed on the command
line that is not exactly `[database] url` is opened without it (the PostgreSQL client's own sources
still apply), and one line says so. A SQLite copy or another server can then be named for one
command without the configured server's password following it there.

## The channel list

The house's own channels live in the database. The first speaker somebody switches on fills
channels 1 to 6 from its presets. Everything else is done by exporting the list, editing the file
and importing it again; the import checks every channel and refuses a file it cannot use whole,
and it is refused while the service runs:

```bash
soundtouch-zonemaster-service channels export --output channels.json
# edit channels.json, stop the service, then:
soundtouch-zonemaster-service channels import channels.json
```

The file is one JSON object holding a `channels` array, one object per channel:

| Field           | Meaning                                                                                            |
|-----------------|----------------------------------------------------------------------------------------------------|
| `number`        | the number dialled on the preset keys: digits 1 to 6 only, at most three of them                   |
| `name`          | what the channel is called                                                                         |
| `kind`          | `radio` (an internet stream) or `mpd` (a playlist or directory MPD plays)                          |
| `url`           | where its sound comes from: the station's address, or MPD's `httpd` output for an `mpd` channel    |
| `mpd_entry`     | `mpd` only: a stored MPD playlist. An `mpd` channel names this or `mpd_directory`, exactly one     |
| `mpd_directory` | `mpd` only: a directory under MPD's music directory, played in its own order, video files left out |
| `in_rotation`   | whether next and previous step onto it (default `true`); a held thumb changes it                   |
| `end`           | `mpd` only: `wrap` (default) starts again at the end, `stop` falls silent and forgets the place    |

A number of four or more digits starting with 2 or 3 belongs to the station library, so the house
list never holds one, and an import with one is refused.

A channel's `url` is where its sound comes from. For a radio channel, prefer the form the
replacement service writes speaker presets in, a relative Orion location:
`/station?data=<query-escaped base64 of {"name", "imageUrl", "streamUrl"}>`. It is relative to
the `LOCAL_INTERNET_RADIO` base URL in the service's BMX registry
(`<[registry] url>/bmx/registry/v1/services`), which is how a speaker completes it, and the
master reads the same registry once per run to do the same; if the registry cannot be read
within 2 s it uses `<[registry] url>/core02/svc-bmx-adapter-orion/prod/orion`, logs that, and
leaves the registry alone for a minute: the first station start or speaker document after that
asks it again (there is no timer). The channel keeps the location as written. What a
speaker is sent, in a `/select` or in the item the zone shows its slaves, is the absolute
location only once the registry has named its base - what the speaker would compute from its
own registry - and otherwise the location as written, for the speaker to complete through its own
registry: before the first registry read answers, and for as long as the registry cannot be read.
Speakers are proven to resolve a stored relative preset; whether one resolves a relative location
sent in a `/select` has not been measured on a real speaker yet. What a speaker is sent is never
the fallback, and building it never waits for the registry. The service reads the registry in the
background as it starts, so the base is normally known before the first box is switched on.
The absolute form (that base URL plus `/station?data=...`), the older `/custom/v1/playback/...`
URLs and any other `http://` or `https://` URL still work; any other bare path is refused.

## MPD channels

An `mpd` channel plays music or audiobooks from your own collection through the
[Music Player Daemon](https://www.musicpd.org/) running beside the service. The service only tells
MPD what to play; the speakers fetch the sound from MPD's `httpd` output, an HTTP MP3 stream, so
MPD needs one, and every `mpd` channel's `url` is that output's address (for example
`http://192.0.2.10:8000`, the machine's LAN address, not `127.0.0.1`). The service reaches MPD's
control port through `[mpd] host` and `[mpd] port` (`127.0.0.1:6600` by default). A channel names
either a stored playlist (`mpd_entry`) or a directory (`mpd_directory`). A directory's video files
(`.mp4`, `.m4v`, `.mkv`, `.avi`, `.mov`, `.webm`) are left out, and the log says how many each time
the channel is loaded; a playlist plays what it names. A room that is out of multiroom cannot dial
an `mpd` channel, because MPD has one output for the whole house. The house remembers the place in
each channel, and `[mpd] rewind_s` is how far back it starts when the house returns to it.

## The station library

The station library is downloaded once a day from a public data repo on GitHub,
[`bitranox/soundtouch-zonemaster-stations`](https://github.com/bitranox/soundtouch-zonemaster-stations)
(`[library] repo`), and stored in the house database. The first update runs a minute after the
service starts; after that it runs at a minute of the day derived from the device id, so houses
sharing the data repo do not all ask it at once (`[library] update_minute` fixes it). A house whose
download fails keeps the library it had.

Set `[library] house_countries` BEFORE the first update, for example `["AT", "DE"]`. Those
countries' stations stand first on every style shelf, and their country shelves get the first
country numbers (311, 312, and so on). The first update gives the country numbers, and a number
once given is never changed, so a list set or changed later moves no number already given.
`soundtouch-zonemaster-service library shelves` lists the shelves with their numbers.

`soundtouch-zonemaster-service library status` says which library the house holds, and
`library show NUMBER` what a library number plays now. Before a library station plays, the house
listens to it: one that gives no sound within `[library] no_audio_s` (5 s) is passed over for
another station of its shelf, at most `[library] fallback_tries` (3) times: backwards along the
shelf when Previous led to it, forwards for Next and for a dialled number. The house fetches a
library station only from public addresses; one that points into a private network is refused.

## Preferences

Six settings are PREFERENCES: a value may be set in the house database, where it overrides every
config layer and the command line for as long as it stays set.

| Name                          | What it decides                                                         |
|-------------------------------|-------------------------------------------------------------------------|
| `dialling.window_s`           | the pause that ends a dialled number                                    |
| `dialling.hold_threshold_s`   | how long a key must be down to count as held                            |
| `mpd.rewind_s`                | how far back an MPD channel starts when the house returns to it         |
| `volume.fade_s`               | how long a joining speaker's volume takes to climb back up              |
| `membership.consoles_allowed` | the Lifestyle consoles allowed into the zone (a JSON list)              |
| `membership.idle_off_min`     | the minutes a paused house keeps its speakers on (1 to 1440; 0: always) |

```bash
soundtouch-zonemaster-service prefs                                # all six, and who decides each
soundtouch-zonemaster-service prefs set volume.fade_s 1.5
soundtouch-zonemaster-service prefs set membership.consoles_allowed '["AABBCC000001"]'
soundtouch-zonemaster-service prefs unset volume.fade_s            # the config layers decide again
```

The web page sets them too, in its [settings](web-interface.md#the-settings), and a calibration on
the remote sets the two dialling preferences. `config` shows a stored preference
too, over the file value it replaces.

## The web page

The page is off until `[web] allowed_subnets` names a subnet; `[web] bind_ip` (empty: the zone's
own `zone.bind_ip`), `[web] port` (8400) and `[web] host_names` decide where it answers and by what
names, and `[web] volume_step` (2) how far its volume buttons move the house. Set `[web] bind_ip = "0.0.0.0"` to reach the page on every IPv4 address of the machine, a
tailnet's included (`"::"` for IPv6 as well), and name that address in `host_names`; `zone.bind_ip` stays the zone's. What it shows,
and what each of the five settings does, is in [Web interface](web-interface.md#turning-it-on).

## Lifestyle consoles

A Bose Lifestyle console is left out of the zone and not even watched, unless its device id is in
`membership.consoles_allowed`. Sending one the power command the service uses to wake a speaker
switches its INPUT instead, so a service that reached one could change what somebody in that room
is doing. List a console only if it should play with the house. A speaker that has said nothing for
`[membership] unreachable_timeout_s` (900 s) stops counting as a member.
