"""Writing the defaults that ship inside the wheel into a layer, as files somebody can edit.

The library call and the identity it needs are here rather than in the command, so that
``lib_layered_config`` and the vendor/app/slug stay inside this package: what the command does is
parse, call this, and report. What it writes is the public defaults only: a checkout's private
``-rnhome`` overrides and their ``.example`` copies stay where they are.
"""

import shutil
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from lib_layered_config import deploy_config

from ...__init__conf__ import LAYEREDCONF_APP, LAYEREDCONF_SLUG, LAYEREDCONF_VENDOR
from .loader import default_config_path, is_private_file

if TYPE_CHECKING:
    from collections.abc import Sequence

__all__ = ["DEPLOY_TARGETS", "deploy_defaults"]


DEPLOY_TARGETS = ("app", "host", "user")
"""The three layers a file can be written to. ``dotenv`` and ``env`` are not files we own, and
``defaults`` is the one inside the wheel."""


_EXAMPLE_SUFFIX = ".example"
"""A tracked file that shows the shape of a private override. It holds no setting of its own, and
the library would copy it into a layer as a file nobody reads."""


def _publishable(name: str) -> bool:
    """Whether a file of the defaults tree belongs in a deployed layer: not a checkout's private
    ``-rnhome`` override, and not the ``.example`` that shows its shape."""
    return not (is_private_file(name) or name.endswith(_EXAMPLE_SUFFIX))


def _stage_publishable(source: Path, staging: Path) -> Path:
    """A copy of the defaults file and its ``.d`` directory in ``staging``, holding only what
    :func:`_publishable` lets through. Returns the copied base file.

    The library copies EVERY regular file of the ``.d`` directory and takes no filter, and a
    checkout keeps its private files in that very directory (a wheel never ships them). Deploying
    from a filtered copy keeps them out on every install, an editable one included, without
    touching the tree the loader reads.
    """
    staged = staging / source.name
    shutil.copy2(source, staged)
    scopes = source.with_suffix(".d")
    if scopes.is_dir():
        shutil.copytree(
            scopes,
            staged.with_suffix(".d"),
            ignore=lambda _directory, names: [name for name in names if not _publishable(name)],
        )
    return staged


_WROTE = frozenset({"created", "overwritten"})
"""Which deploy outcomes mean a file now holds our defaults. Everything else - a target that was
already there and was left alone - is reported as nothing written, which is the honest answer and
is what tells a reader that ``--force`` is the flag they wanted."""


def deploy_defaults(*, profile: str | None, targets: Sequence[str], force: bool) -> tuple[Path, list[str]]:
    """The defaults file that was copied, and every destination that now holds it.

    Raises whatever the library raises, ``PermissionError`` above all: the app and host layers live
    under ``/etc`` and writing one needs root. The command is what turns that into a sentence,
    because it is the half that knows which output shape was asked for.
    """
    source = default_config_path()
    with tempfile.TemporaryDirectory(prefix="config-deploy-") as staging:
        results = deploy_config(
            source=_stage_publishable(source, Path(staging)),
            vendor=LAYEREDCONF_VENDOR,
            app=LAYEREDCONF_APP,
            slug=LAYEREDCONF_SLUG,
            profile=profile,
            targets=[target.lower() for target in targets],
            force=force,
        )
    written = [
        str(entry.destination)
        for result in results
        for entry in (result, *result.dot_d_results)
        if entry.action.value in _WROTE
    ]
    return source, written
