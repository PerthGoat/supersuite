"""Atomic file replacement, recent files and recovery for SuperSuite apps."""
import asyncio
import json
import os
import shutil
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from uuid import uuid4


def atomic_write(path: Path | str, payload: bytes, backup: bool = False) -> Path:
    path = Path(path).expanduser().resolve()
    if not path.parent.is_dir():
        raise ValueError(f"Directory does not exist: {path.parent}")
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".supersuite-", delete=False) as stream:
            temp = Path(stream.name)
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        if backup and path.exists():
            # A failed copy must leave the last complete backup usable.
            with tempfile.TemporaryDirectory(dir=path.parent, prefix=".supersuite-") as folder:
                staged = Path(folder) / "backup"
                shutil.copy2(path, staged)
                os.replace(staged, str(path) + ".bak")
        os.replace(temp, path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
    return path


class RecentFiles:
    limit = 8

    def __init__(self, config_dir: Path):
        self.path = config_dir.expanduser() / "recent.json"
        self.paths = self._read()

    def _read(self) -> list[Path]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            return []
        if not isinstance(data, list):
            return []
        paths: list[Path] = []
        for name in data:
            if isinstance(name, str) and "\0" not in name:
                path = Path(name)
                if path.is_absolute() and path not in paths:
                    paths.append(path)
                    if len(paths) == self.limit:
                        break
        return paths

    def remember(self, paths: Iterable[Path]):
        opened = list(dict.fromkeys(reversed(list(paths))))
        if not opened:
            return
        # Merge the latest saved list so another instance's opens remain visible.
        previous = self._read()
        self.paths = list(dict.fromkeys([*opened, *previous, *self.paths]))[:self.limit]
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(self.path, json.dumps([str(path) for path in self.paths], indent=2).encode("utf-8") + b"\n")
        except (OSError, ValueError):
            # Keep session history when the settings directory can't be written.
            pass


@dataclass
class Recovery:
    id: str = field(default_factory=lambda: uuid4().hex)
    original: Path | None = None


class RecoveryStore:
    def __init__(self, config_dir: Path, suffix: str):
        self.directory = (config_dir.expanduser() / "recovery").resolve()
        self.suffix = suffix

    def path(self, recovery: Recovery) -> Path:
        return self.directory / (recovery.id + self.suffix)

    def write(self, recovery: Recovery, payload: bytes):
        self.directory.mkdir(parents=True, exist_ok=True)
        atomic_write(self.path(recovery), payload)

    def clear(self, recovery: Recovery, *, include_original: bool = True, keep: Path | None = None):
        path = self.path(recovery)
        if path == keep:
            recovery.id = uuid4().hex
        else:
            path.unlink(missing_ok=True)
        if include_original and recovery.original is not None:
            if recovery.original != keep:
                recovery.original.unlink(missing_ok=True)
            recovery.original = None

    def entries(self, exclude: Iterable[Path] = (), *, active: Iterable[Recovery] = ()) -> list[tuple[Path, str]]:
        excluded = set(exclude)
        for recovery in active:
            excluded.add(self.path(recovery))
            if recovery.original is not None:
                excluded.add(recovery.original)
        entries = []
        for path in self.directory.glob("*" + self.suffix):
            if path in excluded:
                continue
            try:
                data = json.loads(path.read_bytes())
                source = data.get("recovery_source") if isinstance(data, dict) else None
                del data
                if isinstance(source, str):
                    entries.append((path.stat().st_mtime, path, source))
            except (OSError, ValueError, RecursionError):
                continue
        choices = []
        for modified, path, source in sorted(entries, reverse=True):
            name = Path(source).name or source
            timestamp = datetime.fromtimestamp(modified).strftime("%Y-%m-%d %H:%M:%S")
            choices.append((path, f"{name}  ·  {timestamp}" + (f"  ·  {source}" if name != source else "")))
        return choices

    async def run(self, snapshot: Callable[[], None], report: Callable[[str], None]):
        while True:
            await asyncio.sleep(30)
            try:
                snapshot()
            except (OSError, ValueError) as exc:
                report(f"Recovery snapshot failed: {exc}")
