"""The refusals the application raises and an adapter is expected to recognise.

They live here rather than beside the adapter that raises them because the ZONE SERVICE is what
reacts to each: a registry that could not be read is a pass that answers nothing, a busy listening
port is a pass worth running again in a second, and a playlist MPD does not have is somebody's
typo in the channel file. A caller that had to import the HTTP adapter to catch the first, the
SoundTouch adapter to catch the second or the MPD adapter to catch the third would be importing
downwards to name an outcome.

The MPD three are a hierarchy rather than one type with a code on it, for the reason
:class:`PortsBusyError` exists at all: the caller has to tell them apart, and the NUMBER that
tells them apart is MPD's wire and belongs in the adapter that reads the wire. So the service
names the outcome and never the code.
"""

__all__ = [
    "DialsBusyError",
    "DialsStoppedError",
    "LibraryFetchError",
    "MpdError",
    "MpdRefusalError",
    "NotInMpdError",
    "PageServerError",
    "PortsBusyError",
    "RegistryError",
    "StoreBusyError",
    "StoreError",
    "StoreMissingError",
]


class RegistryError(RuntimeError):
    """The device list could not be read, in any of the ways that can happen."""


class PortsBusyError(RuntimeError):
    """A port the protocol fixes was still held after ``BIND_ATTEMPTS`` tries.

    Its own type rather than the ``OSError`` underneath, because the caller has to tell it from
    every other reason a listener will not bind: this one is worth coming back to on the next pass,
    and an address that does not exist is not.
    """


class LibraryFetchError(RuntimeError):
    """The station library's data repo could not be asked or downloaded, in any of the ways that can happen.

    One type for every way, because the service reacts to all of them alike: it keeps the library
    it has, says so once that day, and asks again at the next update.
    """


class MpdError(RuntimeError):
    """MPD could not be reached, or said something this program does not understand."""


class MpdRefusalError(MpdError):
    """MPD understood the command and declined it, which is a different thing from being down.

    The two need different reactions and only MPD's own code tells them apart: a connection that
    will not open is a daemon that needs restarting, while a declined command is something about
    what was asked. A caller that cannot distinguish them can only report the wrong one.
    """

    def __init__(self, code: int, command: str, message: str) -> None:
        super().__init__(f"mpd refused {command or 'the command'}: {message} (code {code})")
        self.code = code
        self.command = command
        self.message = message


class NotInMpdError(MpdRefusalError):
    """The channel names something MPD does not have: a stored playlist, a directory, or a file.

    Its own type because it is the one refusal that is a HOUSE mistake rather than a fault: a name
    mistyped in the channel file, fixed by editing that file, or a file taken away between MPD
    listing a directory and the queue being built from it. Everything else MPD declines is
    about this program, and the two must not be reported the same way.
    """


class StoreError(RuntimeError):
    """The house database could not be opened, read or written, and the service must not guess.

    One type for every way that goes wrong, named for the outcome, because the service and the
    CLI react to all of them the same way: say which file, and do not start. The database holds
    the channel list, the only copy of something a person built, so starting empty over a file
    that could not be read would let the next save overwrite it with nothing.
    """


class StoreBusyError(StoreError):
    """Another process holds the house database for writing, which is a running service.

    Its own type because it is the one refusal that is not a fault: stopping the service is the
    whole fix, and a caller has to be able to say that rather than "could not open".
    """


class StoreMissingError(StoreError):
    """The house database is not there, and the caller asked for it not to be created.

    Its own type because for a caller that only reads - ``config`` - it is not a fault but an
    answer: nothing is stored in a database that does not exist. Opening would have created an
    empty one at whatever path was typed, which is the last thing a view should leave behind. The
    store verbs refuse on it instead, because only the service creates the house database.
    """


class DialsBusyError(RuntimeError):
    """The web page already has as many plays and steps under way as the house takes at once.

    Its own type because nothing failed: the person is told to try again in a moment, and no line
    is written for it.
    """


class DialsStoppedError(RuntimeError):
    """The service was stopped while a play or a step from the web page was under way; nothing was booked."""


class PageServerError(RuntimeError):
    """The page could not listen: its port taken, or its address not one of this machine's.

    The house keeps running without the page; a restart tries again.
    """
