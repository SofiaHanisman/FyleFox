"""Mock object storage: keeps uploaded supplier documents on local disk until cloud storage is added."""

import re
from pathlib import Path
from uuid import uuid4

from fastapi import Depends

from app.core.config import Settings, get_settings

_KEY = re.compile(r"^[0-9a-f]{32}$")


class LocalObjectStorage:
    def __init__(self, root: Path) -> None:
        self.root = root

    def _path(self, key: str) -> Path:
        # Keys are generated here, but are validated anyway so a stored value can never escape the root.
        if not _KEY.match(key):
            raise ValueError("Invalid storage key.")
        return self.root / key

    def put(self, data: bytes) -> str:
        self.root.mkdir(parents=True, exist_ok=True)
        key = uuid4().hex
        self._path(key).write_bytes(data)
        return key

    def get(self, key: str) -> bytes | None:
        path = self._path(key)
        return path.read_bytes() if path.is_file() else None

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)


def get_object_storage(settings: Settings = Depends(get_settings)) -> LocalObjectStorage:
    return LocalObjectStorage(settings.object_storage_dir)
