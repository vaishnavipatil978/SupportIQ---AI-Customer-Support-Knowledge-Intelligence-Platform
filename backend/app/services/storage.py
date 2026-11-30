"""Local file storage for uploaded documents.

Files are written under generated names only, so a client-supplied filename never
reaches the filesystem. Reads and deletes validate the name against a strict pattern,
which prevents path traversal even if a stored name were ever tampered with.
"""

import asyncio
import re
from pathlib import Path

_STORAGE_NAME = re.compile(r"^[a-f0-9]{32}\.(pdf|docx|txt|md|html)$")


class FileStorage:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).resolve()

    def _path(self, storage_name: str) -> Path:
        if not _STORAGE_NAME.match(storage_name):
            raise ValueError("Invalid storage name")
        return self.root / storage_name

    async def save(self, storage_name: str, content: bytes) -> None:
        path = self._path(storage_name)
        await asyncio.to_thread(self._write, path, content)

    @staticmethod
    def _write(path: Path, content: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    async def read(self, storage_name: str) -> bytes:
        return await asyncio.to_thread(self._path(storage_name).read_bytes)

    async def delete(self, storage_name: str) -> None:
        path = self._path(storage_name)
        await asyncio.to_thread(lambda: path.unlink(missing_ok=True))
