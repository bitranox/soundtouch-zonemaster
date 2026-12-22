# Radio station library

A checked list of internet radio stations for Bose SoundTouch speakers run by
[soundtouch-zonemaster](https://github.com/bitranox/soundtouch-zonemaster), sorted onto numbered
style shelves. A curator program in that project (`tools/curate_stations.py`) writes the files
here; a person commits them.

Each run reads the stations from radio-browser.info, keeps those streaming MP3 or AAC (never HLS)
that clear the curator's vote and bitrate floors, fetches the first bytes of every remaining stream
to check that it really plays, and writes what passed.

## Where the data comes from

Every station here is taken from [radio-browser.info](https://www.radio-browser.info), a database
of internet radio stations, through its API. The API's documentation at
<https://api.radio-browser.info> says the API "is completely free and open source" and lists,
among your freedoms: "You may use it in free and non free software." and "You may install it on
your own server and mirror all its data." This repository is a checked selection of that data,
reshaped into the files below.

## Files

- `styles.json`: the style table, which also names the format of this repository.
- `stations/<cc>.jsonl`: the stations of one country, `<cc>` being the country code in lower case
  (`stations/at.jsonl`). One station per line, as one JSON object, the lines sorted by `id`.

## Format

The format of this repository is 1, written in `styles.json` as `"format": 1`. A reader refuses a
format it does not know. A change of shape raises the number; a field added to a line or to the
table does not, so a reader of format 1 should ignore fields it does not know.

### A station line

The keys of a line, in the order they are written:

| Field        | Meaning                                                                    |
|--------------|----------------------------------------------------------------------------|
| `id`         | radio-browser's `stationuuid`, a lower-case UUID: the station's identity.  |
| `name`       | The station's name, 1 to 200 characters, none of them a control character. |
| `url`        | The stream address as radio-browser lists it; it may be a playlist.        |
| `codec`      | `mp3` or `aac`, as the check found it in the stream's bytes.               |
| `bitrate`    | The bitrate in kbit/s as radio-browser lists it, 0 to 10000.               |
| `country`    | radio-browser's country code, two upper-case letters (`AT`).               |
| `styles`     | The slots of `styles.json` the station stands on, possibly none.           |
| `votes`      | radio-browser's votes when the line was last written.                      |
| `homepage`   | Empty, or an http or https address; only shown to a person.                |
| `favicon`    | Empty, or an http or https address; only shown to a person.                |
| `status`     | `active` or `retired`.                                                     |
| `retired_at` | The day the station was retired (`YYYY-MM-DD`), `null` while it is active. |

- `id` is what a number given to a station stays attached to: it never changes, and it is never
  given to another station.
- `url` is http or https, to a host that is not a literal private, loopback, link-local,
  multicast, unspecified or reserved address, nor `localhost`. A station whose host cannot be
  looked up as a DNS name (an empty label, a label over 63 characters, a name over 253
  characters, or an `xn--` label that is no valid IDNA A-label) can never play, so it is not
  added.
- `homepage` and `favicon` are written empty when radio-browser lists one on a host only its own
  network reaches: a literal address that is not global, `localhost`, or a name ending in
  `.local`, `.lan`, `.internal` or `.home.arpa`. The station itself stays. A name that only
  resolves to such an address is not looked up, so it is not caught.
- `codec` is what the stream turned out to carry, not what radio-browser claims for it.
- `styles` is a list of slot numbers as strings (`["21", "41"]`).
- `votes` lags the source: a small change of votes alone does not rewrite a line, so that a
  run's changes are the stations that really changed. With the curator's default settings the
  votes are rewritten when they cross 50 (the floor for standing on shelves outside the station's
  own country) or 5 (the floor for being in the library at all) in either direction, or move by at
  least 25 percent and at least 10 votes against the votes the line holds. A line rewritten for
  another field carries the votes of that run.
- A `retired` station is kept so that its `id` keeps its number.

### The style table

`styles.json` holds `format` and `slots`: all 36 slots `11` to `66`, two digits each from 1 to 6,
so that a remote with six preset keys can dial them. Each slot holds a style, or `null` for a free
slot. A style has a `name`, the radio-browser `tags` it takes and the `keywords` it takes from a
station's name, the tags and keywords written in lower case. A station stands on a style when one
of its radio-browser tags is one of the style's tags, or one of the style's keywords stands as a
word in its name.

The table only grows:

- a slot is never renumbered, renamed or deleted;
- a new style goes only into a free slot.

## Lines are never deleted

No line ever leaves this repository. A station that stops playing, or that radio-browser no longer
lists, keeps its line unchanged; when it has failed enough nights in a row it is retired: its
`status` becomes `retired` and `retired_at` is set, and it keeps its `id`. A retired station that
plays again becomes active again, unless a better copy of the same programme holds it back (see
below).

Of several copies of one programme in one country, only the better stream is active. A copy that
loses and was already here is retired the same way; a new copy that loses is not added. A copy
beaten by a better copy stays retired (or, if new, is not added) while that better copy is still
in the library as `active`, even on a night the better copy fails to play; it comes back only once
the better copy has itself been retired.
