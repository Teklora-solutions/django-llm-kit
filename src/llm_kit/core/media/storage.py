"""Where ``Media.save()`` puts media when it is given no storage.

A storage is anything with ``save(name, file) -> str``: ``file`` is a binary file object with a
``name``, and the return value is the name the media was saved under. Django storages already fit.
The Django app installs the ``STORAGES`` alias ``LLM_KIT["MEDIA_STORAGE"]`` names. Without Django,
install one yourself::

    from llm_kit.core.media import FileStorage, set_default_storage

    set_default_storage(FileStorage("/srv/media"))

``set_default_storage`` also takes a zero-argument callable that returns the storage, which is
called each time media is saved.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any, BinaryIO, Protocol

from llm_kit.core.errors import ConfigError

__all__ = ["FileStorage", "MediaStorage", "default_storage", "set_default_storage"]


class MediaStorage(Protocol):
    def save(self, name: str, file: BinaryIO) -> str: ...


class FileStorage:
    """Media saved as files under ``root``. A name that is already taken gets a numbered suffix
    rather than being overwritten."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).resolve()

    def path(self, name: str) -> Path:
        path = (self.root / name).resolve()
        if not path.is_relative_to(self.root):
            raise ValueError(f"{name!r} is outside the storage root.")
        return path

    def save(self, name: str, file: BinaryIO) -> str:
        path = self.path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        stem, suffix, n = path.stem, path.suffix, 1
        while True:
            try:
                out = path.open("xb")
                break
            except FileExistsError:
                path = path.with_name(f"{stem}_{n}{suffix}")
                n += 1
        with out:
            shutil.copyfileobj(file, out)
        return path.relative_to(self.root).as_posix()

    def open(self, name: str, mode: str = "rb") -> Any:
        return self.path(name).open(mode)


_default: MediaStorage | Callable[[], MediaStorage] | None = None


def set_default_storage(storage: MediaStorage | Callable[[], MediaStorage] | None) -> None:
    """The storage ``Media.save()`` uses when given none, or a zero-argument callable that
    returns it each time. ``None`` removes it."""
    global _default
    _default = storage


def default_storage() -> MediaStorage:
    if _default is None:
        raise ConfigError(
            "No storage for media: pass save(storage=...), or install one with "
            "llm_kit.core.media.set_default_storage(FileStorage(root)). The Django app installs one."
        )
    if hasattr(_default, "save"):
        return _default  # type: ignore[return-value]
    return _default()  # type: ignore[operator]
