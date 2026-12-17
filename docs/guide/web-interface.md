# Web interface


The service serves a web page of its own, made for a phone first and a tablet second. It shows
what the house is playing and which speakers are in multiroom, and lets you browse the station
library by country and by genre, search it, keep favourites and see the house's own channels. It
has no login: only computers and phones on the networks you name can open it, and until you name
one the page is off.

Playing a station from the page comes next: its play button will dial the station's number, the
same way a remote does. Until then the play and stop buttons, next and previous, the volume, the
power buttons, every speaker control, Books and Phone show a short "Not integrated yet" note
instead.

| Now playing                                             | Browse                                        | A genre shelf, filtered by country                      | A country shelf, filtered by genre                          |
|---------------------------------------------------------|-----------------------------------------------|---------------------------------------------------------|-------------------------------------------------------------|
| ![Now playing](../images/web-interface/now-playing.png) | ![Browse](../images/web-interface/browse.png) | ![Genre shelf](../images/web-interface/genre-shelf.png) | ![Country shelf](../images/web-interface/country-shelf.png) |

| Your own channels                                         | Speakers                                          | Audiobooks                                  | Playing from a phone                        |
|-----------------------------------------------------------|---------------------------------------------------|---------------------------------------------|---------------------------------------------|
| ![Own channels](../images/web-interface/own-channels.png) | ![Speakers](../images/web-interface/speakers.png) | ![Books](../images/web-interface/books.png) | ![Phone](../images/web-interface/phone.png) |

The screenshots are the approved design the page is built to. Audiobooks and playing from a phone
are part of that design and not built yet.

On a screen at least 1000 pixels wide the page uses the width: the shelves on the left, what is
playing and the speakers on the right. Narrower screens, an iPad in portrait included, get the
phone layout with the tab bar at the bottom.

![Tablet layout](../images/web-interface/tablet.png)

## Alarms and timers (design)

The alarm and timer pages are designed and not built yet. The house will wake you on chosen
weekdays or once on a date, with any channel, library station, favourite or audiobook, on the
speakers you pick, each with its own start and end volume and a slow rise between them. If the
station gives no sound within ten seconds, for example while the internet is down, a chime, a
playlist or an audiobook from the machine itself plays instead. Snooze works from any key on the
remote or from the page. An alarm can be set to stop only with a code typed on preset keys 1 to 6,
on the remote or the page; it still stops by itself after its ring limit. Timers chime on the
speakers you name, and a speaker that is playing lowers its music for the chime and then goes on.
A sleep timer fades the music out and puts the speakers to standby.

| Your alarms                                   | Setting an alarm                                            | What it plays, and how loud                                         |
|-----------------------------------------------|-------------------------------------------------------------|---------------------------------------------------------------------|
| ![Alarms](../images/web-interface/alarms.png) | ![Setting an alarm](../images/web-interface/alarm-edit.png) | ![Sound and speakers](../images/web-interface/alarm-edit-sound.png) |

| Snooze, ring limit and the stop code                                   | While it rings                                        | Timers and the sleep timer                    |
|------------------------------------------------------------------------|-------------------------------------------------------|-----------------------------------------------|
| ![Snooze and stop code](../images/web-interface/alarm-edit-snooze.png) | ![Ringing](../images/web-interface/alarm-ringing.png) | ![Timers](../images/web-interface/timers.png) |

## Turning it on

The page has its own scope, `[web]`, in `config.d/65-web.toml` (see
[Configuration](configuration.md)). It is off as shipped. Name the network the house's phones are
on, and restart the service:

```toml
[web]
allowed_subnets = ["192.0.2.0/24"]
```

| Setting               | Default | What it decides                                                                                                                                             |
|-----------------------|---------|-------------------------------------------------------------------------------------------------------------------------------------------------------------|
| `web.allowed_subnets` | `[]`    | the subnets whose computers and phones may open the page, each written `address/prefix`, at most 32; empty means no page at all                             |
| `web.port`            | `8400`  | the port the page answers on                                                                                                                                |
| `web.bind_ip`         | `""`    | the address the page listens on; empty means the service's `zone.bind_ip` and nowhere else, `0.0.0.0` every IPv4 address, `::` every address, IPv6 and IPv4 |
| `web.host_names`      | `[]`    | names and addresses a browser may open the page by, besides its own, names in lower case, at most 16; for example `["radio.example.org"]`                   |

The page is then at `http://<zone.bind_ip>:8400/`, and the service says so once the port listens
(on port 80 the address is written without the port, as a browser does):

```
page: http://192.0.2.10:8400/ for 192.0.2.0/24
```

With no subnet named it says `page: off - web.allowed_subnets names no subnet` and opens no
port. The page never stops the house: when its port is taken, the service logs
`page: not served, the house runs on without it: cannot listen on 192.0.2.10:8400: taken` and
holds the zone as before. A port the zone itself uses (8090, 40002, 40003, 40005, 40030) or MPD's
control port is refused at startup by name. MPD's `httpd` output port is set in MPD's own
configuration, not in the service's, so keep it off 8400 yourself.

If you open the page by a name rather than its address (a DNS name, a `*.ts.net` name), put that
name in `web.host_names`. The page answers only to its own address, with or without the port, and
to those names; any other name gets 421. That is what keeps a web site on the internet, opened in
a browser in the house, from reaching the page through a name it pointed at the page's address
(DNS rebinding).

### Reaching it over Tailscale or another network

As shipped the page listens on `zone.bind_ip` only, the address the speakers reach the zone on.
To open it from another network of the same machine, a tailnet for example, let it listen on every
IPv4 address, allow that network, and name the address the browser there uses:

```toml
[web]
bind_ip = "0.0.0.0"
allowed_subnets = ["192.0.2.0/24", "100.64.0.0/10"]
host_names = ["100.64.0.1"]
```

`100.64.0.1` stands for the machine's own tailnet address (`tailscale ip -4` prints it); add its
MagicDNS name too if you open the page by that. `zone.bind_ip` stays as it is: the speakers connect
back to it, and the page still answers a browser that names it. Listening more widely opens
nobody's door by itself: who may open the page is still decided by `allowed_subnets` and the names
above, and a request naming `0.0.0.0` gets 421. The log then names the usable address and says the
page listens on all of them:

```
page: http://192.0.2.10:8400/ (listening on all IPv4 addresses: 0.0.0.0) for 192.0.2.0/24, 100.64.0.0/10
```

`0.0.0.0` is IPv4 only. To be reached over IPv6 as well, listen on `::`, which takes every IPv6 and
every IPv4 address of the machine, and allow and name the IPv6 side too:

```toml
[web]
bind_ip = "::"
allowed_subnets = ["192.0.2.0/24", "100.64.0.0/10", "2001:db8::/48"]
host_names = ["100.64.0.1", "2001:db8::1"]
```

Here `2001:db8::/48` and `2001:db8::1` stand for your IPv6 network and the machine's address in it
(`tailscale ip -6` prints the tailnet one). Write the address without brackets in the setting and with
them in the browser: `http://[2001:db8::1]:8400/`.

Any other single IPv4 or IPv6 address in `web.bind_ip` makes the page listen there and be called by it
instead of `zone.bind_ip`. A name, a subnet, a port or an IPv6 zone (`fe80::1%eth0`) is refused at
startup by name, exit 1.

## Who may open it

The page judges the address a connection comes from and nothing else. A header such as
`X-Forwarded-For` is never believed. A computer outside the named subnets gets 403 on every path,
the page itself included, and the log names its address once:

```
page: refused 198.51.100.7, outside web.allowed_subnets
```

Anything that forwards connections to the page (a reverse proxy, `tailscale serve`, a router
forwarding a port) makes every client arrive with the forwarder's address. The forwarder's
address must then be inside the subnets, and everybody the forwarder lets through can open the
page; the page cannot tell them apart.

## What it shows

- **Playing**: whether the house is on, the number and name it is on, how many speakers are in
  multiroom, and how old the station library is. It reads the house again every 10 seconds while
  the page is on screen.
- **Browse**: the shelves by genre and by country, each with its number to dial and how many
  stations it holds, plus the search field, Favorites and Own.
- **A shelf**: 50 stations at a time, with "Show more" for the next 50. A genre shelf can be
  narrowed to one country and a country shelf to one genre, or "All". A narrowed list shows each
  station's own number on that shelf; the short numbers of the shelf (for example 2111 to 2116)
  always mean the top six of the whole shelf, narrowed or not.
- **Search**: stations whose name holds what you type, ignoring case and accents, best-voted
  first, at most 30. Typing a library number finds the station that number dials.
- **Favorites**: a heart on every station, and beside the name of a library station that is
  playing. The list holds at most 100 stations; a favourite whose station has left the library
  stays listed and says so. Book favourites will be a list of their own on Books.
- **Own**: the house's own channels, radio and music, by number.
- **Speakers**: every speaker the service knows, and whether it is in multiroom, playing on its
  own, or out of multiroom.

The page speaks English, German and Russian. It starts in the browser's language, falls back to
English, and remembers a language chosen on the page. Station, room and book names are shown as
they are and never translated. Every text comes from one file per language,
`adapters/web/static/i18n/<code>.json`, so another language is one more file.

Everything the page needs, its fonts included, comes from the service itself; it loads nothing
from anywhere else.

## The JSON behind it

The page reads the house through a small JSON API, which a script on an allowed computer can read
too. It changes nothing in the house except the favourites.

| Request                                                     | Answer                                                                                |
|-------------------------------------------------------------|---------------------------------------------------------------------------------------|
| `GET /api/v1/status`                                        | the library, whether the house is on, what it is on, the speakers, the page languages |
| `GET /api/v1/shelves`                                       | the shelf tiles: `styles` and `countries`, each with its number and station count     |
| `GET /api/v1/shelves/{style or country}/{key}`              | one page of a shelf; `?only=` narrows it, `?after=` pages on                          |
| `GET /api/v1/search?q=...`                                  | up to 30 stations                                                                     |
| `GET /api/v1/channels`                                      | the house's own channels                                                              |
| `GET /api/v1/favourites`                                    | the favourites, in the order they were starred                                        |
| `PUT` or `DELETE /api/v1/favourites/{station}/{kind}/{key}` | star or unstar a station on that shelf (204)                                          |

A refusal is `{"ok": false, "error": "<code>"}`: `refused` (400, a value the page never sends),
`forbidden` (403), `not_found` and `not_on_the_shelf` (404), `full` (409, a hundred favourites
already), `timeout` (408, a request body that did not arrive within 5 seconds), `too_large`
(413), `misdirected` (421), `busy` (429 while another search runs, or 503 when the house database
did not answer within 5 seconds) and `unavailable` (503).
