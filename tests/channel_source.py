"""A channel-list file read the way ``channels import`` reads one: the CLI's bounded read, then the parse.

The two halves live in two adapters, because the document is read before the store is opened. A test
that asks what a file loads as goes through both, so it cannot pass on a half the program does not use.
"""

from typing import TYPE_CHECKING

from soundtouch_zonemaster.adapters.cli.service.store_cmd import read_channels_source
from soundtouch_zonemaster.adapters.files.channel_file import parse_channels

if TYPE_CHECKING:
    from pathlib import Path

    from soundtouch_zonemaster.domain.channellist import ChannelList
    from soundtouch_zonemaster.domain.logfn import LogFn

__all__ = ["load_channels"]


def load_channels(path: Path, *, log: LogFn) -> ChannelList:
    """The list ``path`` holds. ``StoreError`` for a file that cannot be read, ``ChannelFileError`` for its content."""
    source = read_channels_source(str(path))
    return parse_channels(source.data, origin=source.origin, log=log)
