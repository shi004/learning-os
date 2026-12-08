"""Recover file changes left by an interrupted lecture rename."""

import hashlib
import json
import os
import re
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from .obsidian_sync import _atomic_write, _vault_target

JOURNAL_NAME = ".lc-rename-journal.json"
LOCK_NAME = re.compile(r"\.lc-rename-[a-f0-9]{32}\.lock")
BACKUP_NAME = re.compile(r"\.lc-rename-[a-f0-9]{32}\.tmp")


def _read(path):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _digest(data):
    return None if data is None else hashlib.sha256(data).hexdigest()


@contextmanager
def _lock(path, *, create=False):
    with path.open("x+b" if create else "r+b") as file:
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError("Lecture rename is in progress") from exc
        yield


class _Journal:
    def __init__(self, root, path, state, previous=None):
        self.root = root
        self.path = path
        self.state = state
        self._previous = previous

    def _save(self):
        content = json.dumps(self.state, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        _atomic_write(self.path, content, self._previous, create_only=self._previous is None, durable=True)
        self._previous = content

    def _relative(self, path):
        return path.relative_to(self.root).as_posix()

    def _target(self, relative):
        return _vault_target(self.root, relative)

    def _backup(self):
        return self.path.with_name(f".lc-rename-{uuid4().hex}.tmp")

    def _missing_dirs(self, path):
        return [self._relative(parent) for parent in path.parents
                if parent.is_relative_to(self.root) and not parent.exists()]

    def _record(self, operation, backup=None):
        self.state["operations"].append(operation)
        if backup is not None:
            self.state["backups"].append(backup.name)
        self._save()

    def move(self, source, target=None):
        backup = self._backup() if target is None else None
        target = target if target is not None else backup
        if target.exists():
            raise FileExistsError(target)
        self._record({
            "kind": "move", "source": self._relative(source), "target": self._relative(target),
            "dirs": self._missing_dirs(target),
        }, backup)
        target.parent.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            source.rename(target)
        else:
            os.link(source, target, follow_symlinks=False)
            try:
                source.unlink()
            except OSError:
                target.unlink()
                raise
        return target

    def remove_empty(self, path):
        self._record({"kind": "rmdir", "path": self._relative(path)})
        path.rmdir()

    def write(self, path, content, original, *, writer):
        if content == original:
            return
        if _read(path) != original:
            raise ValueError(f"File changed while renaming: {self._relative(path)}")
        backup = self._backup() if original is not None else None
        self._record({
            "kind": "write", "path": self._relative(path), "backup": backup.name if backup else None,
            "before": _digest(original), "after": _digest(content), "dirs": self._missing_dirs(path),
        }, backup)
        if backup is not None:
            _atomic_write(backup, original, None, create_only=True, durable=True)
        writer(path, content, original, create_only=original is None, durable=True)

    def _backup_path(self, name):
        if not isinstance(name, str) or not BACKUP_NAME.fullmatch(name):
            raise ValueError("Invalid lecture rename backup name")
        return self._target(self._relative(self.path.parent / name))

    def _undo(self, operation):
        kind = operation["kind"]
        if kind == "move":
            source, target = (self._target(operation[key]) for key in ("source", "target"))
            if target.is_file():
                if source.exists():
                    if not source.samefile(target):
                        raise ValueError(f"Lecture rename recovery found both {source.name} and {target.name}")
                    target.unlink()
                else:
                    source.parent.mkdir(parents=True, exist_ok=True)
                    target.rename(source)
            elif not source.is_file():
                raise ValueError(f"Lecture rename recovery cannot find {source.name}")
        elif kind == "write":
            path = self._target(operation["path"])
            current = _read(path)
            digest = _digest(current)
            if digest != operation["before"]:
                if digest != operation["after"]:
                    raise ValueError(f"Lecture rename recovery found an edited file: {operation['path']}")
                if operation["backup"] is None:
                    path.unlink()
                else:
                    original = self._backup_path(operation["backup"]).read_bytes()
                    if _digest(original) != operation["before"]:
                        raise ValueError(f"Invalid lecture rename backup: {operation['backup']}")
                    _atomic_write(path, original, current, durable=True)
        elif kind == "rmdir":
            self._target(operation["path"]).mkdir(parents=True, exist_ok=True)
        else:
            raise ValueError(f"Unknown lecture rename operation {kind!r}")
        for relative in operation.get("dirs", ()):
            path = self._target(relative)
            if path.is_dir() and not any(path.iterdir()):
                path.rmdir()

    def rollback(self):
        while self.state["operations"]:
            self._undo(self.state["operations"][-1])
            self.state["operations"].pop()
            self._save()

    def finish(self):
        for name in self.state["backups"]:
            self._backup_path(name).unlink(missing_ok=True)
        self.path.unlink()


def recover_lecture_rename(root, directory, *, read_only=False):
    path = _vault_target(root, directory / JOURNAL_NAME)
    original = _read(path)
    if original is None:
        return
    if read_only:
        raise ValueError(f"Lecture rename recovery is pending in {directory}")
    state = json.loads(original)
    name = state["lock"]
    if state["version"] != 1 or not isinstance(name, str) or not LOCK_NAME.fullmatch(name):
        raise ValueError("Invalid lecture rename journal")
    lock_path = _vault_target(root, directory / name)
    try:
        with _lock(lock_path):
            original = _read(path)
            if original is None:
                return
            state = json.loads(original)
            if state["lock"] != name:
                raise ValueError("Another lecture rename is in progress")
            journal = _Journal(root, path, state, original)
            if not state["committed"]:
                journal.rollback()
            journal.finish()
    except FileNotFoundError:
        if path.exists():
            raise
        return
    lock_path.unlink(missing_ok=True)


@contextmanager
def lecture_rename_transaction(conn, root, directory):
    """Keep on-disk undo records until the filesystem changes finish."""
    path = _vault_target(root, directory / JOURNAL_NAME)
    lock_path = path.with_name(f".lc-rename-{uuid4().hex}.lock")
    state = {"version": 1, "lock": lock_path.name, "committed": False, "operations": [], "backups": []}
    journal = _Journal(root, path, state)
    try:
        with _lock(lock_path, create=True):
            journal._save()
            conn.execute("SAVEPOINT lecture_rename")
            try:
                yield journal
                conn.execute("RELEASE lecture_rename")
            except BaseException:
                conn.execute("ROLLBACK TO lecture_rename")
                conn.execute("RELEASE lecture_rename")
                journal.rollback()
                journal.finish()
                raise
            else:
                state["committed"] = True
                try:
                    journal._save()
                except OSError:
                    state["committed"] = False
                    journal.rollback()
                    journal.finish()
                    raise
                journal.finish()
    finally:
        original = _read(path)
        if original is None or json.loads(original)["lock"] != lock_path.name:
            lock_path.unlink(missing_ok=True)
