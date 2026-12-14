"""The page's files, read once at start into a dict and served by exact key.

No request text is ever joined to a filesystem path: a request names a key of the dict or gets
404, so ``..``, an encoded separator, a backslash or a NUL is simply a key that does not exist.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Final

__all__ = ["MAX_BUNDLE_BYTES", "MAX_BUNDLE_FILES", "STATIC_ROOT", "StaticBundle", "StaticFile"]

STATIC_ROOT: Final = Path(__file__).resolve().parent / "static"
MAX_BUNDLE_FILES: Final = 200
MAX_BUNDLE_BYTES: Final = 4 * 1024 * 1024
_TYPES: Final = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json",
    ".woff2": "font/woff2",
    ".txt": "text/plain; charset=utf-8",
    ".svg": "image/svg+xml",
}


@dataclass(frozen=True, slots=True)
class StaticFile:
    body: bytes
    content_type: str
    etag: str


@dataclass(frozen=True, slots=True)
class StaticBundle:
    files: dict[str, StaticFile]

    @classmethod
    def load(cls, root: Path) -> StaticBundle:
        """Every servable file under ``root`` by its posix path; refused past the caps."""
        files: dict[str, StaticFile] = {}
        total = 0
        for path in sorted(root.rglob("*")):
            content_type = _TYPES.get(path.suffix)
            if content_type is None or not path.is_file() or path.is_symlink():
                continue
            if len(files) == MAX_BUNDLE_FILES:
                message = f"the page bundle may hold at most {MAX_BUNDLE_FILES} files"
                raise ValueError(message)
            body = path.read_bytes()
            total += len(body)
            if total > MAX_BUNDLE_BYTES:
                message = f"the page bundle may hold at most {MAX_BUNDLE_BYTES} bytes"
                raise ValueError(message)
            etag = '"' + hashlib.sha256(body).hexdigest()[:32] + '"'
            files[path.relative_to(root).as_posix()] = StaticFile(body=body, content_type=content_type, etag=etag)
        return cls(files)

    def get(self, key: str) -> StaticFile | None:
        return self.files.get(key)
