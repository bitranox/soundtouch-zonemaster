# Web interface


The service serves a web page of its own, made for a phone first and a tablet second. It shows
what the house is playing and which speakers are in multiroom, and lets you browse the station
library by country and by genre, search it, keep favourites and see the house's own channels. It
plays a station at a tap, pauses the house, switches every speaker in multiroom off, steps to the
next or previous station and turns the volume, and switches each speaker on or off, into multiroom or on its own, and louder or
quieter. It has no login: only computers and phones on the networks you name can open it,
and everybody who can open it can do all of that. Until you name a network the page is off.

Choosing the rooms to play in, Books and Phone are not built yet and show a short "Not integrated
yet" note instead.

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
phone layout with the tab bar at the bottom. There a swipe to the left goes on to the next tab
(Playing, Browse, Speakers, then Playing again) and a swipe to the right goes back.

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
| `web.volume_step`     | `2`     | how far one press of the volume buttons moves every speaker in multiroom, 1 to 10 on the speakers' scale of 0 to 100                                        |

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
(DNS rebinding). Another web site cannot press the page's buttons either: a request that changes
something is refused with 403 when the browser says it was sent from a page that is not this one.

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
- **Speakers**: every speaker the service knows, whether it is in multiroom, playing on its own,
  or out of multiroom, whether it is on, and its volume while it is on. Its power button says On
  (lit) or Off, or Unknown (dashed) for a speaker that has not said yet, and a speaker that is not
  on reads Off or "Not heard from yet" where the others say where they play. The line under the
  title counts the speakers that are on and those in multiroom. A Lifestyle console that
  `membership.consoles_allowed` does not name is listed with no buttons.

## What it plays and switches

- **Play**, on any station or channel, puts the whole house on its number, the way dialling it on a
  remote does. A library station is asked for audio first, which can take some seconds; the page says
  "Asking ..." and then what came of it. A station that gives no sound is replaced by the next of its
  shelf (after Previous, by the one before it), and the page names the one that plays instead. When none answers nothing is changed. Of two
  stations tapped one after the other the later one counts. Only a library station is asked for
  sound first: "Playing" for one of the house's own channels means that the house is on it.
- **A house that is switched off is switched on by Play**, once the station has answered. No speaker
  is switched on by it: one that is in standby stays there and plays the station when somebody
  switches it on. The page says so when no speaker is on.
- **Pause** is the page's stop: every speaker in multiroom goes quiet and stays in the zone, and a
  music channel stops where it is. The button of a station that is playing is its pause button and
  shows the pause picture, and so does the main one. Play goes on from there: on the same number,
  at the level each speaker had, and a music channel a little before where it paused
  (`mpd.rewind_s`). A number dialled at a speaker, a step, switching a speaker on (there or from the
  page) and volume up at a quiet speaker end a pause too, for the whole house (see
  [the remote](remote.md#while-the-house-is-paused)). The page's volume buttons do not: they move
  the level a speaker comes back at. A speaker that is already playing on its own and is put into
  multiroom from the page while the house is paused joins it quietly.
- **The round power button** switches every speaker in multiroom off: each goes into standby and
  keeps its level for the next time. A speaker playing on its own is left alone. The page never
  switches the house itself off (that is `soundtouch-zonemaster-service switch off`, for the
  operator), so a speaker switched on afterwards plays the house's number again.
- **An idle house lets its speakers go.** Paused, or on a music channel that played to its end, for
  `membership.idle_off_min` minutes (30 unless configured; 1 to 1440, or 0 for never), every speaker in multiroom is
  switched off the way the power button does it.
- **A double tap is one tap** on Play, Pause, the power buttons, the multiroom button of a speaker's
  row and the heart: the second press of the same button within half a second of the first does
  nothing, so it cannot undo the first. Next, previous and the volume buttons take every tap.
- **Pause and power off count against every Play tapped before them**, also one that is still being
  asked while nothing plays: that one is not played afterwards.
- **Next and previous** do what the same keys on a remote do: through the house's own channels, along
  the shelf of a library station, or through the tracks of a music channel. They do not switch on a
  house that is off. Each tap counts from where the one before it leads, and a Play, a step or a
  number dialled at a speaker that comes later wins over it. A music channel steps only while a
  speaker is in multiroom and its music is loaded; otherwise the page says which of the two is
  missing. While the music player is busy or does not answer, a step is given up after about 2
  seconds and the page says that the player is not ready.
- **Volume** moves every speaker in multiroom by `web.volume_step` from its own level, so a quiet
  room stays the quiet one. The number shown is the mean of those speakers, "-" while none is in
  multiroom, and then the buttons say that nobody would hear it. A speaker whose connection to the
  service was interrupted is left out of the number until it reports its volume or the next step has
  asked it ("-" when no other speaker is left). A speaker that is off takes the
  change when it next joins, unless nobody could hear it: pressed on with every speaker in multiroom
  at 0 or at 100, the buttons change nothing for the others either.
- **One speaker's buttons** act on that speaker alone, the way its own keys do:

  | Button       | Speaker off or out of multiroom                                   | In multiroom                                    | On its own                              |
  |--------------|-------------------------------------------------------------------|-------------------------------------------------|-----------------------------------------|
  | Power        | switches it on into multiroom, and a house that is off on with it | lets it go into standby                         | switches it off                         |
  | In multiroom | switches it on into multiroom                                     | nothing: it is already                          | takes it back into multiroom            |
  | On its own   | plays the house's channel on it alone, switching it on            | it leaves the zone and plays that channel alone | nothing: it is already                  |
  | - and +      | hidden while it is off                                            | that speaker only, by `web.volume_step`         | that speaker only, by `web.volume_step` |

  A speaker switched on from the page that has not come on 8 seconds later is named in the log,
  unless it came on and was switched off again, or the house switched it off, in that time. A
  speaker the service has not heard from yet is refused until it says whether it is on.

A phone that closes the page, or loses its network, while a station is being asked does not cancel
it: the station still plays.

**Every button answers at once, also when the house needs a moment.** A speaker switched on shows as
on in the same instant, everywhere on the page, although it needs a second or more to join; the
volume number goes with every press of - and +, never below 0 or above 100, and a press for the house
moves the number of each speaker in multiroom as well; a heart fills. A
second press acts on what the page shows: on, and right after it off. The page then goes by what the
house reports, and takes the change back, with a notice, when it does not come:

- the house refuses it: at once;
- a speaker is not on, or not in multiroom, 20 seconds after the house said it would do it. For so
  long the service counts the switching on as the reason to take the speaker in;
- a volume has not moved at all after 8 seconds. One that moved less than you pressed is shown as it
  is: each speaker stops at its own end of the scale. The house's volume is the rounded mean of its
  speakers, so it can stay the same although one of them got quieter; that counts as moved. With
  every speaker at 0 or at 100 already, the number stays and nothing is said. A speaker that joins
  meanwhile changes the mean, but does not count as moved;
- the house's play or pause is not in its status after 5 seconds. Switching a speaker on ends a pause
  only once that speaker is in multiroom, so there the 5 seconds begin then.

A speaker can be on, off, in multiroom or alone already when you press, because somebody was quicker
at the speaker or on another phone. The house then changes nothing, and the page goes by its next
status. If that is not what you asked for, such as a speaker that is on but plays its AUX input, the
page shows what is so and says that the house had nothing to change. A speaker that may still be on
its way into or out of multiroom gets 3 seconds first.

A press made while the house cannot be reached is taken back, and the page says that the house is not
answering: at once when the network refuses the request, and otherwise when the page stops waiting for
an answer, which takes the times given below. When the house took the press and cannot be asked afterwards, the page does not say
that something failed, because it cannot know: it keeps showing what you pressed, says why the house
tells it nothing, and decides by the first status it gets again. A volume that has not moved in that
status gets 5 seconds more.

Play says no more than it knows: the button of the station you pressed changes at once, the page
says "Asking ...", and the station counts as playing once the house has answered. With no speaker on
the button stays a Play button. Next and previous have nothing to show in advance, so they pulse until the
house has answered. In the settings you can choose a spinner instead: the button keeps the state it
has, and a ring turns in it until the house reports the change.

The page does not wait for ever for an answer. It gives up on a play or a step a little after the
longest time these settings let one take (`library.no_audio_s` for each station asked, plus 5
seconds), and on everything else after 7 seconds, and says that the house is not answering.

The page speaks English, French, German, Italian, Russian and Spanish. It starts in the browser's
language, falls back to English, and remembers a language chosen in the settings. Station, room and
book names are shown as they are and never translated. Every text comes from one file per language,
`adapters/web/static/i18n/<code>.json`, so another language is one more file.

Everything the page needs, its fonts included, comes from the service itself; it loads nothing
from anywhere else.

## The settings

The button beside the power button opens the settings; on a tablet it is at the foot of the bar on
the left. A change holds in the house at once and after a restart, because it is stored as a
[preference](configuration.md#preferences), so it overrides the configuration files.

- **Playing and remote control**: how many minutes a paused house keeps its speakers on (0 is
  never off), how far your own music goes back after a pause, how long a speaker takes to climb to
  its volume, the pause that ends a dialled number, how long a key must be down to count as held,
  and whether a Lifestyle console plays with the house. "Set everything here back to its
  default" puts back what somebody set, on the page, with `prefs set` or by a calibration.
- **Each speaker** has a page of its own. The one of a console holds the same switch.
- **Volume control on this page**: buttons only (the default; the volume bars are hidden, and - and +
  stay), buttons and a slider you drag (take the handle with a finger or the mouse and move it
  sideways; a tap changes nothing, and neither does a scroll that starts there), or buttons and a
  slider you tap (a tap anywhere on the bar sets the volume there). For this browser only, like the
  language.
- **When you press a button**: show the change at once (the default), or show a spinner in the button
  until it is done. For this browser only.
- **Language**: English, French, German, Italian, Russian or Spanish, for this browser only.

The foot of the settings page names the version of the service that answers it.

Display, sound, alarm, combined speakers and each speaker's own values have their pages already and
are not integrated yet: the buttons there say so, and no value is shown.

On the page for combined speakers the layouts can already be looked at: Stereo (2.0), 2.1, 3.0, 3.1,
4.0, 4.1, 5.0, 5.1, 6.1 and 7.1. A press on one draws the room with the places that layout has, seen
from above with the front at the top. It is a picture only: speakers cannot be put on the places
yet, and the page opens with stereo every time.

## The JSON behind it

The page reads the house and changes it through a small JSON API, which a script on an allowed
computer can use too.

| Request                                                       | Answer                                                                                                       |
|---------------------------------------------------------------|--------------------------------------------------------------------------------------------------------------|
| `GET /api/v1/status`                                          | the library, whether the house is on and paused, what it is on, the speakers, the volume, the page languages |
| `GET /api/v1/shelves`                                         | the shelf tiles: `styles` and `countries`, each with its number and station count                            |
| `GET /api/v1/shelves/{style or country}/{key}`                | one page of a shelf; `?only=` narrows it, `?after=` pages on                                                 |
| `GET /api/v1/search?q=...`                                    | up to 30 stations                                                                                            |
| `GET /api/v1/channels`                                        | the house's own channels                                                                                     |
| `GET /api/v1/favourites`                                      | the favourites, in the order they were starred                                                               |
| `PUT` or `DELETE /api/v1/favourites/{station}/{kind}/{key}`   | star or unstar a station on that shelf (204)                                                                 |
| `POST /api/v1/play` with `{"number": "2111"}`                 | what came of it, see below                                                                                   |
| `POST /api/v1/step` with `{"steps": 1}` or `{"steps": -1}`    | what came of it, see below                                                                                   |
| `POST /api/v1/pause` with `{}`                                | `{"changed": true}`, or false when no speaker was in multiroom to pause                                      |
| `POST /api/v1/off` with `{}`                                  | `{"changed": true}`, or false when no speaker was in multiroom to switch off                                 |
| `POST /api/v1/volume` with `{"step": 2}`, -10 to 10 and not 0 | 204; the speakers follow on their own                                                                        |
| `GET /api/v1/settings`                                        | every [preference](configuration.md#preferences) and the consoles, see below                                 |
| `PUT /api/v1/settings/{name}` with `{"value": 45}`            | the settings as they are then                                                                                |
| `DELETE /api/v1/settings/{name}`                              | the same; the configuration decides that one again                                                           |
| `POST /api/v1/speakers/{id}/power` with `{"on": true}`        | `{"changed": true}`, or false when the speaker was already so                                                |
| `POST /api/v1/speakers/{id}/mode` with `{"mode": "alone"}`    | the same; the mode is `multiroom` or `alone`                                                                 |
| `POST /api/v1/speakers/{id}/volume` with `{"step": 2}`        | 204; that speaker alone, -10 to 10 and not 0                                                                 |

`settings` holds one entry per preference,
`"membership.idle_off_min": {"value": 45.0, "default": 30.0, "set_by": "app"}`: what the house runs
on, the configured value it goes back to, and who set it (`app` for the page, `cli`, `calibration`,
or null while the configuration decides). `consoles` lists the Lifestyle consoles the house knows,
each with its `id`, `name` and whether it is `allowed` to play with the house. The value of
`membership.consoles_allowed` is a list of such ids. `version` is the release of the service.

A `POST` must say `Content-Type: application/json`. For example, from a computer on an allowed
network:

```bash
curl --json '{"number": "2111"}' http://192.0.2.10:8400/api/v1/play
```

Play and step answer when the station has answered, after at most `play_bound_s` seconds (the status
names it, because it follows the library settings), with
`{"outcome": ..., "number": ..., "name": ..., "instead": ..., "switched_on": ..., "waiting_for": ...}`.
`instead` is true when another station of the shelf plays than the one asked for, `switched_on` when
the play switched the house on. `waiting_for` says why nobody hears a `waiting` answer yet, and is
null for every other outcome: `no_speaker` (no speaker is on, or every one is on its way out; it
plays as soon as one is switched on), `not_in_multiroom` (a speaker is on, and none is in multiroom:
one plays alone or on another input; it plays as soon as one is brought into multiroom) or
`zone_port_held` (another program holds a port the zone needs, so nothing done to a speaker helps
until that program lets go of it; the speakers may be off as well). The outcomes:

| Outcome        | What happened                                                                        |
|----------------|--------------------------------------------------------------------------------------|
| `playing`      | the house is on the number and a speaker is on to play it                            |
| `waiting`      | the house is on the number, and nobody hears it yet; `waiting_for` says why          |
| `stepped`      | a step moved to another track of the same music channel                              |
| `no_audio`     | neither the station nor the others asked on its shelf gave sound; nothing changed    |
| `overtaken`    | another station was chosen before the house had moved to this one                    |
| `switched_off` | the house was switched off meanwhile, or a step was asked of a house that is off     |
| `stopped`      | the page paused the house, or switched its speakers off, before this was played      |
| `still_asking` | the station has not answered within the request's bound; it still plays when it does |
| `nowhere`      | a step found nothing to go to                                                        |
| `nobody`       | a step inside a music channel while no speaker is in multiroom; nothing was changed  |
| `not_ready`    | a step inside a music channel not loaded, or whose player is busy or does not answer |

A refusal is `{"ok": false, "error": "<code>"}`: `refused` (400, a value the page never sends),
`forbidden` (403, a computer outside the subnets, or a change sent from another web site's page or
without the JSON content type), `not_found`, `not_on_the_shelf` and `no_such_number` (404), `full`
(409, a hundred favourites already), `nobody` (409, a volume step while no speaker is in multiroom),
`timeout` (408, a request body that did not arrive within 5 seconds), `too_large` (413),
`misdirected` (421), for a speaker `no_such_speaker` (404, an id the house does not know),
`protected` (423, a console the page may not operate), `off` (409, a volume step for a speaker in
standby) and `unknown` (409, a speaker that has not said yet whether it is on), `busy` (429 while
another search runs, four plays and steps are under way, or a volume step is over the bound below,
or 503 when the house database did not answer within 5 seconds) and `unavailable` (503, for example
for a play or a step while the service is stopping).

The two volume routes share one bound, so a script or a stuck page cannot turn the house up faster
than a person does. Each browser (one IP address) may step 40 a second, with a burst of 40: a step
up costs its size, a step down costs 1. Steps up from all browsers together may also raise the
house by 120 a second, with a burst of 60. The page's own bar climbs 10 every 300 ms, so three
pages climbing at once stay inside it. A step down never counts against the house's bound. The
service log names a browser over the bound, one line a minute however often it asks.
