# How it works

A SoundTouch speaker will still play a stream you point it at, but grouping several of them was the
cloud app's job, and the zone protocol underneath it was never published. This project is that
protocol, written down from captures of real speakers, plus a program that plays the master's part.

## The master

A Python process on an ordinary Linux box takes the place of the master speaker. It serves the
SoundTouch HTTP API on port 8090, answers the clock protocol on UDP 40005, drives the transport
channel on TCP 40002 and the data channel on TCP 40003 and 40030 (a real speaker listens for a
slave's data connection on both, and a slave has been seen to dial either), and streams a radio
station, an MPD channel or a station from the library to one or more real speakers. A speaker joining a stream that is already playing is placed on the same
timeline as the others, so the room does not echo.

## Where the protocol description comes from

Every one of those claims was measured on real speakers, and the measurements are written up in a
protocol research report, `research/REPORT.md`. The report and the raw measurements are kept on the
development machine while development continues and are published in anonymized form when it is
finished; docstrings cite the report by section (`REPORT.md S3`) in the meantime. Nothing in it
comes from reading names in a binary: where a capture and a plausible reading of the firmware
disagreed, the capture won.

## Scope and boundaries

This is a working prototype, not a product.

| Proven                                                  | Untested                                          |
|---------------------------------------------------------|---------------------------------------------------|
| Three speakers playing one stream in sync               | More than three speakers at once                  |
| A late joiner placed on the zone timeline, no echo      | Bose's Lifestyle console as a slave               |
| MP3 (constant rate) and AAC in ADTS (variable) stations | A station whose server sends no initial burst     |
| Clock, transport, data and HTTP against real firmware   | What the speakers do when the master process dies |

Two programs are built on it. The prototype master is started from the command line and runs for a
given duration. The service holds a zone until it is stopped. Both read their settings from the
same layered configuration files.
