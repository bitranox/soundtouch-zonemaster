"""The station library's data repo on GitHub, and what the service fetches from it.

Its own adapter family rather than a module in another one, because it speaks to a different thing
from every neighbour: ``files`` reads the archive once it is on disk, and this one is what puts it
there. The import-linter contract "The adapter families do not reach into each other" holds that
apart, so the archive's format is ``files``' business and the network's is this family's.
"""
