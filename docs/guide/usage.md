# Usage

## Before the first start

- **A SoundTouch cloud replacement.** The service asks it who the speakers are and does not take
  speaker addresses itself. It is built against
  [AfterTouch](https://github.com/gesellix/Bose-SoundTouch) by gesellix, whose device list it reads
  at `<[registry] url>/api/setup/devices` (`http://127.0.0.1:8000` by default). Set that up first,
  following its own documentation.
- **The network.** The speakers connect back to the master on the address you give as
  `--bind-ip`: TCP 8090, 40002, 40003 and 40030, and UDP 40005. The master in turn reaches every
  speaker on its own HTTP port 8090 and its notification WebSocket on 8080 (`[observer] port`).
  A firewall between them must let all of these through. The web page, once turned on, answers
  on TCP 8400 (`[web] port`) at the same address (see [Web interface](web-interface.md)).
- **Reserved ports.** The protocol fixes the master's ports, and 40002, 40003, 40005 and 40030 lie
  inside Linux's default ephemeral range (32768 to 60999). Any outbound connection, including the
  service's own long-lived WebSockets to the speakers, can be handed one as its source port, and
  the master then cannot bind it until that connection ends. Reserve them on the machine that runs
  the master:

  ```bash
  echo 'net.ipv4.ip_local_reserved_ports = 40002-40003,40005,40030' | sudo tee /etc/sysctl.d/60-zonemaster-reserved-ports.conf
  sudo sysctl --system
  ```

## Running the service

```bash
soundtouch-zonemaster-service --bind-ip 192.0.2.10 --database /var/lib/soundtouch-zonemaster/house.sqlite
```

The service creates the house database on its first start and brings its schema up to date on
every later one. It then holds the zone until it is stopped: every speaker that is switched on to
internet radio is taken into the group, and the remote controls the house (see
[Key mappings](../../keymappings.md)).

**The first speaker somebody switches on fills the channel list.** Its six presets become the
house's channels 1 to 6. More channels, an MPD channel or a different number are added by
exporting the channel list, editing it and importing it again (see
[Configuration](configuration.md#the-channel-list)).

### The switch

The house database holds one switch. While it is off, the service stands the house down: it lets
every speaker go and takes none in, without stopping. A database nobody has switched yet counts as
on.

```bash
soundtouch-zonemaster-service --database /var/lib/soundtouch-zonemaster/house.sqlite switch       # show it
soundtouch-zonemaster-service --database /var/lib/soundtouch-zonemaster/house.sqlite switch off   # stand the house down
soundtouch-zonemaster-service --database /var/lib/soundtouch-zonemaster/house.sqlite switch on
```

### The commands that work on the database

`switch`, `channels`, `prefs` and `library` read and change the house database from the command
line, and work while the service runs (only `channels import` is refused then, exit 1). They take no
`--database` of their own: they use `[database] url` from the configuration files, or the
`--database` given BEFORE the command name, as above. Written after it, `--database` is an unknown
option (exit 2). They never create a database: a SQLite file that does not exist yet is refused
with exit 2, so a mistyped path cannot answer with a new, empty house.

| Command                                             | What it does                                                                                                   |
|-----------------------------------------------------|----------------------------------------------------------------------------------------------------------------|
| `switch [on\|off]`                                  | shows or sets the switch                                                                                       |
| `channels export --output FILE`                     | writes the channel list as a JSON document to edit; `-` for stdout                                             |
| `channels import FILE`                              | replaces the channel list with the file's (refused while the service runs); `-` for stdin                      |
| `prefs`, `prefs set NAME VALUE`, `prefs unset NAME` | the six house preferences (see [Configuration](configuration.md#preferences))                                  |
| `library status`                                    | which station library the house holds; exit 1 before the first one is loaded                                   |
| `library show NUMBER`                               | the station a library number plays now; exit 1 when it plays none                                              |
| `library shelves`                                   | the style and country shelves with their numbers and station counts; exit 1 before the first library is loaded |

Every command also takes `--json` or `--json-bare` (before the command name) and then prints one
JSON envelope on stdout; the exit codes are 0 done, 1 the answer is no, 2 it could not run. They are
the same when stdout or stderr is closed (`>&-`), so a caller that wants only the code can do that.
`channels export --output -` is the exception: it has nowhere to write the list then, and exits 2. An answer that could not be
written, because the disk is full for example, is exit 2 for every command.

With `-`, a channel list goes through a pipe instead of a file:

```bash
soundtouch-zonemaster-service channels export --output - | jq '.channels[].name'
soundtouch-zonemaster-service channels import - < channels.json
```

`--output -` is refused with `--json` and `--json-bare` (exit 2), because stdout can carry only one
document; `channels import -` takes them. A program that closes the pipe before it has read the
whole list ends the export with exit 141. An import of more than 4 MiB, from a file or from stdin,
is refused with exit 2 and changes nothing. So is a file that is not there, and a document without a
`channels` list; to empty the list on purpose, import `{"channels": []}`.

`library shelves` lists every style, also one with no station, and every country with at least one
station of `library.country_floor` votes or more, and says how many countries have a number and no
such station. It names shelves, not numbers to dial: a rank
follows the shelf's number, so `2111` is the first station of shelf `211`, and `211` alone is the
house's own channel 211.

### Under systemd

[`examples/systemd/soundtouch-zonemaster.service`](../../examples/systemd/soundtouch-zonemaster.service)
is a sample unit for `soundtouch-zonemaster-service`. Copy it to `/etc/systemd/system/` and change
the three values marked `CHANGE`: the install path, the address to bind, and the house database.
The sample runs the service as root; to run it as an account of its own, add `User=` and `Group=`
and give that account the state directory and its configuration files.

The service dissolves the zone when it is stopped, on SIGINT and on SIGTERM alike, so a plain
`systemctl stop` leaves no speaker grouped under a master that has gone. The sample keeps
`KillSignal=SIGINT`, which older versions needed. Before a planned stop, `switch off` first is better still: the service then stands the house
down by itself, and the stop has nothing left to undo. Switch it on again after the start.

### Upgrading

1. Back up the house database (for SQLite, copy the file while the service is stopped).
2. `switch off`, then stop the service.
3. Install the new version (`uv tool upgrade soundtouch-zonemaster`, or the same
   `uv pip install --python <venv>/bin/python` into the venv the unit names).
4. Start the service. It migrates the database to the new schema on its start; an older version
   refuses a database a newer one has migrated, so keep the backup until you are sure.
5. `switch on`.

If you install into a venv and a release renames a command, check afterwards that the venv holds
exactly one `soundtouch-zonemaster` distribution: a new wheel does not remove an old one, and a
unit still naming the old command would start the old code.

### MPD channels

If your channels play from MPD, install
[`examples/systemd/mpd.service.d/no-io-uring.conf`](../../examples/systemd/mpd.service.d/no-io-uring.conf)
as a drop-in for `mpd.service` as well. MPD 0.24 keeps an io_uring request pending while it runs,
and the kernel counts that wait as I/O wait. The machine, or the container MPD runs in, then shows
close to 100% I/O pressure in its pressure-stall figures (Proxmox's I/O pressure graph included)
while the disk is idle. The drop-in makes MPD fall back to ordinary reads, and nothing else
changes.

```bash
sudo install -D -m 0644 examples/systemd/mpd.service.d/no-io-uring.conf \
    /etc/systemd/system/mpd.service.d/no-io-uring.conf
sudo systemctl daemon-reload && sudo systemctl restart mpd
```

How MPD itself must be set up is in [Configuration](configuration.md#mpd-channels).

## Running the prototype master

The prototype master is the program the protocol was proven with: it plays one station on the
speakers you name, for a given time, and logs how far each speaker is from the zone. You need a
speaker on the same LAN whose presets hold a station. `--bind-ip` is the address of the machine
running the master, `--slave` a speaker that should play (repeatable), and `--preset-from` a
speaker whose stored presets supply the station.

```bash
soundtouch-zonemaster \
    --bind-ip 192.0.2.10 \
    --slave 192.0.2.21 \
    --preset-from 192.0.2.21 \
    --preset 1
```

In a development clone the same command is `uv run soundtouch-zonemaster ...`.

Add `--late-slave` with `--join-after` to have a second speaker join a stream that is already
running, which is the case the timeline work exists for:

```bash
soundtouch-zonemaster \
    --bind-ip 192.0.2.10 \
    --slave 192.0.2.21 \
    --late-slave 192.0.2.22 --join-after 30 \
    --preset-from 192.0.2.21 --preset 1 --duration 120
```

The `sync` lines it logs are the instrument: they report how far each speaker is from the zone, in
milliseconds, and they agreed with the ear on every run the ear judged.

Anything that makes a speaker play is audible in the room it stands in. Check the speakers are in
standby before a run. A Lifestyle console switches its input when it is sent a power command, so
list its address in `[prototype] never_touch`: the prototype then refuses to target it before it
sends anything. The shipped list is empty, so nothing is refused until you fill it.

## Running the tests

Most of the suite needs no hardware: framing is proven against captured bytes, and a loopback run
drives a fake slave through all four channels. The tests bind the master's fixed ports, so run one
suite at a time. [Testing](testing.md) covers the gate (`make test`), running pytest alone, and the
tests that need real speakers, PostgreSQL or private files.

## Key mappings

While the service holds the house, the remote's keys are its controls: the preset keys dial
channel numbers, next and previous step through channels (or through the files of an MPD channel),
and the thumbs manage the house: held, a thumb moves the playing channel into or out of the
rotation; tapped twice, it takes that room in or out of multiroom. A key's meaning
depends on the state of the box and the house, so the full mapping, state by state, is in
[`keymappings.md`](../../keymappings.md).
