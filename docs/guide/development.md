# Development

## The recovered schemas

`research/proto/` holds 330 `.proto` files recovered from a speaker's own firmware. protoc embeds
every compiled schema in the binary it generates as a serialized `FileDescriptorProto`, so these are
Bose's definitions, byte for byte, not a reconstruction. `research/extract_protos.py` is the recovery
tool, and it works on any binary that links libprotobuf. The handful the master needs are compiled
into `src/soundtouch_zonemaster/adapters/soundtouch/pb/`.

## Repository layout

```
research/               the spike that produced the protocol description
  REPORT.md             the protocol report (kept private; published in anonymized form at the end)
  extract_protos.py     recovers the .proto schemas protoc embedded in the firmware binaries
  generate_pb.py        regenerates adapters/soundtouch/pb (runtime modules and .pyi stubs) from proto/
  capture_zone.py       drives two real speakers through a zone while recording everything
  analyze_capture.py    decodes a capture frame by frame with the recovered schemas
  analyze_late_join.py  places a joining speaker's first byte, clock and buffer on the timeline
  capture_model.py      the vocabulary a capture is read in: endpoints, frames, payload types
  golden_check.py       re-runs the instruments and requires their recorded output byte for byte
  sync_report.py        summarises a run's sync lines per speaker
  observe_keys.py       records what the speakers send on their notification channel, read-only
  mpd_seek_ab.py        an interleaved A/B of ways to start an MPD channel, on a spare MPD
  _click.py, _settings.py   the scripts' own CLI facade and settings reader (they run uninstalled)
  defaultconfig.toml, defaultconfig.d/   their settings, one file per scope
  proto/                the 330 recovered schemas
src/soundtouch_zonemaster/    the master, in the layered package: clock (UDP 40005), transport (40002),
                              data (40003, 40030), HTTP (8090); domain, application, adapters,
                              composition
  domain/               the pure rules as frozen dataclasses: wire enums, frames, timeline, membership,
                        dialling, channellist, presses, preferences, the station library, state,
                        and what the web page shows and who may open it
  application/          ports and the option records; the service loop as a chain of eleven classes,
                        one file each; the prototype's run loop
  adapters/             everything that speaks or serves: the zone protocol over the wire (ZoneMaster,
                        placement, channels, source, clock, ipc, pb), the house database and its
                        migrations, MPD's control port, the station data repo, the address guard,
                        the speaker registry, the six-layer config, the rich-click CLI, and the
                        web page (Starlette and uvicorn, its static files and catalogs)
  composition/          the one module naming both sides: build_production() wires one adapter per port
docs/                   the guide pages, the module reference, notes, the web page screenshots
examples/systemd/       a sample unit for the service, and an MPD drop-in that keeps its io_uring
                        wait from reading as I/O pressure
tests/                  framing against captured bytes; a loopback run with a fake slave; the golden
                        corpus that pins every converted boundary to the old code's bytes
tools/                  the deploy, the export, and the station curator
  deploy_service.py     one deploy: backup, switch off and wait for the zone to empty, stop, install,
                        a one-distribution check, start and watch the unit stay up, switch back on
                        unless somebody set the switch themselves in the meantime
  install_service.py    the venv on uv's own Python 3.15, the wheel, and a new database seeded switch OFF
  service_venv.py       run by the service venv's python: the switch, the members, a backup
  _click.py             their CLI facade; these four are shipped to the service's machine and run there
  export_public.py      the anonymized export; beside it, the private name list's example
  curate_stations.py    builds the station library from radio-browser and writes the data repo's files
  stations_*.py         the curator's parts: source, model, checks, history, spool, settings
  curate_stations.toml, stations_styles.json, stations_readme.md   its settings, the style
                        shelves, and the README it writes into the data repo
```

## The gate, and the generated code

The gate is `make test`, and it must be green before a push. [Testing](testing.md) says what it
runs, how to run pytest alone, and which tests need hardware or private files.

Two things worth knowing before changing protocol code:

- Protocol claims come from a capture or a live run, never from reading names in a binary. Where the
  two disagree, the capture wins and the protocol report is corrected.
- A response frame carries the sequence number of the request it answers; events and requests count
  on their own, per connection. Sharing one counter stalls a slave silently.

Never hand-edit `src/soundtouch_zonemaster/adapters/soundtouch/pb/`. Regenerate it:

```bash
uv run --with grpcio-tools python research/generate_pb.py
```
