# Module Reference: Architecture & File Index

## Status

Complete (v0.6.4: the template rebuild, the house database, the station library; unreleased: the web page)

---

## Related Files

### Domain Layer
- `src/soundtouch_zonemaster/domain/enums.py`  -  Every fixed wire value the master sends or matches, as a StrEnum, and the service's own word for a notification channel (`ChannelNotice`)
- `src/soundtouch_zonemaster/domain/events.py`  -  One record for both ways a speaker speaks: a frame, or a key it forwarded
- `src/soundtouch_zonemaster/domain/speakers.py`  -  Speaker, ProtectedSpeaker, first_protected (the never_touch check)
- `src/soundtouch_zonemaster/domain/device_id.py`  -  A speaker's device id: the one place it is checked and folded to upper case
- `src/soundtouch_zonemaster/domain/station.py`  -  A station to play, and the one way to read one out of a ContentItem (and what a relative Orion location is)
- `src/soundtouch_zonemaster/domain/addresses.py`  -  Which hosts the house may be sent to, judged on the text of an address alone (a station's stream and web links)
- `src/soundtouch_zonemaster/domain/logfn.py`  -  The LogFn protocol the narration adapter implements
- `src/soundtouch_zonemaster/domain/xmlfmt.py`  -  Escaping for the served XML by POSITION (writing only; reading is `adapters/soundtouch/xmlread.py`)
- `src/soundtouch_zonemaster/domain/zonexml.py`  -  Every XML document a speaker sees, built in one place
- `src/soundtouch_zonemaster/domain/frames.py`  -  MP3/ADTS frame starts in the ring, numbered (FrameIndex)
- `src/soundtouch_zonemaster/domain/timeline.py`  -  Where the zone is in a stream: a straight line in frames from t0
- `src/soundtouch_zonemaster/domain/presses.py`  -  Which selections a person made, and which are our own station change echoed
- `src/soundtouch_zonemaster/domain/longpress.py`  -  How long each key was held: a thumb held is the rotation, tapped twice is multiroom
- `src/soundtouch_zonemaster/domain/housevolume.py`  -  A thumb tapped once then volume: which report steps the house, and what a box is owed; the web page's volume step and its bound, and the one level shown for several boxes; a level is forgotten when the box's channel was down
- `src/soundtouch_zonemaster/domain/alarm.py`  -  The alarms: when the house wakes whom, onto which channel, and how loud (stored by the house store; the service does not act on one yet)
- `src/soundtouch_zonemaster/domain/membership.py`  -  Who belongs in the zone, decided from what the speakers said
- `src/soundtouch_zonemaster/domain/channellist.py`  -  The house's channels: the dialable numbers, the ladder, the list rule, and which numbers belong to the station library
- `src/soundtouch_zonemaster/domain/library.py`  -  The station library: library numbers, shelves and their order, what of a station's name may be printed, the daily update schedule
- `src/soundtouch_zonemaster/domain/favourites.py`  -  The web page's favourite stations: a station and the shelf it was starred from, shown under its permanent number there; never a channel; at most `MAX_FAVOURITES` (100)
- `src/soundtouch_zonemaster/domain/browse.py`  -  What the web page shows of the library and the house, as plain records: the search fold and its query refusal, the shelf filter, a shelf page, search hits, the boxes' lines, the status with the bound a play may take, and PlayAnswer (what came of a play or a step: a PlayOutcome, the number, the station); every list capped where it is defined
- `src/soundtouch_zonemaster/domain/webaccess.py`  -  Who may open the web page, judged on the TCP peer alone: AllowedSubnets (`web.allowed_subnets`, at most `MAX_SUBNETS` (32), no host bits; empty means no page) and PageAddress (where the page listens, and every name a browser may give it in `Host`: its own address with or without the port, and `web.host_names`, at most `MAX_HOST_NAMES` (16)). `PageAddress.serving` keeps listening apart from naming: with no `web.bind_ip` the page binds and is named by `zone.bind_ip`; with a wildcard (`0.0.0.0`, `::`) it binds the wildcard and is still named by `zone.bind_ip`, so a `Host` naming the wildcard is refused; with any other address it binds and is named by that one. `parse_listen_address` reads `web.bind_ip`: one IP literal, no name, prefix, port or IPv6 zone
- `src/soundtouch_zonemaster/domain/dialling.py`  -  One digit buffer per speaker, and the one wait time above all of them
- `src/soundtouch_zonemaster/domain/calibration.py`  -  The gesture that starts a calibration, and the window it measures
- `src/soundtouch_zonemaster/domain/state.py`  -  ZoneState: the house's state, what survives a restart
- `src/soundtouch_zonemaster/domain/switch.py`  -  The switch rule: off only when the switch row says so
- `src/soundtouch_zonemaster/domain/mpd.py`  -  MpdStatus: what MPD said about itself, in words both sides of the port may name
- `src/soundtouch_zonemaster/domain/playorder.py`  -  The order a directory channel plays in, and where a held next/previous lands
- `src/soundtouch_zonemaster/domain/nowshowing.py`  -  What a box's display says while a directory channel plays (the text only; nothing in `src/` uses it yet)
- `src/soundtouch_zonemaster/domain/preferences.py`  -  The five house preferences a person may change while the service runs: one rule for the value and the stored row alike
- `src/soundtouch_zonemaster/domain/database_url.py`  -  Whether a database setting carries a password, and how to show one without it
- `src/soundtouch_zonemaster/domain/secret.py`  -  Secret: a password the records carry, shown as `***` everywhere and read only through `reveal()`

### Application Layer
- `src/soundtouch_zonemaster/application/outcome.py`  -  ExitCode (OK/REFUSED/ERROR), OptionsError, device_id_or_refuse (checks and folds to upper case), tcp_port_or_refuse, preference_or_refuse
- `src/soundtouch_zonemaster/application/errors.py`  -  PortsBusyError, RegistryError, MpdError (MpdRefusalError, NotInMpdError), StoreError (StoreBusyError, StoreMissingError), LibraryFetchError, DialsBusyError, DialsStoppedError, PageServerError
- `src/soundtouch_zonemaster/application/options.py`  -  Options, ServiceOptions, ChannelPolicy, ChannelsExport; every default lives on a field, and both records hold a device id in upper case however they were built
- `src/soundtouch_zonemaster/application/ports.py`  -  The Protocols the service and the prototype reach the world through: HouseStore (the state, the channel list, the switch, the house preferences, the alarms and the station library in one database - a SQLite file, or PostgreSQL) and OpenHouseStore (its opener); ServiceStore, the same store as the SERVICE calls it (every call awaited, writes queued in call order when called) and StoreOffTheLoop, which turns one into the other; LocationResolver and OpenLocationResolver (the relative Orion location, completed for the master's fetch and for a speaker apart); LibraryFetch and OpenLibraryFetch (the data repo), ProbeStation and OpenProbe (whether a library station gives audio now, answered as a ProbeVerdict); HouseFace (what the web page may ask of the house: its reads, the favourites, a play, a step, the switch and the volume), PageServer and OpenPageServer (the page, served until cancelled, which returns within PAGE_STOP_BOUND_S); IsAStop (whether an exception is the service being stopped); the speaker, MPD and master ports. Bundled as ZoneServicePorts (whose `off_the_loop` and `open_locations` fields carry the two newer openers), PrototypePorts and ServiceCommands
- `src/soundtouch_zonemaster/application/prototype.py`  -  The prototype's run: options in, the run loop it drives
- `src/soundtouch_zonemaster/application/zone_service/`  -  The service loop as a chain of eleven classes, one file each, listed in chain order (each class extends the one above it):
  - `constants.py`  -  The constants more than one class in the chain reads
  - `mpdlock.py`  -  MpdLock (not in the chain: the one lock every MPD exchange is made under, and the short wait for it of whoever holds the pass's lock)
  - `state.py`  -  ServiceState (the pass state)
  - `channels.py`  -  ChannelBook (sources, the ring, the fetch loops)
  - `library.py`  -  LibraryBook (the daily update of the station library from its data repo, and the dial: a library number resolved, asked for audio, and the shelf's further stations, in the direction of the step, when it gives none)
  - `speakers.py`  -  SpeakerBook (records, observers, the speaker transport book)
  - `volume.py`  -  VolumeGuard (the fade-in guard around a join)
  - `zone.py`  -  ZoneReconcile (take in, let go, put back what the zone left behind)
  - `preferences.py`  -  PreferenceBook (the stored preferences laid over the options, and what the log says of them)
  - `dialling.py`  -  Dialling (what a completed press sequence does: numbers, steps, the calibration)
  - `keys.py`  -  KeyReading (the one event stream: a frame a box sent, or a key a member forwarded)
  - `page.py`  -  PageAnswers (what the web page may read and ask, and the worker that serves it): a play and a step go the dial's own way with no speaker to take in, as tasks of the service that a browser going away does not cancel, at most `MAX_PAGE_DIALS` (4) at once, and none once the service's stop has begun; each takes its place among the house's wishes at the tap, and one that a later wish, a number dialled at a speaker or the page's Off has overtaken ends at once, wherever it waits before its booking begins; the switch is written as the row the service's watch reads, and whether the house is on is read from that row
  - `service.py`  -  ZoneService (the pass itself: poll, observe, reconcile, guard the switch)

### Adapters Layer
- `src/soundtouch_zonemaster/adapters/files/`  -  The database the service reaches its state through, and the files around it:
  - `atomicfile.py`  -  The one temp-file-plus-fsync-and-rename writer a channel-list file is written with
  - `channel_file.py`  -  The channel-list document `channels export` writes and `channels import` reads; refuses an unusable one rather than reading it as empty
  - `switch_file.py`  -  The old `zone.switch` file's word, read only by the installer's `service_venv.py seed-switch`
  - `house_db.py`  -  Where the database is (a path or a URL), its engine, the writer lock per backend (`flock` on SQLite, a session advisory lock on PostgreSQL), the schema brought to Alembic's head while that lock is held
  - `house_schema.py`  -  The tables, as one SQLAlchemy `MetaData` the migrations are held to
  - `migrations/`  -  Alembic: `env.py` and `versions/` (written by hand; `tests/test_house_db.py` holds them to `house_schema.py`; `0001_house_baseline.py` creates the state, the channel list and the switch; `0002_house_preferences.py` moves the calibrated window and hold out of the `zone` row and into the `preference` table; `0003_alarms.py` adds the alarm tables; `0004_library.py` adds the station library's tables; `0005_favourites.py` adds the web page's favourites)
  - `house_state.py`  -  The state, as rows: one table per collection field of ZoneState, replaced whole on every write
  - `house_switch.py`  -  The switch, as one row; off only when the row says so; every write locks it before reading it (`hold_the_switch`); DbSwitch is the service's watch
  - `house_channels.py`  -  The channel list, as rows ordered by `position` (never `rowid`), checked by the same rules the channel file is
  - `house_preferences.py`  -  The preferences, as rows: one per preference somebody set, an UPSERT never a delete-then-insert
  - `house_alarms.py`  -  The alarms, as rows: one per alarm, one per day it wakes, one per box, its days, and the pause
  - `house_library.py`  -  The station library, as rows: replaced whole by an update in one transaction, and read one pick at a time by a dial; `library_station` is the one place a stored row becomes a station, its name made printable
  - `house_favourites.py`  -  The web page's favourites, as rows in the order starred: each read with its permanent number (a station that left the library stays listed, nameless and inactive); refused when full or not on that shelf
  - `house_browse.py`  -  The library as the web page browses it, read-only: shelf tiles with their counts, one page of a shelf with its filter's choices, and the search, a streaming pass that holds one batch and its hits
  - `station_archive.py`  -  The downloaded station library, read straight out of its tarball as a stream: one member, one line at a time, nothing extracted
  - `station_line.py`  -  The station library's published format: one line of `stations/<cc>.jsonl`, and `styles.json`; a bad line is counted, not fatal, and a control character in a station's name is read as a space
  - `house_store.py`  -  SqlHouseStore: the state, the channel list, the switch, the house preferences, the alarms, the station library and its favourites, in one database; `set_preferences` writes several preferences in one transaction (a calibration is stored whole or not at all)
  - `store_worker.py`  -  StoreWorker, the ServiceStore the service calls: the house store off the event loop on one daemon thread of its own, every call run in the order asked; writes queued when called and kept when their awaiter is cancelled; a close that waits at most `STOP_BOUND_S` (10 s) and says what it left behind
- `src/soundtouch_zonemaster/adapters/web/`  -  The web page: a Starlette app served by uvicorn on the service's own event loop; the only family that names `starlette` or `uvicorn`, and it reaches the house only through `HouseFace`. `__init__.py` exports the two names the composition root takes, `open_page_server` and `is_a_stop`:
  - `server.py`  -  UvicornPageServer, the PageServer: binds `web.bind_ip` (else `zone.bind_ip`):`web.port` itself (a bind failure is PageServerError, "taken" or the OS reason) and names its address in the log only once it listens, adding "listening on all addresses" when it binds a wildcard, installs no signal handler, believes no `X-Forwarded-For`, keeps uvicorn's loggers quiet (access silent, errors from WARNING up into the narration once a minute), closes a connection that sends no complete request head within `HEAD_TIMEOUT_S` (5 s, after it opens and after each answer: uvicorn's own keep-alive timer is reset by every byte), a cancelled serve stops within `PAGE_STOP_BOUND_S`, and a service stop raised into a request ends serve with that stop
  - `guard.py`  -  PageGuard, pure ASGI middleware ahead of routing: 403 for a peer outside the subnets, 421 for a `Host` that is not the page's, 403 for a change whose `Origin` is not the page's own and for a `POST` that is not `application/json` (another site's page in a browser of the house), 413 past `MAX_BODY_BYTES` (4096, read whole before any route runs), 408 and a closed connection for a body not whole within `REQUEST_TIMEOUT_S` (5 s, the server's head deadline and keep-alive too), nothing at all for a peer gone before its body was whole (no route runs); the security headers (CSP `default-src 'self'`, `nosniff`, `no-referrer`) on every answer
  - `app.py`  -  build_app: the shell, its files and the JSON API under `/api/v1` (status, shelves, one shelf, search, channels, favourites and their PUT/DELETE, and the POSTs play, step, switch and volume); every error answered `{ok: false, error: <code>}`, the service's stop let out unanswered; one search at a time (429), a play past the house's cap 429 too, unlogged
  - `models.py`  -  Each request value checked as a raw string against an explicit pattern before it becomes a domain record, each body by a strict one-key pydantic model (RefusedError, 400); the answers as JSON
  - `stops.py`  -  is_a_stop: whether an exception is a stop lib_cli_exit_tools raised into the running frame, which no `except` in the page may read as a failure; the command turns SIGINT and SIGTERM into a cancel instead, so this matters only for a run started without that routing
  - `lines.py`  -  How often the page may speak in the log: each refused address named once (at most `MAX_REFUSED_PEERS`, 64), a failure once per code per minute, a browser over the volume bound once a minute (at most 64 of them by name)
  - `static.py`  -  StaticBundle: the page's files read once at start into a dict and served by exact key (capped at `MAX_BUNDLE_FILES` and `MAX_BUNDLE_BYTES`), never by joining request text to a path
  - `static/`  -  `index.html`, `app.css`, the ES modules under `js/` (one per view under `js/views/`; `api.js` over `fetch.js` is the only way to the service and every request there ends in a bounded time; `house.js` holds the last status, with an answered Off or On standing in for at most 5 s until a status agrees, and the followers that repaint from it: buttons are built once and repainted; `settings.js` holds the house's settings as last said, shows a change at once and sends one request at a time; `press.js` makes one press of a double tap on a button that reverses its meaning), the catalogs `i18n/<code>.json` (de, en, es, fr, it, ru; one file per language), and the self-hosted fonts with their OFL licences
- `src/soundtouch_zonemaster/adapters/http_client.py`  -  Every httpx client, built with no timeout of its own: each call's deadline is asyncio's, because an anyio deadline can swallow a stop
- `src/soundtouch_zonemaster/adapters/netguard.py`  -  Where a fetch of a library station may connect: public addresses only, checked per request, per redirect and on every resolved address (a top-level adapter in no family, like `http_client.py`; the curator's stream check uses it too)
- `src/soundtouch_zonemaster/adapters/bounded_read.py`  -  A document whose size somebody else decides, read in 64 KiB chunks up to a cap and refused past it (in no family: `cli` reads the document of a `channels import` through it)
- `src/soundtouch_zonemaster/adapters/aftertouch/registry.py`  -  Who the speakers are, read from AfterTouch's own device list
- `src/soundtouch_zonemaster/adapters/mpd/client.py`  -  MPD's line protocol on 6600: connect, quote, command, refusal (the control side only)
- `src/soundtouch_zonemaster/adapters/stations/fetch.py`  -  The station library's data repo on GitHub: which commit is newest, and its archive
- `src/soundtouch_zonemaster/adapters/soundtouch/`  -  The zone protocol as a master speaks it:
  - `zone_master.py`  -  ZoneMaster: the zone itself - lifecycle, station, slaves, transport book
  - `placement.py`  -  Where each slave sits: its PLAY time, first byte, the four books
  - `connections.py`  -  The transport and data connections a slave opens, their frame loops
  - `http_api.py`  -  The speaker HTTP API served on 8090; the /slaveMsg face a test drives
  - `source.py`  -  Station URL resolution, the fetch loop, the bounded ring buffer
  - `probe.py`  -  Whether a library station gives audio now, asked before the zone is switched to it: at most 64 KiB, a confirmed MP3 or AAC frame, within `library.no_audio_s`
  - `orion.py`  -  OrionBase, the LocationResolver: completes a relative Orion location (`/station?data=...`) from the service's BMX registry, one resolver per service run, read in the background as the service starts and shared by the master's fetch (which waits for the registry, else takes the fallback path) and every document a speaker is sent (absolute only against a base the registry already named, never waiting, never the fallback; before that the relative form goes out, which speakers are proven to resolve in a STORED preset and not yet measured in a `/select`)
  - `observer.py`  -  One WebSocket per speaker: what a box says while NOT in the zone, and when its channel opens and is lost
  - `clock.py`  -  The UDP 40005 sync server (BOSE901); one record per client, evicted on silence
  - `ipc.py`  -  The length-prefixed IPC envelope both TCP channels speak (MAX_FRAME_BYTES)
  - `reports.py`  -  The trackData a slave sends with every state report
  - `speaker_http.py`  -  The httpx verbs one speaker answers (GET/POST on its own 8090)
  - `wire.py`  -  The one place application's names meet the wire's values (encryption_type)
  - `xmlread.py`  -  The ONE way a speaker document is parsed: at most 64 KiB, no DOCTYPE, depth 32, `None` for anything else
  - `xmlmodels.py`  -  The documents it reads, as pydantic-xml models (ContentItem, keyData, ...)
  - `pb/`  -  protoc output for the schemas it speaks (never hand-edit; regenerate from `research/proto`)
- `src/soundtouch_zonemaster/adapters/config/`  -  The six-layer configuration:
  - `loader.py`  -  defaults -> app -> host -> user -> dotenv -> env, command line above all
  - `settings_map.py`  -  The map from config paths to the field each fills (the only enumeration)
  - `overrides.py`  -  `--set SECTION.KEY=VALUE`, one value, one run
  - `display.py`  -  The `config` view: every value, and the file it came from
  - `deploy.py`  -  config-deploy: the files this machine needs, written where the layers read them
  - `errors.py`  -  ConfigInputError: everything the adapter raises, one type
  - `defaultconfig.toml`  -  The header that explains the layers; carries no settings itself
  - `defaultconfig.d/NN-<scope>.toml`  -  One file per scope, where the settings live (listed under Configuration Defaults below)
  - `defaultconfig.d/9N-<scope>-rnhome.toml.example`  -  Templates for a house's private override files; the copies are gitignored and left out of the wheel and sdist
- `src/soundtouch_zonemaster/adapters/logging/narration.py`  -  LogRouting and log: the log callable every part is handed
- `src/soundtouch_zonemaster/adapters/cli/`  -  The boundary both commands share, and each command's own module:
  - `typed_click.py`  -  The typed rich-click facade, and run_cli, which every command of every area runs through: a usage error as an envelope, output that could not be written as exit 2, and a stream that keeps nothing where the process was started without a stdout or stderr (`>&-`), so the work and its exit code do not depend on it
  - `envelope.py`  -  The JSON envelope both commands print: {ok, command, data}, its refusal shape
  - `boundary.py`  -  parse_service_options: argv + config layers -> one validated ServiceOptions
  - `context.py`  -  The run context handed to, not built by, a command body
  - `main.py`  -  The shared main wiring (run_zone=/run_service= injected by entry)
  - `stopping.py`  -  run_until_stopped: the run on its own event loop, SIGINT and SIGTERM turned into a cancel of it for as long as the loop runs (no `except Exception` takes one), reported afterwards as lib_cli_exit_tools' own exception; a second signal aborts with KeyboardInterrupt; the handlers before it are put back
  - `safe_console.py`  -  The subprocess-safe console face (FORCE_COLOR, COLUMNS, exit-code mapping)
  - `prototype.py`  -  The prototype command: click options, [prototype] never_touch refusal
  - `service/root.py`  -  The group entry; invoke_without_command so an argv of options alone holds the zone
  - `service/config_cmd.py`  -  `config`: every value, and the file it came from
  - `service/deploy_cmd.py`  -  `config-deploy`: writes the files and prints which
  - `service/store_cmd.py`  -  `switch` and `channels export|import`: the house database from the command line
  - `service/prefs_cmd.py`  -  `prefs`, `prefs set` and `prefs unset`: the house preferences from the command line
  - `service/library_cmd.py`  -  `library status`, `library show NUMBER` and `library shelves`: the station library, read-only

### Composition Layer
- `src/soundtouch_zonemaster/composition/__init__.py`  -  build_production() wires one adapter per port; hold_the_zone and run_prototype

### Entry Points
- `src/soundtouch_zonemaster/__init__.py`  -  The package; every subpackage's `__init__.py` states that layer's or family's scope in its docstring
- `src/soundtouch_zonemaster/entry.py`  -  prototype_main and service_main; the only modules linking a command to its world
- `src/soundtouch_zonemaster/__main__.py`  -  Module entry: delegates to entry.prototype_main
- `src/soundtouch_zonemaster/__init__conf__.py`  -  Package metadata constants, incl. the two LAYEREDCONF literals
- `src/soundtouch_zonemaster/py.typed`  -  PEP 561 marker

### Configuration Defaults
- `adapters/config/defaultconfig.d/10-zone.toml`  -  What this master is on the network: `bind_ip` and `device_id`, both shown commented out
- `adapters/config/defaultconfig.d/25-database.toml`  -  The house database (`database.url`), SQLite or PostgreSQL, and its password (`database.password`)
- `adapters/config/defaultconfig.d/30-registry.toml`  -  Where the speaker list comes from: the AfterTouch registry `url`, and how often it is read again (`poll_s`)
- `adapters/config/defaultconfig.d/40-membership.toml`  -  Who may join (`consoles_allowed`, a house preference) and when a silent box stops counting as a member (`unreachable_timeout_s`)
- `adapters/config/defaultconfig.d/45-library.toml`  -  The station library: its data repo, the daily update, the shelf order, and the audio check before a library station plays
- `adapters/config/defaultconfig.d/50-dialling.toml`  -  Dialling: the window digits are collected in and the hold threshold (`window_s`, `hold_threshold_s`, both house preferences)
- `adapters/config/defaultconfig.d/55-volume.toml`  -  The fade-in a joining box climbs back up in (a house preference)
- `adapters/config/defaultconfig.d/60-switch.toml`  -  Switch poll interval
- `adapters/config/defaultconfig.d/65-web.toml`  -  The web page: `bind_ip` (empty, so the page listens on `zone.bind_ip`), `port` (8400), `allowed_subnets` (empty, so no page), `host_names` and `volume_step` (2)
- `adapters/config/defaultconfig.d/70-observer.toml`  -  Each speaker's notification channel: its `port` (8080) and the reconnect backoff
- `adapters/config/defaultconfig.d/80-prototype.toml`  -  `[prototype] never_touch`, shipped empty (a house names its own boxes in its host layer)
- `adapters/config/defaultconfig.d/90-mpd.toml`  -  Where MPD answers, and how far back an MPD channel starts (the rewind, a house preference)

### Tools (shipped to the service's machine and run there, beside `_click.py`)
- `tools/deploy_service.py`  -  One deploy: backup, switch off and wait (bounded) for the zone to empty, stop, install through `install_service.py`, the one-distribution venv check, start and watch the unit stay up, then put the switch back - only while the switch row still holds the deploy's own switch-off (`set-switch on --if-changed-at`), so a `switch off` somebody ran in between stands, and one run during the backup (which leaves the deploy's switch-off nothing to change) leaves nothing to put back; the envelope's `switch_restored`/`switch_note` say which. A failure before the stop puts the switch back the same way
- `tools/install_service.py`  -  The venv on a uv-managed CPython 3.15 (built again when an existing one is on another Python), the wheel, and a new house database seeded with the switch OFF
- `tools/service_venv.py`  -  Run by the service venv's python: `seed-switch`, `show`, `set-switch on|off [--if-changed-at STAMP]` (answers the row's `changed_at`; the conditional form is one UPDATE; on PostgreSQL the switch is locked before it is read, so `changed` is never a person's write taken for the deploy's), `backup`, `distributions`. Runs against the package being REPLACED too (v0.5.2 on the house's machine), standing in for what that package lacks

### Tests
- `tests/test_boundary_golden.py`  -  The golden corpus: one test per replayed case over seven fixture files; `CASE_COUNTS` pins how many cases each holds
- `tests/test_config.py`  -  Pins SETTINGS both ways against dataclasses.fields, and the shipped files against the field defaults
- `tests/test_domain_is_pure.py`  -  The AST guard: domain imports no I/O, no framework
- `tests/test_never_touch.py`  -  The [prototype] never_touch refusal, end to end through the CLI
- `tests/test_service_cli.py`  -  The service command group, envelopes, DEPLOYED_ARGV
- `tests/test_zonemaster_cli.py`  -  The prototype command
- `tests/test_ports.py`  -  Protocol conformance of build_production's wiring
- `tests/test_service_loopback.py`  -  The loopback e2e with a fake slave
- `tests/test_store_worker.py`  -  The store off the loop: one thread, the order asked, bounded close
- `tests/test_deploy_service.py`  -  A deploy against a fake systemd and a fake house that keep state; the real helper once
- `tests/test_service_venv.py`, `tests/test_service_venv_old_package.py`  -  The helper against a real SQLite house, under this package and under v0.5.2's
- `tests/test_webaccess.py`, `tests/test_web_config.py`  -  Who may open the page, and the `[web]` scope through the options record
- `tests/test_web_app.py`, `tests/test_web_server.py`  -  The guard and the routes through httpx's ASGI transport; the real uvicorn server on loopback (bind failure, bounded stop, no signal handlers)
- `tests/test_web_catalogs.py`, `tests/test_web_static_rules.py`  -  Every catalog holds exactly the English keys and every refusal's text; the static files keep the CSP's rules (no inline style, nothing fetched from outside, no script writing HTML from text)
- `tests/test_web_page_scripts.py`, `tests/web_js/`  -  The page's own scripts under `node` with a small fake document: what each button asks for, what a person reads for every answer, that a button outlives a status read, when the page gives up waiting, the catalogs' fallback
- `tests/hang_watchdog.py`  -  pytest plugin that dumps tasks, servers and sockets INSIDE a hang and kills the run; armed by itself when `CI=true`, opt-in locally with `-p hang_watchdog`
- `tests/registry_double.py`, `tests/speaker_double.py`  -  Real-ish fakes the loopback drives over real sockets

---

## Architecture

### Layer Assignments

| Directory/Module            | Layer       | Responsibility                                                                                    |
|-----------------------------|-------------|---------------------------------------------------------------------------------------------------|
| `domain/`                   | Domain      | Pure rules as frozen dataclasses; no I/O, no framework                                            |
| `application/`              | Application | Ports, option records, both run loops                                                             |
| `application/zone_service/` | Application | The service loop's class chain                                                                    |
| `adapters/files/`           | Adapters    | The house database (incl. the station library), the channel-list file, the library archive reader |
| `adapters/aftertouch/`      | Adapters    | Speaker registry                                                                                  |
| `adapters/mpd/`             | Adapters    | MPD's control protocol on 6600                                                                    |
| `adapters/stations/`        | Adapters    | The station library's data repo on GitHub: newest commit, archive                                 |
| `adapters/soundtouch/`      | Adapters    | The zone protocol over the wire, incl. generated pb and the library station probe                 |
| `adapters/config/`          | Adapters    | Six-layer configuration                                                                           |
| `adapters/logging/`         | Adapters    | The narration adapter                                                                             |
| `adapters/cli/`             | Adapters    | rich-click commands, envelopes, safe console                                                      |
| `adapters/web/`             | Adapters    | The web page: Starlette routes, the guard, uvicorn on the service loop, the static files          |
| `adapters/http_client.py`   | Adapters    | Every httpx client, with no deadline of its own (in no family)                                    |
| `adapters/netguard.py`      | Adapters    | The public-addresses-only guard for library fetches (in no family)                                |
| `adapters/bounded_read.py`  | Adapters    | A document read in chunks up to a cap (in no family)                                              |
| `composition/`              | Composition | build_production(): one adapter per port                                                          |
| `entry.py`, `__main__.py`   | Entry       | The two console scripts and the module entry; the top of the layers contract                      |

### Import Enforcement

Layer boundaries enforced via the twelve `import-linter` contracts in `pyproject.toml` (module names
relative to `soundtouch_zonemaster`, in pyproject's order; external packages are included, and
imports under `TYPE_CHECKING` are excluded):
- **Domain is pure (no adapter dependencies)** (forbidden): `domain` imports neither `adapters` nor `composition`
- **Clean Architecture layers** (layers): `__main__` -> `entry` -> `composition` -> `adapters` -> `application` -> `domain`, each importing only those below it
- **Domain and application speak no framework** (forbidden): `domain` and `application` import none of `pydantic`, `pydantic_xml`, `httpx`, `websockets`, `google`, `lib_layered_config`, `lib_cli_exit_tools`, `rich_click`, `click`, `sqlalchemy`, `alembic`, `starlette`, `uvicorn` (the pure records are frozen dataclasses; pydantic stays in the adapters)
- **The house policies decide independently** (independence): `domain.membership`, `domain.dialling`, `domain.longpress`, `domain.presses`, `domain.housevolume`, `domain.alarm` import none of one another
- **The shared application core depends on neither program's chain** (forbidden): `application.outcome`, `application.errors` and `application.options` import neither `application.zone_service` nor `application.prototype`
- **The adapter families do not reach into each other** (independence): `adapters.soundtouch`, `adapters.aftertouch`, `adapters.files`, `adapters.logging`, `adapters.config`, `adapters.mpd`, `adapters.stations`, `adapters.web` (`adapters.cli` is not in it: it is the boundary that reaches the others)
- **The generated protobuf stays inside the SoundTouch adapter** (forbidden): `domain`, `application`, `adapters.files`, `adapters.aftertouch`, `adapters.cli`, `adapters.logging`, `adapters.config`, `adapters.mpd`, `adapters.stations`, `adapters.web` import neither `adapters.soundtouch.pb` nor `google`
- **The database library stays inside the house store** (forbidden, `allow_indirect_imports`): `domain`, `application`, `adapters.soundtouch`, `adapters.aftertouch`, `adapters.logging`, `adapters.config`, `adapters.mpd`, `adapters.stations`, `adapters.cli`, `composition`, `entry`, `adapters.web` import neither `sqlalchemy` nor `alembic` directly (indirect imports are allowed, because composition and the CLI reach the store)
- **The composition root names no protobuf itself** (forbidden, `allow_indirect_imports`): `composition` imports neither `adapters.soundtouch.pb` nor `google` directly (wiring necessarily names adapters that do)
- **The two programs' chains are independent** (independence): `application.prototype` and `application.zone_service`
- **The two commands are independent** (independence): `adapters.cli.prototype` and `adapters.cli.service`
- **The web framework stays inside the web adapter** (forbidden, `allow_indirect_imports`): `domain`, `application`, every other adapter family, `adapters.cli`, `adapters.http_client`, `adapters.netguard`, `adapters.bounded_read`, `__main__`, `composition` and `entry` import neither `starlette` nor `uvicorn` directly (the composition root reaches them only through `adapters.web.open_page_server`)

Run `lint-imports` to verify; the gate must say `12 kept, 0 broken`.

---

## Equivalence Contract

The converted types (each an old pydantic model, now a frozen dataclass) are held to the old
code's behaviour by the **golden boundary corpus** at `tests/fixtures/golden/`, generated from the
pre-rebuild code before the rebuild and replayed one case per test by
`tests/test_boundary_golden.py`:

| Corpus       | Fixture             | Holds                                                          |
|--------------|---------------------|----------------------------------------------------------------|
| channel file | `channel_file.json` | bytes for seeded/edited lists; bad numbers, non-http URLs      |
| seeding      | `seeding.json`      | preset maps with gaps -> list + ordered log lines              |
| dialler      | `dialler.json`      | digit sequences incl. undialable -> outcomes + log lines       |
| registry     | `registry.json`     | aftertouch JSON and malformed variants -> speakers or error    |
| observer     | `observer.json`     | parse_frame over every captured frame, live-run and nowplaying |
| slaveMsg     | `slavemsg.json`     | forwarded key presses / http_api request cases                 |
| options      | `options.json`      | argv + config/env coercion, multi-invalid refusals, bytes      |

`CASE_COUNTS` in `tests/test_boundary_golden.py` pins the corpus counts so a truncated fixture
cannot pass by holding nothing. The second kind of equivalence is `research/golden_check.py`: it
re-runs the three analysis instruments and requires their recorded output byte for byte.

---

## Exit Codes

| Code | Name    | Usage                                         |
|------|---------|-----------------------------------------------|
| 0    | OK      | Done; the answer to a question is yes         |
| 1    | REFUSED | It ran, and the answer is no                  |
| 2    | ERROR   | It could not run (bad option, bad file, ... ) |

Format-independent: `--json`/`--json-bare` change the bytes, not the code. A click USAGE error
(a missing or bad option) exits 2 as well, and with either flag on argv it is the refusal envelope
on stdout; without one it is click's prose on stderr. A closed stdout or stderr (`>&-`, `2>&-`) does
not change the code either, except for `channels export --output -`, which is refused without a stdout
to write to; a refusal that has no stdout for its envelope is said on stderr. Output that could not be
written (a full disk) is exit 2, whatever the command had to say; a reader that closed the pipe is 141.

---

## CLI Commands

### soundtouch-zonemaster (the prototype)

One measurement run: start the zone, join the slaves, hold, dissolve on exit.

| Option                          | Description                                                                                                 |
|---------------------------------|-------------------------------------------------------------------------------------------------------------|
| `--bind-ip IP`                  | Required. The address the master serves on; the speakers must reach it                                      |
| `--device-id ID`                | Twelve hex digits, a MAC as a speaker has one                                                               |
| `--slave IP`                    | Required, repeatable. A slave speaker's address                                                             |
| `--preset-from IP`              | Required. The speaker whose presets provide the station                                                     |
| `--preset N`                    | The preset to start on (default 1)                                                                          |
| `--preset2 N`                   | The preset to switch to at `--switch-after` (default 2)                                                     |
| `--switch-after S`              | Seconds after the start to switch to `--preset2` (default 0.0)                                              |
| `--duration S`                  | Seconds to keep playing before stopping (default 60.0)                                                      |
| `--encryption none\|obfuscated` | How the data channel is obfuscated; the speakers accept `none` (default `none`)                             |
| `--late-slave IP`               | Repeatable. A slave that joins after `--join-after` seconds                                                 |
| `--join-after S`                | Seconds before a `--late-slave` joins (default 30.0)                                                        |
| `--join-mode schedule\|restart` | `schedule` places the joiner on the running stream; `restart` restarts it for everyone (default `schedule`) |
| `--profile NAME`                | Read the `profile/<name>/` config tree instead of the base one                                              |
| `--set SECTION.KEY=VALUE`       | Override one configuration value; repeatable, still below a command-line option                             |
| `--json`                        | Log to stderr and print a JSON envelope on stdout                                                           |
| `--json-bare`                   | As `--json`, on one line for jq                                                                             |
| `--ignore-selects`              | Accept a slave's preset press and do nothing: a measurement run, not a feature                              |
| `--version`                     | Print the version and exit                                                                                  |
| `--help`, `-h`                  | Show the help and exit                                                                                      |

**Refusal:** naming one of `[prototype] never_touch` as a slave ends the run before a packet is
sent (`first_protected`), message and exit code byte-equal to the pre-setting constant. The list
ships empty; a house names its own boxes in its host layer
(`/etc/soundtouch-zonemaster/hosts/<hostname>.toml`).

### soundtouch-zonemaster-service

`invoke_without_command=True`: an argv naming only options holds the zone until SIGINT or SIGTERM.

| Option | Setting | Description |
|---|---|---|
| `--bind-ip IP` | `zone.bind_ip` | The address the master serves on; the speakers must reach it |
| `--device-id ID` | `zone.device_id` | Twelve hex digits, a MAC as a speaker has one; unset, this host's MAC |
| `--dial-window-s S` | `dialling.window_s` | How long digits are collected into one number (a house preference: a stored row beats it) |
| `--database PATH or URL` | `database.url` | The house database: state, channel list, switch, preferences and the station library in one database (a plain path is SQLite; `postgresql+psycopg://user@host/db` is PostgreSQL; the password is `database.password`, never part of the URL) |
| `--mpd-host HOST` | `mpd.host` | Where MPD answers, for channels whose sound it holds |
| `--mpd-port PORT` | `mpd.port` | The control port MPD answers on |
| `--mpd-rewind-s S` | `mpd.rewind_s` | How far back a channel starts when the house comes back (a house preference) |
| `--registry-url URL` | `registry.url` | Where the replacement service answers on the loopback |
| `--allow-console ID` | `membership.consoles_allowed` | Repeatable. The device id of a Lifestyle console that may join anyway (a house preference) |
| `--unreachable-timeout-s S` | `membership.unreachable_timeout_s` | Seconds a speaker may say nothing before it stops counting as a member |
| `--profile NAME` |  | Read the `profile/<name>/` config tree instead of the base one |
| `--set SECTION.KEY=VALUE` |  | Override one configuration value; repeatable, still below a command-line option |
| `--json` |  | Log to stderr and print a JSON envelope on stdout; goes BEFORE a subcommand |
| `--json-bare` |  | As `--json`, on one line for jq |
| `--version` |  | Print the version and exit |
| `--help`, `-h` |  | Show the help and exit |

The options `--station-url`, `--seed-from`, `--channel-file`, `--switch-file` and `--state-file`
are gone: a unit still passing one is refused as an unknown option, exit 2. The channel list is
seeded from the presets of the first box somebody switches on.

The `[web]` settings (`web.bind_ip`, `web.port`, `web.allowed_subnets`, `web.host_names`, `web.volume_step`) have no option of
their own: they come from the configuration layers, or from `--set` for one run.

**Every setting may live in a configuration file**, read through `lib_layered_config` in the
precedence `defaults -> app -> host -> user -> dotenv -> env`, with the command line above all
six. A setting given in NO layer is refused by name with exit 2. The PostgreSQL password is the
setting `database.password` (`SOUNDTOUCH_ZONEMASTER___DATABASE__PASSWORD`), which has no command-line
option; `--set database.password=...` is the per-run override. The store hands it to the driver as
a connect argument; when it is empty, libpq's own `~/.pgpass`, `PGPASSFILE` or `PGPASSWORD` apply.
A password given for a SQLite database is refused. The configured password goes only with the
configured database: a typed `--database` other than exactly `database.url` is opened without it,
with one line saying so (`boundary.scoped_to_the_configured_database`, shared by the run and the
store verbs). A database that cannot be opened refuses the start, naming it.

The subcommands below are the group's; `--json` and `--json-bare` belong to the group and go
BEFORE the subcommand (`soundtouch-zonemaster-service --json config`), and written after it they
are a usage error, exit 2.

**config** `[--section NAME] [--redact]`: every value, and the file it came from.
`database.password` is always shown masked, with or without `--redact`, and so is every other key
under `[database]` but `url` (a stray key there is most likely the password misspelled). When the
view includes a preference (any of `dialling`, `mpd`, `volume`, `membership`) and a database is
named, `config` opens it (without the writer lock, migrating the schema to head if it is behind)
and shows a stored preference over the file value it overrides, printed beneath it; a stored row
nothing can use is shown as ignored, with its raw text and why. A database that does not exist
reads as "no preference is stored", nothing is created; one that cannot be opened or read costs
one line, unchanged exit code, and under `--redact` that line does not name the database.
Note: the running service's own `--json` envelope does not carry the preferences either; `config`
and `prefs` are where they are reported.

**config-deploy** `--target app|host|user [--force]`: `--target` is required and repeatable; writes
`defaultconfig.toml` plus the `defaultconfig.d/` files where the layers read them, and prints which.
Nothing is overwritten without `--force`.

**switch** `[on|off]`: read or set the switch. Opens the database without the writer lock, so it
works while the service runs.

**channels export** `--output FILE` or `--output -` (required): write the channel list as the JSON
document a person reads and repairs. Opens without the writer lock. `-` writes the document to
stdout, the same UTF-8 bytes a file gets, with the count line and the narration on stderr. It is
refused with exit 2 beside `--json` or `--json-bare`, which keep stdout for the envelope, and when
stdout is closed (`>&-`). A reader that closes the pipe early ends the export with exit 141. A file
is written atomically (a temp file renamed into place). A symlink to a regular file is followed, so the link stays a link; a
target that is not a regular file (`/dev/stdout`, a FIFO, a link to a device) is refused with
`NotARegularFileError`, exit 2, and left as it was.

**channels import** `PATH` or `-`: replace the channel list with a file's, or with the document on
stdin. Opens WITH the writer lock, so it is refused (exit 1) while the service holds it. The document,
whether a file, a FIFO or stdin, is read to its end before the store is opened, so a slow one never
holds the lock. A document larger
than `MAX_CHANNELS_BYTES` (4 MiB) is refused after that much of it was read, and `-` with stdin
closed (`<&-`) is refused, both with exit 2 and the list unchanged. The same goes for a path that
cannot be read, a missing file included, and for a document with no `channels` key, which is
required because an empty list replaces the house's; `{"channels": []}` is that empty list.

**prefs**: every one of the six house preferences (`dialling.window_s`,
`dialling.hold_threshold_s`, `mpd.rewind_s`, `volume.fade_s`, `membership.consoles_allowed`,
`membership.idle_off_min`), its value, and whether a config layer or a stored row is deciding it. Opens the database without the
writer lock, like `switch`. "configuration" means the config layers plus any `--set`: `prefs` cannot
see the flags a service was started with (`--allow-console`, `--dial-window-s`, `--mpd-rewind-s`),
so for a service started with one of those, the value it runs on is that flag's unless a stored row
decides it.

**prefs set** `NAME VALUE`: parse `VALUE` as JSON, check it by the same rule a config file's value
is, and write it to the house database as a row that beats every config layer; a running service
reads it within about a second. A console added to `membership.consoles_allowed` makes the service
read the speaker registry at once and ask the console what it is playing: one already playing the
house's stream is taken in straight away, one asleep the next time it wakes, and one playing
something of its own stays out, as any box on its own station does, until it goes to standby and
is switched on again, or somebody dials a channel on it. Nothing is written or opened when the value is refused:
exit 1 for a value out of bounds or of the wrong shape, exit 2 for an unknown name or a value that
is not JSON.

**prefs unset** `NAME`: remove the stored row, so the config layers decide the preference again.

**library status**: the station library the house holds: the data repo's commit, when it was
loaded, how many stations and bad lines, and whether the load is a day old or more. Exit 1 before
the service has loaded a library.

**library show** `NUMBER`: the station a library number plays now. A short rank names the shelf's
current top six, so the answer depends on the shelf order the configuration gives
(`library.house_countries` and the two floors), read through the same config layers the service
reads. Exit 1 when the number plays none.

**library shelves**: the library's shelves, each with its number, its kind (`style` or `country`),
its name (a style's name, a country's code) and how many stations stand on it, counted in the shelf
order the configuration gives. Listed are every named style, also with 0 stations, and every country
with at least one station of `library.country_floor` votes or more; a country that has a number and
no such station is left out, and how many those are is said (`countries_left_out`). The number is a shelf's, not one to dial: a rank follows it, so `2111`
is the first station of shelf `211`, while `211` alone is the house's own channel. Exit 1 before the
service has loaded a library.

All three `library` verbs open the database without the writer lock, like `switch`, so they answer
while the service runs, and none writes anything: the library is replaced only by the running
service's daily update.

Every store verb (`switch`, `channels`, `prefs`, `library`) refuses a SQLite file that is not
there, exit 2; only the service creates the house database.

---

## Testing Infrastructure

### Which lane runs where

| Lane                       | Runs via               | Note                                              |
|----------------------------|------------------------|---------------------------------------------------|
| unit + local_only          | `make test`            | every declared Python version via `make test-all` |
| integration (hardware e2e) | `make testintegration` | private e2e settings; GET-only probes are silent  |
| everything CI runs         | `-m "not local_only"`  | integration gates the release                     |

Never run two suites at once: the tests bind fixed ports 40002/40003/40005/40030/8090.

### Real-ish fakes at real seams

| Module                     | Substitutes                          | Talks over                      |
|----------------------------|--------------------------------------|---------------------------------|
| `tests/registry_double.py` | AfterTouch's device list             | loopback HTTP                   |
| `tests/speaker_double.py`  | a real slave (frames, keys, reports) | sockets: 40002/40003/40005/8090 |

---

**Last Updated:** 2026-12-17 (the station library, the documentation overhaul, the web page and what it plays)
